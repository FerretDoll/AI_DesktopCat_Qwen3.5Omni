"""Household permissions and explicit links between anonymous device profiles."""

import json
import time
from datetime import date
from uuid import uuid4

from aiohttp import web

from .remote_protocol import ALIAS, ID, TOKEN, digest, report_coverage, summarize, summarize_materials


class Households:
    def __init__(self, db):
        self.db = db
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript('''
            CREATE TABLE IF NOT EXISTS remote_households (
                id TEXT PRIMARY KEY, label TEXT NOT NULL, guardian_hash TEXT NOT NULL UNIQUE);
            CREATE TABLE IF NOT EXISTS remote_household_devices (
                household_id TEXT REFERENCES remote_households(id) ON DELETE CASCADE,
                device_id TEXT NOT NULL UNIQUE REFERENCES remote_devices(id) ON DELETE CASCADE,
                PRIMARY KEY (household_id, device_id));
            CREATE TABLE IF NOT EXISTS remote_household_children (
                household_id TEXT REFERENCES remote_households(id) ON DELETE CASCADE,
                id TEXT NOT NULL, label TEXT NOT NULL, PRIMARY KEY (household_id, id), UNIQUE(household_id, label));
            CREATE TABLE IF NOT EXISTS remote_household_links (
                household_id TEXT NOT NULL, child_id TEXT NOT NULL, device_id TEXT NOT NULL, learner_code TEXT NOT NULL,
                PRIMARY KEY(household_id, child_id, device_id), UNIQUE(device_id, learner_code),
                FOREIGN KEY(household_id, child_id) REFERENCES remote_household_children(household_id, id) ON DELETE CASCADE,
                FOREIGN KEY(household_id, device_id) REFERENCES remote_household_devices(household_id, device_id) ON DELETE CASCADE);
        ''')

    def add_account(self, label, fingerprint):
        label = label.strip()
        if not 1 <= len(label) <= 48 or not label.isprintable():
            raise ValueError('家庭名称应为 1 至 48 个可显示字符')
        identifier = uuid4().hex
        self.db.execute('INSERT INTO remote_households VALUES(?,?,?)', (identifier, label, fingerprint))
        return identifier

    def rotate(self, identifier, fingerprint):
        if not self.db.execute('UPDATE remote_households SET guardian_hash=? WHERE id=?',
                               (fingerprint, identifier)).rowcount:
            raise ValueError('家庭账号不存在')

    def authenticate(self, fingerprint):
        return self.db.execute('SELECT id,label FROM remote_households WHERE guardian_hash=?', (fingerprint,)).fetchone()

    def device(self, household_id, device_id):
        row = self.db.execute('''SELECT d.* FROM remote_household_devices m JOIN remote_devices d ON d.id=m.device_id
            WHERE m.household_id=? AND d.id=? AND d.revoked_at IS NULL''', (household_id, device_id)).fetchone()
        if row is None:
            raise web.HTTPNotFound(text='家庭账号中没有这台设备')
        return row

    def children(self, household_id):
        return self.db.execute('SELECT id,label FROM remote_household_children WHERE household_id=? ORDER BY label,id',
                               (household_id,)).fetchall()

    def update(self, household_id, body):
        action = body.get('action')
        required = {
            'attach_device': {'key'}, 'detach_device': {'device'}, 'add_child': {'label'},
            'rename_child': {'child', 'label'}, 'remove_child': {'child'},
            'link_profile': {'child', 'device', 'profile'}, 'unlink_profile': {'child', 'device'},
        }
        if not isinstance(action, str) or action not in required or set(body) != required[action] | {'action'}:
            raise ValueError('家庭管理请求字段无效')
        if any(not isinstance(body[field], str) for field in required[action]):
            raise ValueError('家庭管理字段类型无效')
        child_id, device_id = body.get('child'), body.get('device')
        if (child_id is not None and not ID.fullmatch(child_id)
                or device_id is not None and not ID.fullmatch(device_id)):
            raise ValueError('设备或儿童档案编号无效')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if action == 'attach_device':
                self._attach(household_id, body['key'])
                return
            device = self.device(household_id, device_id) if device_id else None
            children = self.children(household_id)
            if child_id and child_id not in {item['id'] for item in children}:
                raise web.HTTPNotFound(text='家庭账号中没有这份档案')
            if action == 'detach_device':
                self.db.execute('DELETE FROM remote_household_devices WHERE household_id=? AND device_id=?',
                                (household_id, device_id))
            elif action in ('add_child', 'rename_child'):
                self._save_child(household_id, children, child_id, body['label'].strip())
            elif action == 'remove_child':
                self.db.execute('DELETE FROM remote_household_children WHERE household_id=? AND id=?',
                                (household_id, child_id))
            elif action == 'unlink_profile':
                self.db.execute('DELETE FROM remote_household_links WHERE household_id=? AND child_id=? AND device_id=?',
                                (household_id, child_id, device_id))
            else:
                self._link(household_id, child_id, device, body['profile'])

    def _attach(self, household_id, token):
        if not TOKEN.fullmatch(token) or (row := self.db.execute(
                'SELECT id FROM remote_devices WHERE guardian_hash=? AND revoked_at IS NULL',
                (digest(token),)).fetchone()) is None:
            raise web.HTTPBadRequest(text='请使用这台设备单独签发的家长连接密钥')
        device_id = row['id']
        current = self.db.execute('SELECT household_id FROM remote_household_devices WHERE device_id=?',
                                  (device_id,)).fetchone()
        if current is not None:
            if current['household_id'] != household_id:
                raise web.HTTPConflict(text='此设备已加入另一个家庭账号')
            return
        count = self.db.execute('SELECT COUNT(*) FROM remote_household_devices WHERE household_id=?',
                                (household_id,)).fetchone()[0]
        if count >= 12:
            raise web.HTTPConflict(text='家庭账号最多连接 12 台设备')
        self.db.execute('INSERT INTO remote_household_devices VALUES(?,?)', (household_id, device_id))

    def _save_child(self, household_id, children, child_id, label):
        if not 1 <= len(label) <= 24 or not label.isprintable():
            raise web.HTTPBadRequest(text='请输入 1 至 24 个可显示字符作为学习称呼')
        for child in children:
            if child['label'] == label:
                if child_id is None or child['id'] == child_id:
                    return
                raise web.HTTPConflict(text='请为每份档案使用不同的学习称呼')
        if child_id:
            self.db.execute('UPDATE remote_household_children SET label=? WHERE household_id=? AND id=?',
                            (label, household_id, child_id))
        elif len(children) < 24:
            self.db.execute('INSERT INTO remote_household_children VALUES(?,?,?)', (household_id, uuid4().hex, label))
        else:
            raise web.HTTPConflict(text='家庭账号最多创建 24 份学习档案')

    def _link(self, household_id, child_id, device, code):
        if not ALIAS.fullmatch(code) or not device['snapshot'] or code not in json.loads(device['snapshot'])['profiles']:
            raise web.HTTPNotFound(text='设备上没有可关联的档案，请先在设备端确认同步')
        other = self.db.execute('SELECT child_id FROM remote_household_links WHERE device_id=? AND learner_code=?',
                                (device['id'], code)).fetchone()
        if other is not None and other['child_id'] != child_id:
            raise web.HTTPConflict(text='此设备档案已关联另一位孩子，请先解除原关联')
        previous = self.db.execute('''SELECT learner_code FROM remote_household_links
            WHERE household_id=? AND child_id=? AND device_id=?''', (household_id, child_id, device['id'])).fetchone()
        if previous is not None:
            if previous['learner_code'] != code:
                raise web.HTTPConflict(text='此孩子在该设备上已有一份关联档案，请先解除原关联')
            return
        self.db.execute('INSERT INTO remote_household_links VALUES(?,?,?,?)', (household_id, child_id, device['id'], code))

    def report(self, account, period, selected, child_id):
        household_id = account['id']
        children = {row['id']: row['label'] for row in self.children(household_id)}
        if child_id and child_id not in children:
            raise web.HTTPNotFound(text='家庭账号中没有这份档案')
        devices = self.db.execute('''SELECT d.id,d.label,d.day,d.online,d.snapshot_id FROM remote_household_devices m
             JOIN remote_devices d ON d.id=m.device_id WHERE m.household_id=? AND d.revoked_at IS NULL ORDER BY d.label,d.id''',
                                  (household_id,)).fetchall()
        links = {}
        for row in self.db.execute('SELECT child_id,device_id,learner_code FROM remote_household_links WHERE household_id=?',
                                   (household_id,)):
            links.setdefault(row['device_id'], {})[row['learner_code']] = row['child_id']
        day = max((row['day'] for row in devices if row['day']), default=date.today().isoformat())
        selected = (selected or (day[:7] if period == 'month' else day))
        device_views = []
        report_sources = []
        material_profiles, material_rows, partial_materials = set(), [], False
        now = time.time()

        def activity():
            nonlocal partial_materials
            # Read one device snapshot at a time and only retain counters for linked children.
            for device in devices:
                identifier = device['id']
                snapshot = {'profiles': {}, 'daily': []}
                if device['snapshot_id']:
                    data = self.db.execute('SELECT snapshot FROM remote_devices WHERE id=?', (identifier,)).fetchone()
                    snapshot = json.loads(data['snapshot'])
                mapping = links.get(identifier, {})
                device_views.append({key: device[key] for key in ('id', 'label', 'day')} | {
                    'online': bool(device['online'] and now - device['online'] <= 60),
                    'profiles': sorted(snapshot['profiles']), 'links': mapping, 'synced': bool(device['snapshot_id']),
                })
                scoped = {code: mapped for code, mapped in mapping.items() if not child_id or mapped == child_id}
                eligible = {code: mapped for code, mapped in scoped.items() if code in snapshot['profiles']}
                if scoped:
                    report_sources.append((device['day'] if eligible else None, len(eligible) == len(scoped)))
                if eligible:
                    if 'materials' in snapshot:
                        material_profiles.update(eligible.values())
                        material_rows.extend([eligible[code], *stats] for code, *stats in snapshot['materials']
                                             if code in eligible)
                    else:
                        partial_materials = True
                for code, *stats in snapshot['daily']:
                    if code in eligible:
                        yield [eligible[code], *stats]

        report = summarize({'profiles': dict.fromkeys([child_id] if child_id else children, ''), 'daily': activity()},
                           period, selected)
        report['coverage'] = report_coverage(report, report_sources)
        groups = [report['learners']]
        if material_profiles:
            report['materials'] = summarize_materials(material_profiles, material_rows, report['start'], report['end'],
                                                      partial=partial_materials)
            groups.append(report['materials']['learners'])
        for group in groups:
            for row in group:
                row['label'] = children[row['label']]
            group.sort(key=lambda row: row['label'])
        return dict(role='household_guardian', label=account['label'], day=day, report=report,
                    children=[dict(id=key, label=label) for key, label in children.items()], devices=device_views)
