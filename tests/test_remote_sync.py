import asyncio
import importlib.util
import json
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from desktopcat.database import connect, encrypted_copy
from desktopcat.embodied import EMBODIED
from desktopcat.learning_accounts import LearningAccounts
from desktopcat.memory_store import LocalMemoryStore
from desktopcat.parent_controls import ParentControls
from desktopcat.remote_link import CA_FILE, CREDENTIALS, URL, RemoteLink
from desktopcat.remote_protocol import ALIAS_KEY_HEADER, alias_key_proof, canonical, digest
from desktopcat.remote_server import RemoteStore, create_app
from usb_test_server import create_app as create_device


@unittest.skipUnless(shutil.which('openssl') and importlib.util.find_spec('sqlcipher3'),
                     '需要 openssl 和 requirements-storage.txt')
class RemoteSyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = 'ab' * 32
        self.db = self.root / 'relay.db'
        self.certificate = self.root / 'tls.crt'
        private_key = self.root / 'tls.key'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-keyout', str(private_key), '-out', str(self.certificate),
                        '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1'],
                       capture_output=True, check=True)
        self.server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.server_tls.load_cert_chain(self.certificate, private_key)
        self.tls = ssl.create_default_context(cafile=str(self.certificate))
        self.credentials = self.root / 'pairing'
        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            self.device_id = store.provision('桌面伙伴 A', self.credentials)
            store.provision('独立设备 B', self.root / 'other')
        self.guardian = (self.credentials / 'guardian.token').read_text().strip()
        self.teacher = (self.credentials / 'teacher.token').read_text().strip()
        first, second = [json.loads((directory / 'device.json').read_text())
                         for directory in (self.credentials, self.root / 'other')]
        self.device_token = first['token']
        self.alias_proofs = {item['token']: alias_key_proof(item['alias_key']) for item in (first, second)}
        self.server = TestServer(create_app(self.db, self.key))
        await self.server.start_server(ssl=self.server_tls)
        self.addAsyncCleanup(self.server.close)
        self.url = str(self.server.make_url('')).rstrip('/')
        self.session = aiohttp.ClientSession()
        self.addAsyncCleanup(self.session.close)
        self.settings = {URL: self.url, CA_FILE: str(self.certificate),
                         CREDENTIALS: str(self.credentials / 'device.json')}

    async def request(self, route='/api/portal', *, role=None, body=None, status=200, supports_alias=True):
        token = getattr(self, role) if role else ''
        headers = {'Authorization': f'Bearer {token}'}
        if route == '/api/device/sync' and supports_alias and token in self.alias_proofs:
            headers[ALIAS_KEY_HEADER] = self.alias_proofs[token]
        async with self.session.request('GET' if body is None else 'POST', self.url + route, ssl=self.tls,
                                        headers=headers, json=body) as response:
            data = await response.json()
            self.assertEqual(response.status, status, data)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            return data

    async def test_revoke_device_closes_all_scopes_on_live_relay(self):
        other = self.root / 'other'
        second = json.loads((other / 'device.json').read_text())
        self.other_device = second['token']
        self.other_guardian = (other / 'guardian.token').read_text().strip()
        group, learner = '1' * 20, 'a' * 20
        scopes = [f'{identifier}:{group}' for identifier in (self.device_id, second['device_id'])]
        family_key, cohort_key = self.root / 'family.token', self.root / 'cohort.token'
        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            store.issue_household(family_key, label='换机家庭')
            cohort_id = store.provision_cohort('联合班级', scopes, cohort_key)
        self.family = family_key.read_text().strip()
        self.cohort = cohort_key.read_text().strip()
        day = date.today().isoformat()
        policy = {'daily_minutes': 8, 'words': []}
        snapshot = {'profiles': {learner: group}, 'daily': [[learner, day, '日常自理', 1, 1, 0, 0]]}
        upload = dict(applied=0, policy=policy, day=day, seconds=0, locked=False,
                      snapshot=snapshot, snapshot_id=digest(canonical(snapshot)))
        for role in ('device_token', 'other_device'):
            await self.request('/api/device/sync', role=role, body=upload)
        for token in (self.guardian, self.other_guardian):
            await self.request('/api/portal/family', role='family', body=dict(action='attach_device', key=token))
        await self.request('/api/portal/family', role='family', body=dict(action='add_child', label='孩子'))
        child = (await self.request(role='family'))['children'][0]['id']
        for identifier in (self.device_id, second['device_id']):
            await self.request('/api/portal/family', role='family', body=dict(action='link_profile', child=child,
                                                                                 device=identifier, profile=learner))
        for role in ('family', 'cohort'):
            self.assertEqual((await self.request(role=role))['report']['completed'], 2)
        pending = dict(revision=0, daily_minutes=25, words=[])
        self.assertTrue((await self.request('/api/portal/policy', role='guardian', body=pending))['pending'])

        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            stale = store.row(self.device_id)
            key_file = self.root / 'database.key'
            key_file.write_text(self.key + '\n')
            key_file.chmod(0o600)
            command = [sys.executable, '-m', 'desktopcat.remote_server', '--db', str(self.db), '--key-file',
                       str(key_file), 'revoke-device', '--device-id', self.device_id]
            for message in ('设备远程授权已撤销', '此前已撤销'):
                result = await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True, check=True)
                self.assertIn(message, result.stdout)
                self.assertNotIn(self.guardian, result.stdout)
            with self.assertRaises(web.HTTPUnauthorized):
                store.exchange(stale, upload)
            with self.assertRaises(ValueError):
                store.rotate(self.device_id, 'guardian', self.root / 'invalid.token')
            with self.assertRaises(ValueError):
                store.update_cohort(cohort_id, scopes)
            with self.assertRaises(ValueError):
                store.revoke_device('0' * 32)
            retired = store.db.execute('SELECT * FROM remote_devices WHERE id=?', (self.device_id,)).fetchone()
            self.assertIsNotNone(retired['revoked_at'])
            self.assertIsNone(retired['desired'])
            self.assertIsNone(retired['alias_key'])
            self.assertEqual(retired['revision'], retired['applied'])
            self.assertEqual(retired['snapshot_id'], upload['snapshot_id'])
            for role in ('device', 'guardian', 'teacher'):
                self.assertNotEqual(retired[f'{role}_hash'], stale[f'{role}_hash'])
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM remote_household_links WHERE device_id=?',
                                              (self.device_id,)).fetchone()[0], 0)

        await self.request('/api/device/sync', role='device_token', body=upload, status=401)
        for role in ('guardian', 'teacher'):
            for route in ('/api/portal', '/api/portal/safety', '/api/portal/report.pdf'):
                await self.request(route, role=role, status=401)
        await self.request('/api/portal/policy', role='guardian', body=pending, status=401)
        await self.request('/api/portal/policy', role='guardian', body=['invalid'], status=401)
        await self.request('/api/portal/policy?device=' + self.device_id, role='family', body=pending, status=404)
        await self.request('/api/portal/family', role='family', body=dict(action='attach_device', key=self.guardian), status=400)
        for role in ('family', 'cohort', 'other_guardian'):
            self.assertEqual((await self.request(role=role))['report']['completed'], 1)
        self.assertEqual((await self.request(role='cohort'))['coverage']['devices'], 1)
        self.assertEqual([item['id'] for item in (await self.request(role='family'))['safety']], [second['device_id']])
        local = LocalMemoryStore()
        self.addCleanup(local.close)
        parent = ParentControls(local, '012345')
        LearningAccounts(local, parent)
        parent.change(dict(action='save', pin='012345', **policy))
        link = RemoteLink(local, parent, self.settings)
        with self.assertRaisesRegex(RuntimeError, '凭据已失效'):
            await link.exchange(self.session)
        self.assertEqual(parent.status()['daily_minutes'], 8)
        replacement = self.root / 'replacement-device'
        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            replacement_id = store.provision('重新配对的设备', replacement)
        new_link = RemoteLink(local, parent, {**self.settings, CREDENTIALS: str(replacement / 'device.json')})
        await new_link.exchange(self.session)
        self.assertNotEqual(replacement_id, self.device_id)
        self.assertEqual(parent.status()['daily_minutes'], 8)
        self.replacement_guardian = (replacement / 'guardian.token').read_text().strip()
        self.assertEqual((await self.request(role='replacement_guardian'))['policy']['daily_minutes'], 8)

    async def test_tls_privacy_roles_and_the_real_policy_roundtrip(self):
        with self.assertRaises(aiohttp.ClientConnectorCertificateError):
            async with self.session.get(self.url + '/api/portal'):
                self.fail('untrusted certificate was accepted')
        initial = await self.request(role='guardian')
        self.assertFalse(initial['online'])
        await self.request(role='device_token', status=401)
        await self.request('/api/device/sync', role='guardian', body={}, status=401)
        await self.request('/api/portal/policy', role='teacher', status=401,
                           body=dict(revision=0, daily_minutes=5, words=['临时词']))

        local = LocalMemoryStore(self.root / 'device.db')
        self.addCleanup(local.close)
        parent = ParentControls(local, '012345')
        accounts = LearningAccounts(local, parent)
        data = accounts.update_roster(dict(action='save_class', name='禁止上传的班级'))
        group = data['classes'][0]['id']
        data = accounts.update_roster(dict(action='save_learner', name='禁止上传的小名', age_group='3-5', class_id=group))
        uid = data['profiles'][0]['user_id']
        local.add_episode(uid, '绝不上传的私人对话')
        card = local.education.start(uid, 'habits', None)
        local.education.answer(uid, card['id'], card['revision'], '洗手')
        guest = local.education.start('guest', 'color', None)
        local.education.answer('guest', guest['id'], guest['revision'], '红色')
        link = RemoteLink(local, parent, self.settings)
        await link.exchange(self.session)
        self.assertIsNotNone(link.last_sync)
        portal = await self.request(role='guardian')
        self.assertTrue(portal['online'])
        report = portal['report']
        self.assertEqual(report['completed'], 1)
        self.assertEqual(report['skills'][0]['label'], '日常自理')
        self.assertEqual(report['groups'], [link.roster_codes(data['profiles'], data['classes'])['groups'][group]])
        serialized = json.dumps(portal, ensure_ascii=False)
        for private in ('禁止上传的班级', '禁止上传的小名', '绝不上传的私人对话', uid, self.device_token, '颜色辨认'):
            self.assertNotIn(private, serialized)
        teacher_view = await self.request(role='teacher')
        self.assertNotIn('policy', teacher_view)
        self.assertEqual(teacher_view['report'], report)
        self.other_guardian = (self.root / 'other' / 'guardian.token').read_text().strip()
        self.assertIsNone((await self.request(role='other_guardian'))['report'])
        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            path = self.root / 'replacement.token'
            store.rotate(self.device_id, 'teacher', path)
        await self.request(role='teacher', status=401)
        self.teacher = path.read_text().strip()
        self.assertEqual((await self.request(role='teacher'))['report'], report)

        pending = await self.request('/api/portal/policy', role='guardian',
                                     body=dict(revision=0, daily_minutes=12, words=['临时词']))
        self.assertTrue(pending['pending'])
        status = await self.request('/api/portal/safety', role='guardian')
        self.assertEqual(status['device'], pending)
        self.assertNotIn('report', status)
        teacher_status = (await self.request('/api/portal/safety', role='teacher'))['device']
        for key in ('policy', 'revision', 'pending'):
            self.assertNotIn(key, teacher_status)
        self.assertEqual(parent.status()['daily_minutes'], 0)
        stale = await self.request('/api/portal/policy', role='guardian', status=409,
                                   body=dict(revision=0, daily_minutes=7, words=[]))
        self.assertEqual(stale['current'], pending)
        parent.takeover()
        await link.exchange(self.session)
        self.assertEqual(parent.status()['daily_minutes'], 12)
        self.assertTrue(parent.status()['locked'])
        await link.exchange(self.session)
        applied = await self.request(role='guardian')
        self.assertFalse(applied['pending'])
        self.assertTrue(applied['locked'])
        self.assertFalse((await self.request('/api/portal/safety', role='guardian'))['device']['pending'])
        parent.change(dict(action='unlock', pin='012345'))
        self.assertEqual(parent.block('这是临 时词')[0], 'custom')

        parent.change(dict(action='save', pin='012345', daily_minutes=20, words=['本机词']))
        link._apply(dict(revision=1, policy=dict(daily_minutes=12, words=['临时词'])))
        await link.exchange(self.session)
        self.assertEqual((await self.request(role='guardian'))['policy']['daily_minutes'], 20)
        # Removing the active profile changes the full snapshot, clearing its remote statistics.
        accounts.update_roster(dict(action='save_learner', name='禁止上传的小名', user_id=uid,
                                   age_group='3-5', class_id=group, archived=True))
        await link.exchange(self.session)
        self.assertEqual((await self.request(role='guardian'))['report']['learners'], [])
        await self.server.close()
        with self.assertRaises(aiohttp.ClientConnectionError):
            await link.exchange(self.session)
        self.assertEqual(parent.block('这是本机词')[0], 'custom')
        with closing(sqlite3.connect(self.db)) as unkeyed, self.assertRaises(sqlite3.DatabaseError):
            unkeyed.execute('SELECT 1 FROM remote_devices')
        self.assertNotIn(self.guardian.encode(), self.db.read_bytes())

    async def test_rotating_device_credentials_preserves_family_and_cohort_reports(self):
        old_path = self.credentials / 'device.json'
        new_path = self.root / 'new-device.json'
        family_token, cohort_token = self.root / 'rotation-family.token', self.root / 'rotation-cohort.token'
        memory = LocalMemoryStore(self.root / 'rotation.db')
        self.addCleanup(memory.close)
        parent = ParentControls(memory, '012345')
        accounts = LearningAccounts(memory, parent)
        roster = accounts.update_roster({'action': 'save_class', 'name': '星星班'})
        group_id = roster['classes'][0]['id']
        roster = accounts.update_roster({'action': 'save_learner', 'name': '本机称呼', 'age_group': '3-5',
                                         'class_id': group_id})
        uid = roster['profiles'][0]['user_id']
        card = memory.education.start(uid, 'habits', None)
        memory.education.answer(uid, card['id'], card['revision'], '洗手')
        memory.complete_material(uid, 'book', 10)
        memory.complete_material(uid, 'stroke', 20)
        before = RemoteLink(memory, parent, self.settings)
        await before.exchange(self.session)
        codes = before.roster_codes(roster['profiles'], roster['classes'])

        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            store.issue_household(family_token, label='轮换验收家庭')
            store.provision_cohort('轮换验收班级', [f"{self.device_id}:{codes['groups'][group_id]}"], cohort_token)
        self.family = family_token.read_text().strip()
        self.cohort = cohort_token.read_text().strip()
        await self.request('/api/portal/family', role='family', body={'action': 'attach_device', 'key': self.guardian})
        await self.request('/api/portal/family', role='family', body={'action': 'add_child', 'label': '孩子 A'})
        child = (await self.request(role='family'))['children'][0]['id']
        await self.request('/api/portal/family', role='family', body={'action': 'link_profile', 'child': child,
                           'device': self.device_id, 'profile': codes['learners'][uid]})
        reports = {role: (await self.request(role=role))['report'] for role in ('family', 'cohort')}
        self.assertEqual([item['completed'] for item in reports.values()], [1, 1])
        for report in reports.values():
            self.assertEqual((report['materials']['book'], report['materials']['stroke'],
                              report['materials']['participated']), (1, 1, 1))
        await self.request('/api/device/sync', role='device_token', body={}, status=412, supports_alias=False)

        key_file = self.root / 'rotation-key'
        key_file.write_text(self.key + '\n')
        key_file.chmod(0o600)
        command = [sys.executable, '-m', 'desktopcat.remote_server', '--db', str(self.db), '--key-file', str(key_file),
                   'rotate', '--device-id', self.device_id, '--role', 'device', '--out', str(new_path)]
        result = await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True, check=True)
        self.assertIn('原凭据已撤销', result.stdout)
        old, new = json.loads(old_path.read_text()), json.loads(new_path.read_text())
        self.assertTrue(all(value not in result.stdout for value in (old['token'], new['token'], new['alias_key'])))
        self.assertNotEqual(old['token'], new['token'])
        self.assertEqual(old['alias_key'], new['alias_key'])
        self.assertNotIn(new['alias_key'], {old['token'], new['token']})
        with self.assertRaisesRegex(RuntimeError, '凭据已失效'):
            await before.exchange(self.session)
        after = RemoteLink(memory, parent, {**self.settings, CREDENTIALS: str(new_path)})
        self.assertEqual(after.roster_codes(roster['profiles'], roster['classes']), codes)
        wrong = self.root / 'wrong-alias-key.json'
        wrong.write_text(canonical(dict(new, alias_key='x' * 43)))
        wrong.chmod(0o600)
        invalid = RemoteLink(memory, parent, {**self.settings, CREDENTIALS: str(wrong)})
        with self.assertRaisesRegex(RuntimeError, '完整设备凭据'):
            await invalid.exchange(self.session)
        await after.exchange(self.session)
        for role, report in reports.items():
            current = await self.request(role=role)
            self.assertEqual(current['report'], report)
            self.assertNotIn(new['alias_key'], json.dumps(current))

    async def test_legacy_device_first_rotation_migrates_without_resetting_codes(self):
        old_db = self.root / 'legacy-relay.db'
        encrypted_copy(self.db, old_db, self.key, source_key=self.key)
        with closing(connect(old_db, key=self.key)) as db, db:
            db.execute('ALTER TABLE remote_devices DROP COLUMN alias_key')
        legacy_relay = TestServer(create_app(old_db, self.key))
        await legacy_relay.start_server(ssl=self.server_tls)
        self.addAsyncCleanup(legacy_relay.close)
        original = self.root / 'legacy-device.json'
        original.write_text(canonical(dict(device_id=self.device_id, token=self.device_token)) + '\n')
        original.chmod(0o600)
        settings = {**self.settings, URL: str(legacy_relay.make_url('')).rstrip('/'), CREDENTIALS: str(original)}
        memory = LocalMemoryStore()
        self.addCleanup(memory.close)
        parent = ParentControls(memory, '012345')
        LearningAccounts(memory, parent)
        older = RemoteLink(memory, parent, settings)
        codes = older.roster_codes([{'user_id': 'learner_fixture'}], [{'id': 'class_fixture'}])
        await older.exchange(self.session)

        occupied = self.root / 'existing-device.json'
        occupied.write_text('existing output')
        output = self.root / 'migrated-device.json'
        store = RemoteStore(old_db, self.key)
        with closing(store.db):
            with self.assertRaisesRegex(ValueError, 'previous-device-credentials'):
                store.rotate(self.device_id, 'device', output)
            with self.assertRaisesRegex(ValueError, '不匹配'):
                store.rotate(self.device_id, 'device', output, previous=self.root / 'other' / 'device.json')
            with self.assertRaises(FileExistsError):
                store.rotate(self.device_id, 'device', occupied, previous=original)
            self.assertEqual(occupied.read_text(), 'existing output')
            with patch('desktopcat.remote_server.os.fsync', side_effect=OSError('测试输出中断')):
                with self.assertRaisesRegex(OSError, '测试输出中断'):
                    store.rotate(self.device_id, 'device', output, previous=original)
            self.assertFalse(output.exists())
            self.assertIsNone(store.row(self.device_id)['alias_key'])
            await older.exchange(self.session)
        key_file = self.root / 'legacy-rotation-key'
        key_file.write_text(self.key + '\n')
        key_file.chmod(0o600)
        command = [sys.executable, '-m', 'desktopcat.remote_server', '--db', str(old_db), '--key-file', str(key_file),
                   'rotate', '--device-id', self.device_id, '--role', 'device', '--out', str(output),
                   '--previous-device-credentials', str(original)]
        result = await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True, check=True)
        self.assertIn('原凭据已撤销', result.stdout)
        with self.assertRaisesRegex(RuntimeError, '凭据已失效'):
            await older.exchange(self.session)
        rotated = RemoteLink(memory, parent, {**settings, CREDENTIALS: str(output)})
        self.assertEqual(rotated.roster_codes([{'user_id': 'learner_fixture'}], [{'id': 'class_fixture'}]), codes)
        await rotated.exchange(self.session)

    async def test_restored_device_recovers_policy_and_open_takeover_over_https(self):
        device_db = self.root / 'device.db'
        backup = self.root / 'device-backup.db'
        key = 'cd' * 32
        with closing(LocalMemoryStore(device_db, db_key=key)) as device:
            parent = ParentControls(device, '012345')
            LearningAccounts(device, parent)
            link = RemoteLink(device, parent, self.settings)
            parent.change(dict(action='save', pin='012345', daily_minutes=30, words=['旧设置']))
            await link.exchange(self.session)
        encrypted_copy(device_db, backup, key, source_key=key)

        with closing(LocalMemoryStore(device_db, db_key=key)) as device:
            parent = ParentControls(device, '012345')
            link = RemoteLink(device, parent, self.settings)
            await self.request('/api/portal/policy', role='guardian',
                               body=dict(revision=0, daily_minutes=10, words=['远程设置']))
            await link.exchange(self.session)
            roster = LearningAccounts(device, parent).update_roster(dict(
                action='save_learner', name='备用测试档案', age_group='3-5'))
            child = roster['profiles'][0]['user_id']
            card = device.education.start(child, 'habits', None)
            device.education.answer(child, card['id'], card['revision'], '洗手')
            parent.change(dict(action='save', pin='012345', daily_minutes=8, words=['最新设置']))
            parent.takeover()
            incident = parent.incident()
            await link.exchange(self.session)
        before = await self.request(role='guardian')
        self.assertTrue(before['locked'])
        self.assertFalse(before['pending'])
        self.assertEqual(before['report']['completed'], 1)
        snapshot = {'profiles': {}, 'daily': []}
        await self.request('/api/device/sync', role='device_token', status=409, body=dict(
            applied=0, policy={'daily_minutes': 30, 'words': ['旧设置']}, day=date.today().isoformat(),
            seconds=0, locked=False, snapshot=snapshot, snapshot_id=digest(canonical(snapshot))))
        seen = await self.request('/api/portal/safety', role='guardian',
                                  body={'device': self.device_id, 'incident': incident['id']})
        old_relay = self.root / 'relay-backup.db'
        encrypted_copy(self.db, old_relay, self.key, source_key=self.key)

        pending_backup = self.root / 'second-device-backup.db'
        encrypted_copy(backup, pending_backup, key, source_key=key)
        for path, minutes, words in ((backup, 8, ['最新设置']), (pending_backup, 6, ['待生效设置'])):
            if path == pending_backup:
                await self.request('/api/portal/policy', role='guardian',
                                   body=dict(revision=1, daily_minutes=minutes, words=words))
            with closing(LocalMemoryStore(path, db_key=key)) as restored:
                parent = ParentControls(restored, '012345')
                link = RemoteLink(restored, parent, self.settings)
                self.assertEqual(parent.status()['daily_minutes'], 30)
                self.assertFalse(parent.status()['locked'])
                await link.exchange(self.session)
                self.assertIsNone(link.last_sync)
                self.assertEqual(parent.status()['daily_minutes'], minutes)
                self.assertEqual(parent.status()['words'], words)
                self.assertTrue(parent.status()['locked'])
                self.assertEqual(parent.incident(), incident)
                portal = await self.request(role='guardian')
                self.assertEqual(portal['last_seen'], before['last_seen'])
                self.assertEqual(portal['report'], before['report'])
                self.assertEqual(portal['pending'], path == pending_backup)

                await link.exchange(self.session)
                self.assertIsNotNone(link.last_sync)
                portal = await self.request(role='guardian')
                self.assertFalse(portal['pending'])
                self.assertEqual(portal['policy'], {'daily_minutes': minutes, 'words': words})
                self.assertEqual(portal['report']['completed'], 0)
                self.assertEqual(portal['safety'][0]['incident'], seen['incident'])
                before = portal

        relay = TestServer(create_app(old_relay, self.key))
        await relay.start_server(ssl=self.server_tls)
        self.addAsyncCleanup(relay.close)
        with closing(LocalMemoryStore(pending_backup, db_key=key)) as restored:
            parent = ParentControls(restored, '012345')
            # A relay restored to before this device revision must still refuse to overwrite either side.
            link = RemoteLink(restored, parent, {**self.settings, URL: str(relay.make_url('')).rstrip('/')})
            with self.assertRaisesRegex(RuntimeError, '中继策略版本'):
                await link.exchange(self.session)
            self.assertEqual(parent.status()['daily_minutes'], 6)
            self.assertTrue(parent.status()['locked'])
            self.assertIsNone(link.last_sync)

            link = RemoteLink(restored, parent, self.settings)
            await link.exchange(self.session)
            parent.change(dict(action='unlock', pin='012345'))
            await link.exchange(self.session)
            closed = (await self.request(role='guardian'))['safety'][0]
            self.assertFalse(closed['locked'])
            self.assertIsNotNone(closed['incident']['closed'])
            self.assertEqual(closed['incident']['seen'], seen['incident']['seen'])

    async def test_same_policy_backup_recovers_open_takeover_without_undoing_local_unlock(self):
        live, backup = self.root / 'same-policy.db', self.root / 'same-policy-backup.db'
        previous = self.root / 'same-policy-previous-incident.db'
        previous_open = self.root / 'same-policy-previous-open.db'
        key = 'ef' * 32
        with closing(LocalMemoryStore(live, db_key=key)) as device:
            parent = ParentControls(device, '012345')
            LearningAccounts(device, parent)
            link = RemoteLink(device, parent, self.settings)
            await link.exchange(self.session)
            parent.change(dict(action='save', pin='012345', daily_minutes=18, words=['备份中的设置']))
            encrypted_copy(live, backup, key, source_key=key)
            with patch('desktopcat.parent_controls.time.time', return_value=2):
                parent.takeover()
                encrypted_copy(live, previous_open, key, source_key=key)
                parent.change(dict(action='unlock', pin='012345'))
            encrypted_copy(live, previous, key, source_key=key)
            parent.change(dict(action='save', pin='012345', daily_minutes=12, words=['主库中的设置']))
            parent.takeover()
            original = parent.incident()
            await link.exchange(self.session)
        saved = {'daily_minutes': 18, 'words': ['备份中的设置']}
        for path, policy in ((backup, saved), (previous_open, saved),
                             (previous, {'daily_minutes': 6, 'words': ['待确认设置']})):
            if path == previous:
                await self.request('/api/portal/policy', role='guardian', body=dict(revision=0, **policy))
            before = await self.request('/api/portal/safety', role='guardian')
            self.assertTrue(before['device']['locked'])
            with closing(LocalMemoryStore(path, db_key=key)) as device:
                parent = ParentControls(device, '012345')
                link = RemoteLink(device, parent, self.settings)
                self.assertEqual(parent.status()['locked'], path == previous_open)
                await link.exchange(self.session)
                self.assertEqual(parent.incident(), original)
                self.assertEqual(parent.status()['daily_minutes'], policy['daily_minutes'])
                self.assertTrue(parent.status()['locked'])
                self.assertEqual(await self.request('/api/portal/safety', role='guardian'), before)
                await link.exchange(self.session)
                confirmed = (await self.request('/api/portal/safety', role='guardian'))['device']
                self.assertEqual(confirmed['policy'], policy)
                self.assertFalse(confirmed['pending'])

        with closing(LocalMemoryStore(previous, db_key=key)) as device:
            parent = ParentControls(device, '012345')
            parent.change(dict(action='unlock', pin='012345'))
            closed = parent.incident()
            fresh_link = RemoteLink(device, parent, self.settings)
            await fresh_link.exchange(self.session)
            self.assertFalse(parent.status()['locked'])
            self.assertEqual(parent.incident(), closed)
            await fresh_link.exchange(self.session)
            remote = await self.request('/api/portal/safety', role='guardian')
            self.assertFalse(remote['device']['locked'])
            self.assertEqual(remote['devices'][0]['incident']['closed'], closed['closed'])

    async def test_device_worker_starts_automatically_and_plain_http_is_rejected(self):
        status = self.root / '.env'
        status.write_text(''.join(f'{name}="{value}"\n' for name, value in self.settings.items()))
        device = TestServer(create_device(settings_file=status, memory_db=self.root / 'local.db'))
        await device.start_server()
        self.addAsyncCleanup(device.close)
        async with asyncio.timeout(3):
            while device.app[EMBODIED].remote.last_sync is None:
                await asyncio.sleep(.02)
        self.assertEqual((await self.request(role='guardian'))['day'], date.today().isoformat())
        insecure = TestServer(create_app(self.db, self.key))
        await insecure.start_server()
        self.addAsyncCleanup(insecure.close)
        async with self.session.get(insecure.make_url('/api/portal')) as response:
            self.assertEqual(response.status, 403)
        bad = {**self.settings, URL: 'http://127.0.0.1'}
        memory = device.app[EMBODIED].memory
        self.assertFalse(RemoteLink(memory, ParentControls(memory, '012345'), bad).status()['configured'])

    async def test_takeover_is_private_scoped_and_only_local_pin_restores_interaction(self):
        config = self.root / 'local-safety.env'
        config.write_text('DESKTOPCAT_PARENT_PIN=012345\n')
        path = self.root / 'local-safety.db'
        device = TestServer(create_device(settings_file=config, memory_db=path))
        await device.start_server()
        self.addAsyncCleanup(device.close)
        embodied = device.app[EMBODIED]
        embodied.agent.api_key = ''
        link = RemoteLink(embodied.memory, embodied.parent, self.settings)
        await link.exchange(self.session)
        route = '/api/portal/safety'
        self.assertIsNone((await self.request(route, role='guardian'))['devices'][0]['incident'])

        async def post(path, body, status=200):
            async with self.session.post(device.make_url('/api/embodied/' + path), json=body,
                                         headers={'Host': '127.0.0.1:8081'}) as response:
                self.assertEqual(response.status, status)
                return await response.json()

        await post('parent', {'action': 'save', 'pin': '012345', 'daily_minutes': 0, 'words': ['积木']})
        private = '有人因为积木欺负我，我的电话是00000000。'
        blocked = await post('chat', {'text': private})
        self.assertEqual((blocked['blocked'], blocked['risk']), (True, 'adult'))
        self.assertNotIn('00000000', repr(blocked))
        original = embodied.parent.incident()
        embodied.parent.takeover()
        self.assertEqual(embodied.parent.incident(), original)
        with closing(LocalMemoryStore(path)) as restarted:
            self.assertEqual(ParentControls(restarted, '012345').incident(), original)
        await link.exchange(self.session)
        guardian = (await self.request(role='guardian'))['safety'][0]
        self.assertTrue(guardian['locked'])
        alert = guardian['incident']
        self.assertEqual(alert, {**original, 'seen': None})
        self.assertNotIn(private, json.dumps(guardian, ensure_ascii=False))
        teacher = (await self.request(route, role='teacher'))['devices'][0]
        self.assertTrue(teacher['locked'])
        self.assertNotIn('incident', teacher)

        account = self.root / 'safety-family.token'
        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            store.issue_household(account, label='测试家庭')
        self.family = account.read_text().strip()
        self.other_guardian = (self.root / 'other' / 'guardian.token').read_text().strip()
        mark = dict(device=self.device_id, incident=alert['id'])
        await self.request(route, role='family', body=mark, status=404)
        await self.request(route, role='other_guardian', body=mark, status=404)
        await self.request(route, role='teacher', body=mark, status=401)
        await self.request(route, role='device_token', status=401)
        await self.request('/api/portal/family', role='family', body=dict(action='attach_device', key=self.guardian))
        self.assertEqual((await self.request(role='family'))['safety'], [guardian])
        self.assertIsNone((await self.request(route, role='family'))['device'])
        selected = await self.request(route + '?device=' + self.device_id, role='family')
        self.assertEqual(selected['devices'], [guardian])
        self.assertTrue(selected['device']['locked'])
        self.assertIn('policy', selected['device'])
        unrelated = json.loads((self.root / 'other' / 'device.json').read_text())['device_id']
        self.assertIsNone((await self.request(route + '?device=' + unrelated, role='family'))['device'])
        await self.request(route + '?device=invalid', role='family', status=400)
        seen = await self.request(route, role='family', body=mark)
        self.assertTrue(seen['locked'])
        self.assertIsNotNone(seen['incident']['seen'])
        self.assertEqual(await self.request(route, role='guardian', body=mark), seen)
        self.assertTrue(embodied.parent.status()['locked'])
        await post('education', {'user_id': 'guest', 'action': 'start', 'topic': 'color'}, 423)
        await post('parent', {'action': 'unlock', 'pin': '000000'}, 400)
        self.assertIsNone(embodied.parent.incident()['closed'])
        await post('parent', {'action': 'unlock', 'pin': '012345'})
        await link.exchange(self.session)
        restored = (await self.request(route, role='guardian'))['devices'][0]
        self.assertFalse(restored['locked'])
        self.assertIsNotNone(restored['incident']['closed'])
        self.assertEqual(restored['incident']['seen'], seen['incident']['seen'])
        await post('education', {'user_id': 'guest', 'action': 'start', 'topic': 'color'})

        # Keep the latest alert even if the parent resolved it before the next outbound sync.
        await post('chat', {'text': private})
        await post('parent', {'action': 'unlock', 'pin': '012345'})
        await link.exchange(self.session)
        next_event = (await self.request(route, role='guardian'))['devices'][0]['incident']
        self.assertNotEqual(next_event['id'], alert['id'])
        self.assertIsNone(next_event['seen'])
        self.assertIsNotNone(next_event['closed'])
        await self.request(route, role='family', body=mark, status=409)

    async def test_device_keeps_syncing_with_an_older_relay(self):
        payloads = []

        async def old_sync(request):
            body = await request.json()
            payloads.append(body)
            if 'incident' in body or 'materials' in body.get('snapshot', {}):
                return web.json_response({'error': 'unsupported field'}, status=400)
            return web.json_response(dict(device_id=self.device_id, snapshot_id=body['snapshot_id'], changes=None))

        old = web.Application()
        old.router.add_post('/api/device/sync', old_sync)
        server = TestServer(old)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(self.certificate, self.root / 'tls.key')
        await server.start_server(ssl=tls)
        self.addAsyncCleanup(server.close)
        local = self.enterContext(closing(LocalMemoryStore(self.root / 'older-relay.db')))
        parent = ParentControls(local, '012345')
        LearningAccounts(local, parent)
        link = RemoteLink(local, parent, {**self.settings, URL: str(server.make_url('')).rstrip('/')})
        link.supports_incident = True  # Relay was downgraded while the device was running.
        link.supports_materials = True
        parent.takeover()
        with self.assertRaisesRegex(RuntimeError, 'HTTP 400'):
            await link.exchange(self.session)
        await link.exchange(self.session)
        self.assertNotIn('incident', payloads[-1])
        self.assertNotIn('materials', payloads[-1]['snapshot'])
        self.assertTrue(payloads[-1]['locked'])
        self.assertTrue(parent.status()['locked'])
        self.assertIsNotNone(link.last_sync)

    async def test_report_distinguishes_zero_events_from_an_unconfirmed_upload(self):
        day = '2026-12-02'
        route = '/api/portal?period=week&date=' + day
        self.assertEqual((await self.request(route, role='teacher'))['report']['coverage']['available'], 0)
        snapshot = {'profiles': {'a' * 20: ''}, 'daily': []}
        key = digest(canonical(snapshot))
        payload = {'applied': 0, 'policy': {'daily_minutes': 0, 'words': []}, 'day': day, 'seconds': 0,
                   'locked': False, 'snapshot_id': key, 'snapshot': snapshot}
        await self.request('/api/device/sync', role='device_token', body=payload)
        report = (await self.request(route, role='teacher'))['report']
        self.assertEqual((report['completed'], report['coverage']['complete']), (0, 1))
        payload.pop('snapshot')
        payload.update(day='2026-12-03', snapshot_id='0' * 64)
        ack = await self.request('/api/device/sync', role='device_token', body=payload)
        self.assertEqual(ack['snapshot_id'], key)
        report = (await self.request(route, role='teacher'))['report']
        self.assertEqual(report['coverage']['latest'], day)
        payload['snapshot_id'] = key
        await self.request('/api/device/sync', role='device_token', body=payload)
        report = (await self.request(route, role='teacher'))['report']
        self.assertEqual(report['coverage']['latest'], payload['day'])

    async def test_cohort_reports_merge_only_authorized_groups_and_rotate_access(self):
        left_code, right_code, unshared = '1' * 20, '2' * 20, '3' * 20
        alias, outside = 'a' * 20, 'b' * 20
        left = f'{self.device_id}:{left_code}'
        second = json.loads((self.root / 'other' / 'device.json').read_text())
        self.other_device = second['token']
        right = f"{second['device_id']}:{right_code}"
        issued = self.root / 'class.token'
        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            offline = store.provision('未同步设备', self.root / 'third')
            third = f'{offline}:{right_code}'
            cohort_id = store.provision_cohort('跨设备星星班', [left, right, third], issued)
        self.cohort_teacher = issued.read_text().strip()

        chosen = '2026-12-02'
        for role, group, count in [('device_token', left_code, 2), ('other_device', right_code, 3)]:
            snapshot = {'profiles': {alias: group, outside: unshared}, 'daily': [
                [alias, chosen, '日常自理', count, 1, 1, 0],
                [outside, chosen, '颜色辨认', 12, 12, 0, 0],
                [alias, '2026-11-26', '日常自理', 9, 9, 0, 0]]}
            if role == 'device_token':
                snapshot['materials'] = [[alias, chosen, 2, 1], [outside, chosen, 4, 0], [alias, '2026-11-26', 1, 0]]
            payload = {'applied': 0, 'policy': {'daily_minutes': 0, 'words': []}, 'day': chosen, 'seconds': 0,
                       'locked': False, 'snapshot_id': digest(canonical(snapshot)), 'snapshot': snapshot}
            await self.request('/api/device/sync', role=role, body=payload)
            if role == 'device_token':
                for bad_rows in ([[alias, chosen, 1, 0, '朗读内容']], [[left_code, chosen, 1, 0]],
                                 [[alias, chosen, 1, 0]] * 2, [[alias, chosen, True, 1]]):
                    invalid = {**snapshot, 'materials': bad_rows}
                    await self.request('/api/device/sync', role=role,
                                       body={**payload, 'snapshot': invalid, 'snapshot_id': digest(canonical(invalid))},
                                       status=400)

        portal = await self.request(role='cohort_teacher')
        self.assertEqual(portal['role'], 'cohort_teacher')
        self.assertEqual(portal['label'], '跨设备星星班')
        self.assertEqual(portal['coverage'], {'devices': 3, 'synced': 2, 'online': 2})
        report = portal['report']
        self.assertEqual({key: report['coverage'][key] for key in ('devices', 'available', 'complete', 'latest')},
                         {'devices': 3, 'available': 2, 'complete': 2, 'latest': chosen})
        self.assertIn('2/3 台设备', report['coverage']['notice'])
        self.assertEqual((report['participated'], report['completed'], report['groups']), (2, 5, []))
        self.assertEqual(report['skills'], [{'label': '日常自理', 'completed': 5, 'correct': 2, 'hints': 2, 'unclear': 0}])
        labels = {row['label'] for row in report['learners']}
        self.assertEqual(len(labels), 2)
        self.assertNotIn(alias, labels)
        self.assertNotIn('policy', portal)
        self.assertNotIn('桌面伙伴 A', str(portal))
        practice = report['materials']
        self.assertEqual((practice['book'], practice['stroke'], practice['participated'], practice['partial']),
                         (2, 1, 1, True))
        self.assertLessEqual({row['label'] for row in practice['learners']}, labels)
        by_class = await self.request('/api/portal?group=' + unshared, role='teacher')
        self.assertEqual(by_class['report']['materials']['book'], 4)
        await self.request('/api/device/capabilities', role='teacher', status=401)
        pdf_route = '/api/portal/report.pdf?period=week&date=' + chosen
        await self.request(pdf_route, role='device_token', status=401)
        await self.request(pdf_route + '&group=' + unshared, role='cohort_teacher', status=400)
        with patch('desktopcat.reports.render_pdf', return_value=b'%PDF-1.4') as render:
            async with self.session.get(self.url + pdf_route, ssl=self.tls,
                                        headers={'Authorization': 'Bearer ' + self.cohort_teacher}) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.content_type, 'application/pdf')
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                self.assertEqual(await response.read(), b'%PDF-1.4')
            exported = render.call_args.args[0]
            self.assertIn(report['coverage']['notice'], exported.subtitle)
            self.assertEqual({row[0] for row in exported.tables[0].rows}, labels)
            self.assertEqual(exported.tables[1].rows, (('日常自理', 5, 2, 2, 0),))
            self.assertEqual(exported.tables[2].heading, '绘本与笔画')
            self.assertEqual([row[1:] for row in exported.tables[2].rows], [(2, 1)])
        monthly = await self.request('/api/portal?period=month&date=2026-11', role='cohort_teacher')
        self.assertEqual(monthly['report']['completed'], 18)
        self.assertEqual(monthly['report']['materials']['book'], 1)
        oldest = await self.request('/api/portal?period=week&date=2026-09-01', role='cohort_teacher')
        self.assertEqual((oldest['report']['coverage']['available'], oldest['report']['coverage']['complete']), (2, 0))
        expired = await self.request('/api/portal?period=month&date=2026-08', role='cohort_teacher')
        self.assertEqual(expired['report']['coverage']['available'], 0)
        self.assertIn('暂无可用的同步统计', expired['report']['coverage']['notice'])
        with patch('desktopcat.reports.render_pdf', return_value=b'%PDF-1.4') as render:
            async with self.session.get(self.url + '/api/portal/report.pdf?period=month&date=2026-08', ssl=self.tls,
                                        headers={'Authorization': 'Bearer ' + self.cohort_teacher}) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(await response.read(), b'%PDF-1.4')
            self.assertEqual(render.call_args.args[0].tables, ())
            self.assertNotIn('完成 0 次', render.call_args.args[0].subtitle)
        await self.request('/api/portal?group=' + unshared, role='cohort_teacher', status=400)
        await self.request('/api/portal/policy', role='cohort_teacher', body={}, status=401)
        await self.request('/api/device/sync', role='cohort_teacher', body={}, status=401)

        replacement = self.root / 'new-teacher.token'
        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            with self.assertRaises(ValueError):
                store.update_cohort(cohort_id, [right, right])
            store.update_cohort(cohort_id, [right])
            store.rotate_cohort(cohort_id, replacement)
        await self.request(role='cohort_teacher', status=401)
        self.cohort_teacher = replacement.read_text().strip()
        portal = await self.request(role='cohort_teacher')
        self.assertEqual(portal['report']['completed'], 3)
        self.assertEqual(portal['coverage'], {'devices': 1, 'synced': 1, 'online': 1})

    async def test_household_links_real_device_profiles_and_keeps_policies_scoped(self):
        second = self.root / 'other'
        other = json.loads((second / 'device.json').read_text())['device_id']
        other_guardian = (second / 'guardian.token').read_text().strip()
        account, outsider = self.root / 'household.token', self.root / 'outsider.token'
        with closing(RemoteStore(self.db, self.key).db) as db:
            self.assertTrue(db.execute('PRAGMA foreign_keys').fetchone()[0])
        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            identifier = store.issue_household(account, label='松鼠之家')
            store.issue_household(outsider, label='另一个家庭')
        self.family = account.read_text().strip()
        self.outsider = outsider.read_text().strip()

        async def action(verb, *, role='family', status=200, **fields):
            return await self.request('/api/portal/family', role=role, status=status,
                                      body={'action': verb, **fields})

        self.assertEqual((await self.request(role='family'))['devices'], [])
        await action('attach_device', key=self.teacher, status=400)
        await action('attach_device', key=self.guardian, role='teacher', status=401)
        await action('attach_device', key=self.guardian)
        await action('attach_device', key=self.guardian)
        await action('attach_device', key=other_guardian)
        await action('attach_device', key=self.guardian, role='outsider', status=409)
        await action('add_child', label='孩子 A')
        await action('add_child', label='孩子 B')
        await action('add_child', label='孩子 A')
        family = await self.request(role='family')
        self.assertEqual(len(family['devices']), 2)
        a, b = (row['id'] for row in family['children'])
        self.assertFalse(family['devices'][0]['synced'])
        await action('link_profile', child=a, device=self.device_id, profile='1' * 20, status=404)

        links = []
        for device, credential_path in [(self.device_id, self.credentials), (other, second)]:
            memory = LocalMemoryStore(self.root / f'{device}.db')
            self.addCleanup(memory.close)
            parent = ParentControls(memory, '012345')
            local = LearningAccounts(memory, parent)
            local.update_roster({'action': 'save_learner', 'name': '仅本机可见的昵称', 'age_group': '6-8'})
            roster = local.update_roster({'action': 'save_learner', 'name': '另一份本机档案', 'age_group': '6-8'})
            profiles = {row['name']: row for row in roster['profiles']}
            for profile in profiles.values():
                uid = profile['user_id']
                card = memory.education.start(uid, 'habits', None)
                memory.education.answer(uid, card['id'], card['revision'], '洗手')
                memory.complete_material(uid, 'book', 10)
            link = RemoteLink(memory, parent, {**self.settings, CREDENTIALS: str(credential_path / 'device.json')})
            await link.exchange(self.session)
            codes = link.roster_codes(roster['profiles'], roster['classes'])['learners']
            links.append((link, parent, codes[profiles['另一份本机档案']['user_id']]))
            await action('link_profile', child=a, device=device, profile=codes[profiles['仅本机可见的昵称']['user_id']])
        await action('link_profile', child=b, device=self.device_id, profile=links[0][2])
        await action('link_profile', child=a, device=self.device_id, profile=links[0][2], status=409)
        await action('rename_child', child=b, label='孩子 A', status=409)
        family = await self.request(role='family')
        self.assertNotIn('仅本机可见的昵称', str(family))
        self.assertNotIn(self.guardian, str(family))
        self.assertEqual([(row['label'], row['completed']) for row in family['report']['learners']],
                         [('孩子 A', 2), ('孩子 B', 1)])
        self.assertEqual(family['report']['participated'], 2)
        self.assertEqual(family['report']['materials']['learners'],
                         [dict(label='孩子 A', book=2, stroke=0), dict(label='孩子 B', book=1, stroke=0)])
        result = await self.request('/api/portal?child=' + a, role='family')
        self.assertEqual((result['report']['completed'], result['report']['participated']), (2, 1))
        self.assertEqual(result['report']['coverage']['complete'], 2)
        other_child = await self.request('/api/portal?child=' + b, role='family')
        self.assertEqual(other_child['report']['coverage']['devices'], 1)
        self.assertEqual(result['report']['materials']['learners'], [dict(label='孩子 A', book=2, stroke=0)])
        await self.request('/api/portal?child=' + a, role='outsider', status=404)
        await self.request('/api/portal?device=' + self.device_id, role='outsider', status=404)
        await action('unlink_profile', child=a, device=self.device_id, role='outsider', status=404)
        await self.request('/api/device/sync', role='family', body={}, status=401)
        policy = {'revision': 0, 'daily_minutes': 15, 'words': ['设置测试']}
        await self.request('/api/portal/policy', role='family', body=policy, status=400)
        await self.request('/api/portal/policy?device=' + other, role='outsider', body=policy, status=404)
        await self.request('/api/portal/policy?device=' + other, role='family', body=policy)
        for link, _, _ in links:
            await link.exchange(self.session)
        self.assertEqual([parent.status()['daily_minutes'] for _, parent, _ in links], [0, 15])

        await action('rename_child', child=b, label='新称呼')
        await action('detach_device', device=other)
        await self.request('/api/portal?device=' + other, role='family', status=404)
        await action('unlink_profile', child=b, device=self.device_id)
        result = await self.request(role='family')
        self.assertEqual(result['report']['completed'], 1)
        self.assertIn('新称呼', str(result['children']))
        await action('remove_child', child=a)
        replacement = self.root / 'replacement-household.token'
        store = RemoteStore(self.db, self.key)
        with closing(store.db):
            store.issue_household(replacement, identifier=identifier)
        await self.request(role='family', status=401)
        self.family = replacement.read_text().strip()
        result = await self.request(role='family')
        self.assertEqual(result['devices'][0]['links'], {})
        self.assertEqual(result['report']['completed'], 0)
        self.assertEqual((await self.request(role='guardian'))['report']['completed'], 2)
