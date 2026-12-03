import importlib.util
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import numpy as np

from desktopcat import database
from desktopcat.database import connect, create_key, encrypted_copy, load_key
from desktopcat.embodied import EMBODIED
from usb_test_server import create_app


class KeyFileTests(unittest.TestCase):
    def test_generated_key_is_private_and_cannot_replace_an_existing_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'secrets' / 'database.key'
            create_key(path)
            before = load_key(path)
            self.assertRegex(before, r'^[a-f0-9]{64}$')
            with self.assertRaises(FileExistsError):
                create_key(path)
            self.assertEqual(load_key(path), before)
            if os.name == 'posix':
                path.chmod(0o644)
                with self.assertRaises(ValueError):
                    load_key(path)

    def test_parallel_first_launches_load_one_complete_key(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path, keyfile = root / 'output' / 'default.db', root / 'config' / 'default.key'
        settings = {database.DATABASE_PATH_SETTING: '', database.KEY_FILE_SETTING: ''}
        with patch.object(database, 'DEFAULT_DATABASE', path), patch.object(database, 'default_key_path', return_value=keyfile):
            with ThreadPoolExecutor(max_workers=8) as workers:
                results = list(workers.map(lambda _: database.resolve_local_database(settings), range(16)))
        self.assertEqual(set(results), {(path, load_key(keyfile))})


@unittest.skipUnless(importlib.util.find_spec('sqlcipher3'), '需要 requirements-storage.txt')
class DatabaseTests(unittest.TestCase):
    def use_default_database(self, root):
        path, keyfile = root / 'output' / 'default.db', root / 'config' / 'default.key'
        self.enterContext(patch.object(database, 'DEFAULT_DATABASE', path))
        self.enterContext(patch.object(database, 'default_key_path', return_value=keyfile))
        self.enterContext(patch.dict(os.environ, {database.DATABASE_PATH_SETTING: '', database.KEY_FILE_SETTING: ''}))
        return path, keyfile

    def test_fresh_default_starts_encrypted_and_requires_the_original_key_to_reopen(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path, keyfile = self.use_default_database(root)
        settings = root / 'missing.env'
        with closing(create_app(settings_file=settings)[EMBODIED]) as service:
            self.assertEqual(service.state_snapshot()['storage_mode'], 'encrypted')
            service.memory.add_episode('guest', 'private fixture lantern story')
        key = load_key(keyfile)
        with closing(create_app(settings_file=settings)[EMBODIED]) as service:
            self.assertEqual(service.memory.recall('guest', 'lantern')[0]['summary'], 'private fixture lantern story')
        self.assertEqual(load_key(keyfile), key)
        original = path.read_bytes()
        self.assertFalse(original.startswith(database.SQLITE_HEADER))
        with closing(sqlite3.connect(path)) as db, self.assertRaises(sqlite3.DatabaseError):
            db.execute('SELECT * FROM sqlite_schema').fetchone()
        saved = keyfile.rename(root / 'saved.key')
        with self.assertRaisesRegex(RuntimeError, '找不到本机数据库密钥'):
            create_app(settings_file=settings)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(keyfile.exists())
        saved.rename(keyfile)
        with closing(create_app(settings_file=settings)[EMBODIED]) as service:
            self.assertTrue(service.memory.recall('guest', 'lantern'))

    def test_legacy_default_continues_to_open_without_automatic_migration(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path, keyfile = self.use_default_database(root)
        settings = root / 'missing.env'
        path.parent.mkdir()
        with closing(create_app(settings_file=settings, memory_db=path)[EMBODIED]) as legacy:
            legacy.memory.add_episode('guest', 'existing fixture notebook')
        for key_exists in (False, True):
            if key_exists:
                create_key(keyfile)
            with closing(create_app(settings_file=settings)[EMBODIED]) as service:
                self.assertEqual(service.state_snapshot()['storage_mode'], 'plaintext')
                self.assertEqual(service.memory.recall('guest', 'notebook')[0]['summary'], 'existing fixture notebook')
            self.assertEqual(keyfile.exists(), key_exists)
        self.assertTrue(path.read_bytes().startswith(database.SQLITE_HEADER))

    def test_sqlcipher_copy_reopens_in_the_app_preserving_all_stores_and_fts(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        plain = root / 'legacy data.db'
        encrypted = root / 'local data.db'
        backup = root / 'encrypted backup.db'
        keyfile, backup_keyfile = root / 'key', root / 'backup.key'
        for path in (keyfile, backup_keyfile):
            create_key(path)
        key, backup_key = load_key(keyfile), load_key(backup_keyfile)
        config = root / 'test.env'
        config.write_text('DESKTOPCAT_PARENT_PIN=123456\n')
        marker = 'fictional lantern exercise'
        with closing(create_app(settings_file=config, memory_db=plain)[EMBODIED]) as original:
            original.memory.add_episode('guest', marker)
            card = original.memory.education.start('guest', 'habits', None)
            original.memory.education.answer('guest', card['id'], card['revision'], '洗手')
            original.insights.record_activity('guest', kind='learning', summary=marker)
            original.parent.change(dict(action='save', pin='123456', daily_minutes=17, words=[]))
            original.profile.update({'age_group': '3-5'}, mark_configured=True)
            face = np.arange(10000, dtype=np.uint8).reshape(100, 100)
            original.face.enroll_arrays('样本伙伴', [face], user_id='sample-face', role='family')
            voice = np.full(50, .125, dtype='<f8').tobytes()
            with original.memory._db as db:
                db.execute('PRAGMA user_version=7')
                db.execute('PRAGMA application_id=1234')
                db.execute('''INSERT INTO enrolled_speakers
                    (speaker_id, name, is_owner, samples, embedding_blob, created_at, role)
                    VALUES (?, ?, 0, 1, ?, 0, 'family')''', ('s1', '样本声音', voice))
        original_content = plain.read_bytes()

        encrypted_copy(plain, encrypted, key)
        self.assertEqual(plain.read_bytes(), original_content)
        self.assertNotIn(marker.encode(), encrypted.read_bytes())
        with closing(sqlite3.connect(encrypted)) as unkeyed, self.assertRaises(sqlite3.DatabaseError):
            unkeyed.execute('SELECT count(*) FROM sqlite_schema').fetchone()
        with self.assertRaises(RuntimeError):
            connect(encrypted, key=backup_key)
        with self.assertRaises(RuntimeError):
            connect(plain, key=key)
        with self.assertRaises(RuntimeError):
            connect(encrypted)
        with self.assertRaises(FileExistsError):
            encrypted_copy(plain, encrypted, key)
        with self.assertRaises(RuntimeError):
            encrypted_copy(encrypted, backup, key, source_key=backup_key)
        self.assertFalse(backup.exists())
        encrypted_copy(encrypted, backup, backup_key, source_key=key)

        for path, key_path in ((encrypted, keyfile), (backup, backup_keyfile)):
            config.write_text(f'DESKTOPCAT_PARENT_PIN=123456\nDESKTOPCAT_DATABASE_PATH="{path}"\n'
                              f'DESKTOPCAT_DATABASE_KEY_FILE="{key_path}"\n')
            with closing(create_app(settings_file=config)[EMBODIED]) as reopened:
                self.assertEqual(reopened.state_snapshot()['storage_mode'], 'encrypted')
                self.assertEqual(reopened.memory.recall('guest', 'lantern')[0]['summary'], marker)
                self.assertEqual(reopened.memory.education.history('guest')[0]['skill'], '日常自理')
                self.assertEqual(reopened.insights._activities('guest')[0].kind, 'learning')
                self.assertEqual(reopened.parent.status()['daily_minutes'], 17)
                self.assertEqual(reopened.profile.get()['age_group'], '3-5')
                self.assertEqual(reopened.face.list_users()[0]['user_id'], 'sample-face')
                self.assertEqual(reopened.voiceprint.list_speakers()[0]['speaker_id'], 's1')
                with reopened.memory._db as db:
                    self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 7)
                    self.assertEqual(db.execute('PRAGMA application_id').fetchone()[0], 1234)
                    self.assertEqual(db.execute(
                        'SELECT count(*) FROM memory_fts WHERE memory_fts MATCH ?', ('lantern',)).fetchone()[0], 1)
                reopened.memory.add_episode('guest', 'new note')
                self.assertEqual(reopened.memory.recall('guest', 'new note')[0]['summary'], 'new note')

    def test_new_encrypted_database_does_not_require_a_plaintext_source(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        keyfile = root / 'key'
        create_key(keyfile)
        path = root / 'new.db'
        config = root / 'test.env'
        config.write_text(f'DESKTOPCAT_DATABASE_PATH={path}\nDESKTOPCAT_DATABASE_KEY_FILE={keyfile}\n')
        with closing(create_app(settings_file=config)[EMBODIED]) as service:
            service.memory.set_core('guest', 'favorite', '绘画')
        with closing(connect(path, key=load_key(keyfile))) as db:
            self.assertEqual(db.execute('SELECT value FROM memory_core').fetchone()[0], '绘画')
        with closing(create_app(settings_file=config, memory_db=':memory:')[EMBODIED]) as service:
            self.assertEqual(service.state_snapshot()['storage_mode'], 'memory')
        with closing(create_app(settings_file=config, memory_db=root / 'fixture.db')[EMBODIED]) as service:
            self.assertEqual(service.state_snapshot()['storage_mode'], 'plaintext')
