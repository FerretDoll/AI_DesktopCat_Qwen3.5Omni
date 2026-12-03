"""Outbound-only device synchronization with a separately hosted HTTPS relay."""

import asyncio
import hmac
import ssl
import time
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path

import aiohttp

from .education_cards import curriculum_reference
from .parent_controls import validated_policy
from .remote_protocol import (ALIAS_KEY_HEADER, HASH, HISTORY_DAYS, INCIDENT_CHECK_HEADER, MAX_MATERIAL_ROWS,
                              MAX_ROWS, RECOVERY_HEADER,
                              alias_key_proof, canonical, checked_incident, checked_snapshot, counter, digest, https_origin,
                              missing_open_incident, object_only, read_device_credentials)


URL = 'DESKTOPCAT_REMOTE_URL'
CREDENTIALS = 'DESKTOPCAT_REMOTE_CREDENTIALS'
CA_FILE = 'DESKTOPCAT_REMOTE_CA_FILE'
SETTINGS = (URL, CREDENTIALS, CA_FILE)


class RemoteLink:
    def __init__(self, memory, parent, settings):
        self.db, self.lock = memory._db, memory._lock
        self.parent = parent
        self.url = None
        self.device_id = None
        self.last_sync = None
        self.message = '未启用远程同步'
        self.sent_snapshot = None
        self.supports_incident = False
        self.supports_materials = None
        if not any(settings.get(name) for name in SETTINGS):
            return
        try:
            if not settings.get(URL) or not settings.get(CREDENTIALS):
                raise ValueError('远程同步需要站点地址和设备凭据文件')
            url = https_origin(settings[URL])
            identifier, token, alias_key = read_device_credentials(settings[CREDENTIALS])
            ca = settings.get(CA_FILE)
            self.tls = ssl.create_default_context(cafile=str(Path(ca).expanduser()) if ca else None)
            self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        except (OSError, ValueError):
            self.message = '远程配置无效，请核对 HTTPS 地址、证书和设备凭据'
            return
        self.url, self.device_id, self.token = url, identifier, token
        self.alias_key = alias_key
        self.message = '等待首次同步'
        with self.lock:
            self.db.execute('CREATE TABLE IF NOT EXISTS remote_applied (device_id TEXT PRIMARY KEY, revision INTEGER NOT NULL)')

    def _alias(self, kind, value):
        return hmac.digest((self.alias_key or self.token).encode(), f'{kind}:{value}'.encode(), 'sha256').hex()[:20]

    def status(self):
        return dict(configured=bool(self.url), message=self.message, last_sync=self.last_sync)

    def roster_codes(self, profiles, classes):
        if not self.url:
            return {}
        return dict(learners={row['user_id']: self._alias('learner', row['user_id']) for row in profiles},
                    groups={row['id']: self._alias('class', row['id']) for row in classes})

    def _snapshot(self, today):
        first = datetime.combine(today - timedelta(days=HISTORY_DAYS - 1), datetime.min.time()).timestamp()
        until = datetime.combine(today + timedelta(days=1), datetime.min.time()).timestamp()
        material_rows = None
        with self.lock:
            profiles = {row[0]: row[1] for row in self.db.execute(
                'SELECT user_id,class_id FROM learning_profiles WHERE archived=0 ORDER BY user_id')}
            stats = self.db.execute("""
                SELECT e.user_id, date(e.stamp,'unixepoch','localtime') AS day, e.skill,
                       COUNT(*), SUM(e.first_correct), SUM(e.hints), SUM(e.unclear)
                FROM education_events e JOIN learning_profiles p ON p.user_id=e.user_id
                WHERE p.archived=0 AND e.stamp>=? AND e.stamp<?
                GROUP BY e.user_id, day, e.skill ORDER BY e.user_id, day, e.skill LIMIT ?
            """, (first, until, MAX_ROWS + 1)).fetchall()
            if self.supports_materials:
                material_rows = self.db.execute("""
                    SELECT m.user_id, date(m.completed_at,'unixepoch','localtime') AS day,
                           SUM(m.kind='book'), SUM(m.kind='stroke')
                    FROM material_progress m JOIN learning_profiles p ON p.user_id=m.user_id
                    WHERE p.archived=0 AND m.completed_at>=? AND m.completed_at<?
                      AND m.kind IN ('book','stroke')
                    GROUP BY m.user_id, day ORDER BY m.user_id, day LIMIT ?
                """, (first, until, MAX_MATERIAL_ROWS + 1)).fetchall()
        codes = {uid: self._alias('learner', uid) for uid in profiles}
        snapshot = dict(profiles={codes[uid]: self._alias('class', group) if group else '' for uid, group in profiles.items()},
                        daily=[[codes[row[0]], *row[1:]] for row in stats if curriculum_reference(row[2]) is not None])
        if material_rows is not None:
            snapshot['materials'] = [[codes[row[0]], *row[1:]] for row in material_rows]
        return snapshot

    def _revision(self):
        row = self.db.execute('SELECT revision FROM remote_applied WHERE device_id=?', (self.device_id,)).fetchone()
        return row[0] if row else 0

    def _apply(self, changes, recovery=None):
        revision = policy = None
        if changes is not None:
            data = object_only(changes)
            revision = counter(data.get('revision'))
            policy = validated_policy(object_only(data.get('policy')))
        incident = None
        if recovery is not None:
            if set(recovery) != {'locked', 'incident'} or type(recovery['locked']) is not bool:
                raise ValueError('同步恢复状态无效')
            if recovery['incident'] is not None:
                if not recovery['locked']:
                    raise ValueError('同步恢复状态与接管记录不一致')
                incident = checked_incident(recovery['incident'], locked=True)
        if changes is None and incident is None:
            raise ValueError('缺少待恢复的家长策略或接管事件')
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            current = self._revision()
            if revision is not None and current > revision:
                return
            if revision is not None and current < revision:
                self.parent._save_policy(policy)
                self.db.execute('INSERT INTO remote_applied VALUES(?,?) ON CONFLICT(device_id) '
                                'DO UPDATE SET revision=excluded.revision', (self.device_id, revision))
            if recovery and recovery['locked'] and (incident is None or
                    missing_open_incident(self.parent.incident(), incident)):
                self.parent._takeover(incident)

    async def exchange(self, session):
        headers = {'Authorization': 'Bearer ' + self.token, RECOVERY_HEADER: '1', INCIDENT_CHECK_HEADER: '1'}
        if self.alias_key is not None:
            headers[ALIAS_KEY_HEADER] = alias_key_proof(self.alias_key)
        if self.supports_materials is None:
            async with session.get(self.url + '/api/device/capabilities', ssl=self.tls, allow_redirects=False,
                                   headers=headers) as response:
                if response.status == 200:
                    self.supports_materials = object_only(await response.json()).get('materials_v1') is True
                elif response.status in (404, 405):
                    self.supports_materials = False
        stamp = time.time()
        today = datetime.fromtimestamp(stamp).date()
        with self.lock:
            status = self.parent.status(now=stamp)
            incident = self.parent.incident() if self.supports_incident else None
            revision = self._revision()
            snapshot = checked_snapshot(self._snapshot(today), today)
        snapshot_id = digest(canonical(snapshot))
        data = dict(applied=revision, day=today.isoformat(), seconds=status['seconds'], locked=status['locked'],
                    policy=validated_policy(status), snapshot_id=snapshot_id)
        if self.sent_snapshot != snapshot_id:
            data['snapshot'] = snapshot
        if self.supports_incident:
            data['incident'] = incident
        async with session.post(self.url + '/api/device/sync', json=data, ssl=self.tls, allow_redirects=False,
                                headers=headers) as response:
            if response.status != 200:
                if response.status == 401:
                    raise RuntimeError('设备连接凭据已失效，请重新配对或加载新签发的设备凭据')
                if response.status == 409:
                    raise RuntimeError('设备与中继策略版本不匹配，请核对中继备份和设备配对')
                if response.status == 412:
                    raise RuntimeError('请更新设备服务并载入最新签发的完整设备凭据')
                if response.status == 400:
                    self.supports_incident = False
                    self.supports_materials = None
                raise RuntimeError(f'同步服务返回 HTTP {response.status}')
            result = object_only(await response.json())
        if (result.get('device_id') != self.device_id
                or (result.get('snapshot_id') is not None and (not isinstance(result['snapshot_id'], str)
                    or not HASH.fullmatch(result['snapshot_id'])))):
            raise ValueError('同步设备或快照标识不匹配')
        recovery = result.get('recovery')
        if recovery is not None:
            recovery = object_only(recovery)
        if result.get('changes') is not None or recovery is not None:
            self._apply(result.get('changes'), recovery)
        self.supports_incident = result.get('takeover_v1') is True
        self.supports_materials = result.get('materials_v1') is True
        if recovery is not None:
            self.sent_snapshot = None
            self.message = '正在与中继核对家长策略和接管状态'
        else:
            self.sent_snapshot = result.get('snapshot_id')
            self.last_sync = time.time()
            self.message = '远程同步正常'

    async def context(self, _app):
        async def run():
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8), trust_env=False) as session:
                while True:
                    try:
                        await self.exchange(session)
                    except RuntimeError as exc:
                        self.message = str(exc)
                    except (aiohttp.ClientError, OSError, TimeoutError, ValueError):
                        self.message = '暂未同步，设备继续沿用上次已生效的家长设置'
                    await asyncio.sleep(10)

        task = asyncio.create_task(run()) if self.url else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
