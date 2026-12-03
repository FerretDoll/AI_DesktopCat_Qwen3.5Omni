"""HTTPS relay for delegated family controls and anonymized learning summaries."""

import argparse
import json
import os
import secrets
import ssl
import time
from contextlib import closing, suppress
from datetime import date
from pathlib import Path
from uuid import uuid4

from aiohttp import web

from .database import connect, load_key
from .parent_controls import validated_policy
from .remote_household import Households
from .remote_protocol import (ALIAS, ALIAS_KEY_HEADER, HASH, ID, INCIDENT_CHECK_HEADER, RECOVERY_HEADER, TOKEN,
                              alias_key_proof, canonical, checked_incident, checked_snapshot, counter, digest, iso_day,
                              missing_open_incident, object_only, read_device_credentials, report_coverage, summarize,
                              summarize_materials)
from .reports import remote_report, report_attachment


WEB = Path(__file__).resolve().parents[1] / 'web'
EMPTY = {'profiles': {}, 'daily': []}
DEFAULT = {'daily_minutes': 0, 'words': []}


def _write_credential(path, payload):
    target = Path(path).expanduser()
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(payload + '\n')
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        with suppress(OSError):
            target.unlink()
        raise
    return target


class RemoteStore:
    def __init__(self, path, key):
        if key is None:
            raise ValueError('同步服务必须使用加密数据库')
        self.db = connect(path, key=key)
        self.db.execute('PRAGMA secure_delete=ON')
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS remote_devices (
                id TEXT PRIMARY KEY, label TEXT NOT NULL,
                device_hash TEXT NOT NULL UNIQUE, guardian_hash TEXT NOT NULL UNIQUE, teacher_hash TEXT NOT NULL UNIQUE,
                revision INTEGER NOT NULL DEFAULT 0, applied INTEGER NOT NULL DEFAULT 0, desired TEXT,
                actual TEXT, day TEXT, seconds INTEGER, locked INTEGER, online REAL,
                snapshot_id TEXT, snapshot TEXT, revoked_at INTEGER, alias_key TEXT);
            CREATE TABLE IF NOT EXISTS remote_takeover (
                device_id TEXT PRIMARY KEY REFERENCES remote_devices(id),
                id TEXT NOT NULL, opened INTEGER NOT NULL, closed INTEGER, seen INTEGER);
            CREATE TABLE IF NOT EXISTS remote_cohorts (
                id TEXT PRIMARY KEY, label TEXT NOT NULL, teacher_hash TEXT NOT NULL UNIQUE);
            CREATE TABLE IF NOT EXISTS remote_cohort_groups (
                cohort_id TEXT NOT NULL, device_id TEXT NOT NULL, group_code TEXT NOT NULL,
                PRIMARY KEY (cohort_id, device_id, group_code));
        """)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(remote_devices)')}
            if 'revoked_at' not in columns:
                self.db.execute('ALTER TABLE remote_devices ADD COLUMN revoked_at INTEGER')
            if 'alias_key' not in columns:
                self.db.execute('ALTER TABLE remote_devices ADD COLUMN alias_key TEXT')
        self.households = Households(self.db)

    def provision(self, label, directory):
        label = label.strip()
        if not 1 <= len(label) <= 48 or not label.isprintable():
            raise ValueError('设备名称应为 1 至 48 个可显示字符')
        identifier = uuid4().hex
        tokens = [secrets.token_urlsafe(32) for _ in range(3)]
        alias_key = secrets.token_urlsafe(32)
        root = Path(directory).expanduser()
        root.mkdir(mode=0o700, parents=True)
        with self.db:
            self.db.execute('INSERT INTO remote_devices(id,label,device_hash,guardian_hash,teacher_hash,alias_key) '
                            'VALUES(?,?,?,?,?,?)', (identifier, label, *(digest(token) for token in tokens), alias_key))
            for filename, payload in (
                ('device.json', canonical({'device_id': identifier, 'token': tokens[0], 'alias_key': alias_key})),
                ('guardian.token', tokens[1]), ('teacher.token', tokens[2]),
            ):
                _write_credential(root / filename, payload)
        return identifier

    def rotate(self, identifier, role, path, *, previous=None):
        if role not in ('guardian', 'teacher', 'device') or not ID.fullmatch(identifier):
            raise ValueError('请选择有效设备和凭据角色')
        if previous and role != 'device':
            raise ValueError('只有轮换设备凭据时才需要原设备凭据文件')
        token = secrets.token_urlsafe(32)
        target = None
        try:
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                row = self.row(identifier)
                if row is None:
                    raise ValueError('设备不存在或已撤销')
                payload = token
                if role == 'device':
                    alias_key = row['alias_key']
                    if alias_key is None:
                        if not previous:
                            raise ValueError('首次轮换旧设备凭据请用 --previous-device-credentials 指定原设备文件')
                        old_id, old_token, _ = read_device_credentials(previous)
                        if old_id != identifier or not secrets.compare_digest(digest(old_token), row['device_hash']):
                            raise ValueError('原设备凭据与中继的当前配对不匹配')
                        alias_key = old_token
                        self.db.execute('UPDATE remote_devices SET alias_key=? WHERE id=?', (alias_key, identifier))
                    payload = canonical({'device_id': identifier, 'token': token, 'alias_key': alias_key})
                self.db.execute(f'UPDATE remote_devices SET {role}_hash=? WHERE id=?', (digest(token), identifier))
                target = _write_credential(path, payload)
        except BaseException:
            if target is not None:
                with suppress(OSError):
                    target.unlink()
            raise

    def row(self, identifier):
        return self.db.execute('SELECT * FROM remote_devices WHERE id=? AND revoked_at IS NULL', (identifier,)).fetchone()

    def revoke_device(self, identifier):
        if not isinstance(identifier, str) or not ID.fullmatch(identifier):
            raise ValueError('请填写有效的设备编号')
        # Token digests are always hex. This value cannot authenticate, including while a relay is being upgraded.
        retired = f'revoked:{identifier}'
        with self.db:
            result = self.db.execute('UPDATE remote_devices SET revoked_at=?, revision=applied, desired=NULL, alias_key=NULL, '
                                     'device_hash=?, guardian_hash=?, teacher_hash=? WHERE id=? AND revoked_at IS NULL',
                                     (int(time.time()), retired, retired, retired, identifier))
            if not result.rowcount:
                if self.db.execute('SELECT 1 FROM remote_devices WHERE id=?', (identifier,)).fetchone():
                    return False
                raise ValueError('设备不存在')
            self.db.execute('DELETE FROM remote_household_devices WHERE device_id=?', (identifier,))
            self.db.execute('DELETE FROM remote_cohort_groups WHERE device_id=?', (identifier,))
        return True

    def provision_cohort(self, label, scopes, path):
        label = label.strip()
        if not 1 <= len(label) <= 48 or not label.isprintable():
            raise ValueError('联合班级名称应为 1 至 48 个可显示字符')
        identifier, token = uuid4().hex, secrets.token_urlsafe(32)
        with self.db:
            self.db.execute('INSERT INTO remote_cohorts VALUES(?,?,?)', (identifier, label, digest(token)))
            self._set_cohort_groups(identifier, scopes)
            _write_credential(path, token)
        return identifier

    def _set_cohort_groups(self, identifier, scopes):
        if not 1 <= len(scopes) <= 16 or len(set(scopes)) != len(scopes):
            raise ValueError('联合班级需要 1 至 16 个互不重复的设备班级')
        pairs = [scope.split(':', 1) for scope in scopes]
        if any(len(pair) != 2 or not ID.fullmatch(pair[0]) or not ALIAS.fullmatch(pair[1]) for pair in pairs):
            raise ValueError('请按 设备编号:班级代号 填写授权范围')
        if any(self.row(device) is None for device, _ in pairs):
            raise ValueError('有设备未在本站点配对或已撤销')
        self.db.execute('DELETE FROM remote_cohort_groups WHERE cohort_id=?', (identifier,))
        self.db.executemany('INSERT INTO remote_cohort_groups VALUES(?,?,?)',
                            [(identifier, device, group) for device, group in pairs])

    def update_cohort(self, identifier, scopes):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if self.db.execute('SELECT id FROM remote_cohorts WHERE id=?', (identifier,)).fetchone() is None:
                raise ValueError('联合班级不存在')
            self._set_cohort_groups(identifier, scopes)

    def rotate_cohort(self, identifier, path):
        token = secrets.token_urlsafe(32)
        with self.db:
            result = self.db.execute('UPDATE remote_cohorts SET teacher_hash=? WHERE id=?', (digest(token), identifier))
            if not result.rowcount:
                raise ValueError('联合班级不存在')
            _write_credential(path, token)

    def issue_household(self, path, *, label=None, identifier=None):
        token = secrets.token_urlsafe(32)
        with self.db:
            if identifier is None:
                identifier = self.households.add_account(label, digest(token))
            else:
                self.households.rotate(identifier, digest(token))
            _write_credential(path, token)
        return identifier

    def cohort_portal(self, cohort, period, selected):
        devices = self.db.execute('''SELECT d.id, d.day, d.online, d.snapshot, GROUP_CONCAT(g.group_code) AS groups
            FROM remote_cohort_groups g JOIN remote_devices d ON d.id=g.device_id
            WHERE g.cohort_id=? AND d.revoked_at IS NULL GROUP BY d.id''', (cohort['id'],)).fetchall()
        profiles, daily = {}, []
        material_profiles, material_rows, material_devices = set(), [], 0
        now = time.time()
        coverage = dict(devices=len(devices), synced=0, online=0)
        day = max((row['day'] for row in devices if row['day']), default=date.today().isoformat())
        selected = selected or (day[:7] if period == 'month' else day)
        for device in devices:
            if device['online'] and now - device['online'] <= 60:
                coverage['online'] += 1
            if not device['snapshot']:
                continue
            coverage['synced'] += 1
            allowed = set(device['groups'].split(','))
            snapshot = json.loads(device['snapshot'])
            aliases = {alias: digest(f"{cohort['id']}:{device['id']}:{alias}")[:20]
                       for alias, group in snapshot['profiles'].items() if group in allowed}
            profiles.update(dict.fromkeys(aliases.values(), ''))
            daily.extend([aliases[alias], *stats] for alias, *stats in snapshot['daily'] if alias in aliases)
            if 'materials' in snapshot:
                material_devices += 1
                material_profiles.update(aliases.values())
                material_rows.extend([aliases[alias], *stats] for alias, *stats in snapshot['materials'] if alias in aliases)
        report = summarize({'profiles': profiles, 'daily': daily}, period, selected)
        report['coverage'] = report_coverage(report, ((device['day'] if device['snapshot'] else None, True)
                                                      for device in devices))
        if material_devices:
            report['materials'] = summarize_materials(material_profiles, material_rows, report['start'], report['end'],
                                                      partial=material_devices < len(devices))
        return dict(role='cohort_teacher', label=cohort['label'], day=day, coverage=coverage, report=report)

    def authenticate(self, request, roles, *, cohort=False, household=False):
        header = request.headers.get('Authorization', '')
        if not header.startswith('Bearer ') or not TOKEN.fullmatch(token := header[7:]):
            raise web.HTTPUnauthorized(text='请提供有效的连接密钥')
        fingerprint = digest(token)
        for role in roles:
            # Column comes exclusively from the route's fixed role tuple.
            row = self.db.execute(f'SELECT * FROM remote_devices WHERE {role}_hash=? AND revoked_at IS NULL',
                                  (fingerprint,)).fetchone()
            if row is not None:
                return row, role
        if cohort:
            row = self.db.execute('SELECT id,label FROM remote_cohorts WHERE teacher_hash=?', (fingerprint,)).fetchone()
            if row is not None:
                return row, 'cohort_teacher'
        if household and (row := self.households.authenticate(fingerprint)) is not None:
            return row, 'household_guardian'
        raise web.HTTPUnauthorized(text='此连接密钥无权使用该接口')

    def update_policy(self, identifier, body):
        if set(body) != {'revision', 'daily_minutes', 'words'}:
            raise ValueError('请提交版本、每日限额和封禁词')
        base = counter(body['revision'])
        policy = validated_policy(body)
        with self.db:
            result = self.db.execute('UPDATE remote_devices SET revision=revision+1, desired=? '
                                     'WHERE id=? AND revision=? AND revoked_at IS NULL', (canonical(policy), identifier, base))
            if not result.rowcount:
                raise web.HTTPConflict(text='设置已有更新，请核对后再保存。')
            return self.row(identifier)

    def exchange(self, row, body, *, can_recover=False, can_check_incident=False):
        required = {'applied', 'policy', 'day', 'seconds', 'locked', 'snapshot_id'}
        if not required <= body.keys() or body.keys() - required - {'snapshot', 'incident'}:
            raise ValueError('同步字段不匹配')
        revision = counter(body['applied'])
        policy = object_only(body['policy'])
        if set(policy) != {'daily_minutes', 'words'} or type(body['locked']) is not bool:
            raise ValueError('设备策略或状态无效')
        incident = checked_incident(body['incident'], body['locked']) if 'incident' in body else None
        policy = validated_policy(policy)
        day = iso_day(body['day'])
        seconds = counter(body['seconds'], maximum=90_000)
        snapshot_id = body['snapshot_id']
        if not isinstance(snapshot_id, str) or not HASH.fullmatch(snapshot_id):
            raise ValueError('快照标识无效')
        snapshot = None
        if 'snapshot' in body:
            snapshot = canonical(checked_snapshot(body['snapshot'], day))
            if digest(snapshot) != snapshot_id:
                raise ValueError('同步快照校验失败')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            current = self.row(row['id'])
            if current is None or current['device_hash'] != row['device_hash']:
                raise web.HTTPUnauthorized(text='设备凭据已失效，请重新配对')
            behind = revision < current['applied']
            if revision > current['revision'] or (behind and not can_recover):
                raise web.HTTPConflict(text='设备策略版本不同步，请核对同步库与配对配置')
            locked = bool(current['locked'])
            event = None
            if can_check_incident or (behind and locked):
                event = self.db.execute('SELECT id,opened,closed FROM remote_takeover '
                                        'WHERE device_id=? AND closed IS NULL', (row['id'],)).fetchone()
            if behind or (event and can_check_incident and missing_open_incident(incident, event)):
                # Keep the last confirmed upload until the device acknowledges the recovered state.
                return current, dict(locked=locked or bool(event), incident=dict(event) if event else None)
            if snapshot is None and snapshot_id != current['snapshot_id']:
                # The client retries with the snapshot when the relay acknowledges a different ID.
                return current, None
            self.db.execute('UPDATE remote_devices SET applied=?,actual=?,day=?,seconds=?,locked=?,online=?,'
                            'snapshot_id=COALESCE(?,snapshot_id),snapshot=COALESCE(?,snapshot) WHERE id=?',
                            (revision, canonical(policy), day.isoformat(), seconds, int(body['locked']), time.time(),
                             snapshot_id if snapshot is not None else None, snapshot, row['id']))
            if incident:
                self.db.execute('''INSERT INTO remote_takeover(device_id,id,opened,closed) VALUES(?,?,?,?)
                    ON CONFLICT(device_id) DO UPDATE SET
                    seen=CASE WHEN remote_takeover.id=excluded.id THEN remote_takeover.seen END,
                    id=excluded.id, opened=excluded.opened, closed=excluded.closed''',
                                (row['id'], incident['id'], incident['opened'], incident['closed']))
            return self.row(row['id']), None

    def takeover_view(self, device, role):
        result = dict(id=device['id'], label=device['label'], locked=bool(device['locked']),
                      last_seen=device['online'], online=_online(device))
        if role != 'teacher':
            event = self.db.execute('SELECT id,opened,closed,seen FROM remote_takeover WHERE device_id=?',
                                    (device['id'],)).fetchone()
            result['incident'] = dict(event) if event else None
        return result

    def takeover_devices(self, row, role):
        devices = (self.db.execute('''SELECT d.id,d.label,d.locked,d.online FROM remote_household_devices m
                JOIN remote_devices d ON d.id=m.device_id WHERE m.household_id=? AND d.revoked_at IS NULL
                ORDER BY d.label,d.id''', (row['id'],))
                   if role == 'household_guardian' else (row,))
        return [self.takeover_view(device, role) for device in devices]

    def takeover_seen(self, device_id, event_id):
        with self.db:
            updated = self.db.execute('''UPDATE remote_takeover SET seen=COALESCE(seen,?) WHERE device_id=? AND id=?
                AND EXISTS (SELECT 1 FROM remote_devices WHERE id=remote_takeover.device_id AND revoked_at IS NULL)''',
                                      (int(time.time()), device_id, event_id))
            if not updated.rowcount:
                raise web.HTTPConflict(text='接管状态已更新，请查看最新提醒')


def _online(row):
    return bool(row['online'] and time.time() - row['online'] <= 60)


def _status(row, role):
    state = dict(label=row['label'], role=role, online=_online(row),
                 last_seen=row['online'], day=row['day'], seconds=row['seconds'], locked=bool(row['locked']))
    if role == 'guardian':
        pending = row['revision'] > row['applied']
        state.update(revision=row['revision'], pending=pending,
                     policy=json.loads(row['desired' if pending else 'actual'] or canonical(DEFAULT)))
    return state


@web.middleware
async def secure_api(request, handler):
    try:
        if not request.secure:
            raise web.HTTPForbidden(text='同步服务只接受 HTTPS 请求')
        response = await handler(request)
    except web.HTTPException as exc:
        response = web.json_response({'error': exc.text or exc.reason}, status=exc.status)
    except (ValueError, OverflowError):
        # Surface protocol validation without echoing request content or secrets.
        response = web.json_response({'error': '请求数据无效，请检查输入'}, status=400)
    response.headers.update({
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
        'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                   "base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
    })
    return response


def create_app(path, key):
    store = RemoteStore(path, key)
    app = web.Application(middlewares=[secure_api], client_max_size=4_000_000)

    async def serve_page(_request):
        return web.FileResponse(WEB / 'remote.html')

    async def serve_asset(request):
        return web.FileResponse(WEB / request.match_info['asset'])

    def paired_device(request):
        row, _ = store.authenticate(request, ('device',))
        if row['alias_key'] is not None:
            proof = request.headers.get(ALIAS_KEY_HEADER, '')
            if not HASH.fullmatch(proof) or not secrets.compare_digest(proof, alias_key_proof(row['alias_key'])):
                raise web.HTTPPreconditionFailed(text='请更新设备服务并载入最新签发的完整设备凭据')
        return row

    async def device_capabilities(request):
        paired_device(request)
        return web.json_response({'materials_v1': True})

    async def device_sync(request):
        row = paired_device(request)
        body = object_only(await request.json())
        row, recovery = store.exchange(row, body, can_recover=request.headers.get(RECOVERY_HEADER) == '1',
                                       can_check_incident=request.headers.get(INCIDENT_CHECK_HEADER) == '1')
        pending = row['revision'] > row['applied']
        result = dict(device_id=row['id'], changes=None, snapshot_id=row['snapshot_id'], takeover_v1=True, materials_v1=True)
        if pending or body['applied'] < row['applied']:
            result['changes'] = dict(revision=row['revision'], policy=json.loads(row['desired'] if pending else row['actual']))
        if recovery is not None:
            result.update(recovery=recovery, snapshot_id=None)
        return web.json_response(result)

    def portal_data(request, *, include_safety):
        row, role = store.authenticate(request, ('guardian', 'teacher'), cohort=True, household=True)
        period = request.query.get('period', 'week')
        selected = request.query.get('date')
        group = request.query.get('group')
        device_id, child_id = request.query.get('device'), request.query.get('child')
        if role == 'household_guardian':
            if group is not None or any(not ID.fullmatch(identifier) for identifier in (device_id, child_id)
                                        if identifier is not None):
                raise ValueError('家庭报告筛选条件无效')
            device = _status(store.households.device(row['id'], device_id), 'guardian') if device_id else None
            state = store.households.report(row, period, selected, child_id)
            if include_safety:
                state.update(device=device, safety=store.takeover_devices(row, role))
            return state
        if role == 'cohort_teacher':
            if group is not None:
                raise ValueError('联合班级已限定授权范围')
            return store.cohort_portal(row, period, selected)
        state = _status(row, role)
        if include_safety:
            state['safety'] = store.takeover_devices(row, role)
        day = row['day']
        if day or selected:
            selected = selected or (day[:7] if period == 'month' else day)
            if group is not None and not ALIAS.fullmatch(group):
                raise ValueError('班级代号无效')
            state['report'] = summarize(json.loads(row['snapshot']) if row['snapshot'] else EMPTY,
                                        period, selected, group=group)
            state['report']['coverage'] = report_coverage(state['report'], [(day if row['snapshot'] else None, True)])
        else:
            state['report'] = None
        return state

    async def guardian_portal(request):
        return web.json_response(portal_data(request, include_safety=True))

    async def growth_pdf(request):
        state = portal_data(request, include_safety=False)
        if not state['report']:
            raise web.HTTPNotFound(text='尚未收到设备学习数据')
        period = request.query.get('period', 'week')
        report = remote_report(state, period)
        return await report_attachment(report, f"learning-{period}-{state['report']['start']}", 'pdf')

    async def portal_write(request, roles):
        store.authenticate(request, roles, household=True)
        body = object_only(await request.json())
        row, role = store.authenticate(request, roles, household=True)
        return row, role, body

    async def guardian_policy(request):
        row, role, body = await portal_write(request, ('guardian',))
        if role == 'household_guardian':
            device_id = request.query.get('device', '')
            if not ID.fullmatch(device_id):
                raise web.HTTPBadRequest(text='请先选择要管理的家庭设备')
            row = store.households.device(row['id'], device_id)
        try:
            updated = store.update_policy(row['id'], body)
        except web.HTTPConflict as exc:
            current = store.row(row['id'])
            if current is None:
                raise web.HTTPNotFound(text='设备远程授权已失效') from exc
            return web.json_response({'error': exc.text, 'current': _status(current, 'guardian')}, status=409)
        return web.json_response(_status(updated, 'guardian'))

    async def safety_portal(request):
        if request.method == 'GET':
            row, role = store.authenticate(request, ('guardian', 'teacher'), household=True)
            devices = store.takeover_devices(row, role)
            if role == 'household_guardian':
                device_id = request.query.get('device', '')
                if device_id and not ID.fullmatch(device_id):
                    raise ValueError('家庭设备代号无效')
                device = (_status(store.households.device(row['id'], device_id), 'guardian')
                          if any(item['id'] == device_id for item in devices) else None)
            else:
                device = _status(row, role)
            return web.json_response({'devices': devices, 'device': device})
        row, role, body = await portal_write(request, ('guardian',))
        if set(body) != {'device', 'incident'} or any(not isinstance(body[key], str) or not ID.fullmatch(body[key])
                                                     for key in body):
            raise ValueError('请选择当前接管提醒')
        if role == 'household_guardian':
            row = store.households.device(row['id'], body['device'])
        elif body['device'] != row['id']:
            raise web.HTTPNotFound(text='没有权限查看这台设备')
        store.takeover_seen(row['id'], body['incident'])
        return web.json_response(store.takeover_view(row, role))

    async def family_update(request):
        row, _, body = await portal_write(request, ())
        store.households.update(row['id'], body)
        return web.json_response({'ok': True})

    async def shutdown(_app):
        store.db.close()

    app.router.add_get('/', serve_page)
    app.router.add_get(r'/{asset:remote\.(js|css)|report-download\.js}', serve_asset)
    app.router.add_get('/api/device/capabilities', device_capabilities)
    app.router.add_post('/api/device/sync', device_sync)
    app.router.add_get('/api/portal', guardian_portal)
    app.router.add_get('/api/portal/report.pdf', growth_pdf)
    app.router.add_post('/api/portal/policy', guardian_policy)
    app.router.add_get('/api/portal/safety', safety_portal)
    app.router.add_post('/api/portal/safety', safety_portal)
    app.router.add_post('/api/portal/family', family_update)
    app.on_cleanup.append(shutdown)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True)
    parser.add_argument('--key-file', required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    provision = commands.add_parser('provision')
    provision.add_argument('--label', required=True)
    provision.add_argument('--credentials', required=True)
    rotate = commands.add_parser('rotate')
    rotate.add_argument('--device-id', required=True)
    rotate.add_argument('--role', choices=('device', 'guardian', 'teacher'), required=True)
    rotate.add_argument('--out', required=True)
    rotate.add_argument('--previous-device-credentials', help='保留旧设备档案代号时使用的原设备凭据文件')
    revoke = commands.add_parser('revoke-device', help='撤销设备的三种凭据及关联授权')
    revoke.add_argument('--device-id', required=True)
    new_cohort = commands.add_parser('provision-cohort')
    new_cohort.add_argument('--label', required=True)
    new_cohort.add_argument('--scope', action='append', required=True, metavar='DEVICE_ID:GROUP_CODE')
    new_cohort.add_argument('--out', required=True)
    cohort_groups = commands.add_parser('update-cohort')
    cohort_groups.add_argument('--cohort-id', required=True)
    cohort_groups.add_argument('--scope', action='append', required=True, metavar='DEVICE_ID:GROUP_CODE')
    cohort_key = commands.add_parser('rotate-cohort')
    cohort_key.add_argument('--cohort-id', required=True)
    cohort_key.add_argument('--out', required=True)
    new_family = commands.add_parser('provision-household')
    new_family.add_argument('--label', required=True)
    new_family.add_argument('--out', required=True)
    family_key = commands.add_parser('rotate-household')
    family_key.add_argument('--household-id', required=True)
    family_key.add_argument('--out', required=True)
    serve = commands.add_parser('serve')
    serve.add_argument('--cert', required=True)
    serve.add_argument('--cert-key', required=True)
    serve.add_argument('--listen', default='127.0.0.1')
    serve.add_argument('--port', type=int, default=8443)
    args = parser.parse_args()
    try:
        key = load_key(args.key_file)
        if args.command == 'serve':
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(args.cert, args.cert_key)
            web.run_app(create_app(args.db, key), host=args.listen, port=args.port, ssl_context=context)
            return
        store = RemoteStore(args.db, key)
        with closing(store.db):
            if args.command == 'provision':
                identifier = store.provision(args.label, args.credentials)
                print(f'已签发设备与管理连接凭据 · {identifier}')
            elif args.command == 'provision-cohort':
                identifier = store.provision_cohort(args.label, args.scope, args.out)
                print(f'已签发联合班级只读凭据 · {identifier}')
            elif args.command == 'update-cohort':
                store.update_cohort(args.cohort_id, args.scope)
                print('联合班级授权范围已更新')
            elif args.command == 'rotate-cohort':
                store.rotate_cohort(args.cohort_id, args.out)
                print('新凭据已保存，原凭据已撤销')
            elif args.command == 'provision-household':
                identifier = store.issue_household(args.out, label=args.label)
                print(f'已签发家庭账号凭据 · {identifier}')
            elif args.command == 'rotate-household':
                store.issue_household(args.out, identifier=args.household_id)
                print('新凭据已保存，原凭据已撤销')
            elif args.command == 'revoke-device':
                revoked = store.revoke_device(args.device_id)
                print('设备远程授权已撤销' if revoked else '此设备的远程授权此前已撤销')
            elif args.command == 'rotate':
                store.rotate(args.device_id, args.role, args.out, previous=args.previous_device_credentials)
                print('新凭据已保存，原凭据已撤销')
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
