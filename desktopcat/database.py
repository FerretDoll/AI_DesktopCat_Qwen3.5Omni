"""SQLite connections and offline SQLCipher copies for companion data."""

import argparse
import os
import re
import secrets
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


SQLITE_HEADER = b'SQLite format 3\0'
KEY_FILE_SETTING = 'DESKTOPCAT_DATABASE_KEY_FILE'
DATABASE_PATH_SETTING = 'DESKTOPCAT_DATABASE_PATH'
DEFAULT_DATABASE = Path(__file__).resolve().parents[1] / 'output' / 'embodied_memory.db'


def default_key_path():
    if os.name == 'nt':
        configured = os.environ.get('LOCALAPPDATA')
        fallback = Path.home() / 'AppData' / 'Local'
    else:
        configured = os.environ.get('XDG_CONFIG_HOME')
        fallback = Path.home() / '.config'
    root = Path(configured) if configured and Path(configured).is_absolute() else fallback
    return root / 'desktopcat' / 'default-database.key'


def database_header(path):
    try:
        with open(path, 'rb') as stream:
            return stream.read(len(SQLITE_HEADER))
    except FileNotFoundError:
        return b''


def load_key(path):
    with Path(path).expanduser().open('rb') as key_file:
        info = os.fstat(key_file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('数据库密钥必须存放在普通文件中')
        if os.name == 'posix' and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError('数据库密钥文件必须由当前用户持有，且只允许文件所有者访问')
        key = key_file.read(128).strip()
    if not re.fullmatch(rb'[0-9a-fA-F]{64}', key):
        raise ValueError('数据库密钥文件必须包含 64 位十六进制字符')
    return key.decode('ascii')


def resolve_local_database(settings, memory_db=None):
    configured_path = settings[DATABASE_PATH_SETTING]
    key_path = settings[KEY_FILE_SETTING]
    if memory_db is None:
        if configured_path and not key_path:
            raise RuntimeError(f'使用 {DATABASE_PATH_SETTING} 时请配置 {KEY_FILE_SETTING}')
        memory_db = Path(configured_path).expanduser() if configured_path else DEFAULT_DATABASE
        if not memory_db.is_absolute():
            raise ValueError(f'{DATABASE_PATH_SETTING} 必须使用绝对路径')
        memory_db.parent.mkdir(parents=True, exist_ok=True)
        if not key_path:
            header = database_header(memory_db)
            if header == SQLITE_HEADER:
                return memory_db, None
            key_path = default_key_path()
            if not header and not key_path.exists():
                try:
                    create_key(key_path)
                except FileExistsError:
                    pass  # A simultaneous first launch published the key.
            if not key_path.exists():
                raise RuntimeError(f'找不到本机数据库密钥 {key_path}。请恢复对应密钥，或设置 {KEY_FILE_SETTING}')
    elif configured_path and Path(memory_db).resolve() != Path(configured_path).expanduser().resolve():
        key_path = ''
    return memory_db, load_key(key_path) if key_path else None


def create_key(path):
    path = Path(path).expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.desktopcat-key-', dir=path.parent) as tmp:
        staged = Path(tmp) / 'database.key'
        fd = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            stream.write(secrets.token_hex(32) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        publish_new_file(staged, path)


def publish_new_file(staged, destination):
    os.link(staged, destination)
    if hasattr(os, 'O_DIRECTORY'):
        parent = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)


def database_api(key):
    if key is None:
        return sqlite3
    if not re.fullmatch(r'[0-9a-fA-F]{64}', key):
        raise ValueError('数据库密钥格式无效')
    try:
        from sqlcipher3 import dbapi2
    except ImportError as exc:
        raise RuntimeError('请安装 requirements-storage.txt 中的 SQLCipher 驱动') from exc
    return dbapi2


def _raw_key(key):
    return f"x'{key}'"


def _encrypted_connection(api, path, key, *, timeout=5):
    connection = api.connect(path, timeout=timeout, uri=True, check_same_thread=False)
    try:
        connection.execute(f'PRAGMA key = "{_raw_key(key)}"')
        connection.execute('PRAGMA temp_store=MEMORY')
        if not connection.execute('PRAGMA cipher_version').fetchone():
            raise RuntimeError('当前 SQLite 驱动未启用 SQLCipher')
        if not connection.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0]:
            raise RuntimeError('SQLCipher 驱动必须支持 FTS5，以读取学习伙伴的记忆索引')
        connection.execute('SELECT count(*) FROM sqlite_schema').fetchone()
    except api.DatabaseError as exc:
        connection.close()
        raise RuntimeError('无法读取加密数据库，请核对密钥文件和数据库是否匹配') from exc
    except Exception:
        connection.close()
        raise
    return connection


def connect(path, *, key=None, timeout=5):
    api = database_api(key)
    path = os.fspath(path)
    if path == ':memory:':
        if key is None:
            connection = api.connect(path, timeout=timeout, check_same_thread=False)
        else:
            connection = _encrypted_connection(api, path, key, timeout=timeout)
    else:
        path = Path(path).absolute()
        header = database_header(path)
        if key is None:
            if header and header != SQLITE_HEADER:
                raise RuntimeError(f'数据库需要匹配的密钥文件，请核对 {KEY_FILE_SETTING} 设置')
            connection = api.connect(path, timeout=timeout, check_same_thread=False)
        else:
            if header == SQLITE_HEADER:
                raise RuntimeError('已找到明文数据库。请先生成加密副本，再切换数据库路径')
            if not header:
                try:
                    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                except FileExistsError:
                    pass
            connection = _encrypted_connection(api, path, key, timeout=timeout)
    connection.row_factory = api.Row
    return connection


def encrypted_copy(source, destination, key, *, source_key=None):
    """Publish an integrity-checked encrypted snapshot without modifying either input file."""
    if key is None:
        raise ValueError('加密副本需要数据库密钥')
    api = database_api(key)
    if source_key is not None:
        database_api(source_key)
    source = Path(source).expanduser().resolve(strict=True)
    destination = Path(destination).expanduser().absolute()
    if not source.is_file() or source.stat().st_size == 0:
        raise ValueError('源数据库必须是非空文件')
    if destination.exists() or destination.is_symlink():
        raise FileExistsError('目标文件已存在，请使用新路径')
    with TemporaryDirectory(prefix='.desktopcat-export-', dir=destination.parent) as tmp:
        staged = Path(tmp) / 'snapshot.db'
        os.close(os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        try:
            with closing(_encrypted_connection(api, staged, key)) as db:
                db.execute('ATTACH DATABASE ? AS original KEY ?',
                           (source.as_uri() + '?mode=ro', _raw_key(source_key) if source_key else ''))
                with db:
                    db.execute('BEGIN')
                    user_version = db.execute('PRAGMA original.user_version').fetchone()[0]
                    application_id = db.execute('PRAGMA original.application_id').fetchone()[0]
                    auto_vacuum = db.execute('PRAGMA original.auto_vacuum').fetchone()[0]
                    db.execute(f'PRAGMA main.auto_vacuum={auto_vacuum}')
                    db.execute("SELECT sqlcipher_export('main', 'original')").fetchone()
                    db.execute(f'PRAGMA main.user_version={user_version}')
                    db.execute(f'PRAGMA main.application_id={application_id}')
                db.execute('DETACH DATABASE original')
            with closing(_encrypted_connection(api, staged, key)) as db:
                if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or db.execute(
                        'PRAGMA cipher_integrity_check').fetchone():
                    raise RuntimeError('加密副本未通过完整性检查')
        except api.DatabaseError as exc:
            raise RuntimeError('无法导出数据库，请核对源文件、源密钥与权限') from exc
        with staged.open('rb') as stream:
            os.fsync(stream.fileno())
        publish_new_file(staged, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    new_key = commands.add_parser('new-key', help='生成仅当前用户可读的 256 位数据库密钥')
    new_key.add_argument('path')
    copy = commands.add_parser('copy', help='从明文或加密数据库生成经过校验的加密副本')
    copy.add_argument('source')
    copy.add_argument('destination')
    copy.add_argument('--key-file', required=True)
    copy.add_argument('--source-key-file')
    args = parser.parse_args()
    try:
        if args.command == 'new-key':
            create_key(args.path)
            print('已保存数据库密钥文件')
        else:
            source_key = load_key(args.source_key_file) if args.source_key_file else None
            encrypted_copy(args.source, args.destination, load_key(args.key_file), source_key=source_key)
            print('已生成通过完整性检查的加密副本')
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
