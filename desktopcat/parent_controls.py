"""Device-wide local controls shared by child profiles and transports."""

import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import datetime, timedelta
from threading import Lock
from uuid import uuid4

from .safety import normalize

TAKEOVER = '我们先停一下，请身边的家长或老师陪你。家长可以在「成长与家长」验证后继续。'
BREAK = '今天的陪伴时间用完了。我们休息一下，明天再见。'
WORD = '这个话题先放一放，我们换个话题吧。'
PIN_SETTING = 'DESKTOPCAT_PARENT_PIN'
PIN_PATTERN = re.compile(r'[0-9]{6,12}')
PIN_SETUP = '请家长在设备本机运行 configure_parent_pin.command 设置家长验证码'
PIN_CHANGED = '家长验证码刚刚更新，请重新验证'


def _pin_digest(pin, salt, iterations):
    return hashlib.pbkdf2_hmac('sha256', pin.encode('ascii'), salt, iterations)


def validated_policy(body):
    minutes, words = body.get('daily_minutes'), body.get('words')
    if type(minutes) is not int or not 0 <= minutes <= 1440:
        raise ValueError('每日限额应为 0 至 1440 分钟')
    if not isinstance(words, list) or len(words) > 50 or not all(
            isinstance(w, str) and 0 < len(w.strip()) <= 32 and w.strip().isprintable() for w in words):
        raise ValueError('封禁词最多 50 个，每个 1 至 32 字')
    return dict(daily_minutes=minutes, words=list(dict.fromkeys(w.strip() for w in words)))


class ParentControls:
    def __init__(self, store, pin):
        self.db, self.lock = store._db, store._lock
        self.legacy_pin = pin if PIN_PATTERN.fullmatch(pin) else ''
        self.verify_lock = Lock()
        self.attempt_generation = None
        self.failures = 0
        self.retry_at = 0
        self.last_active = None
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS parent_policy(
                    id INTEGER PRIMARY KEY CHECK(id=1), locked INTEGER NOT NULL DEFAULT 0,
                    minutes INTEGER NOT NULL DEFAULT 0, words TEXT NOT NULL DEFAULT '[]');
                INSERT OR IGNORE INTO parent_policy(id) VALUES(1);
                CREATE TABLE IF NOT EXISTS device_usage(day TEXT PRIMARY KEY, seconds REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS takeover_incident(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), id TEXT NOT NULL,
                    opened INTEGER NOT NULL, closed INTEGER);
                CREATE TABLE IF NOT EXISTS guardian_pin(
                    id INTEGER PRIMARY KEY CHECK(id=1), generation INTEGER NOT NULL,
                    salt BLOB NOT NULL, digest BLOB NOT NULL, iterations INTEGER NOT NULL);
            """)
            with self.db:
                self.db.execute('''INSERT OR IGNORE INTO takeover_incident(singleton,id,opened)
                    SELECT 1,?,? FROM parent_policy WHERE locked=1''', (uuid4().hex, int(time.time())))

    def status(self, *, active=False, now=None):
        now = time.time() if now is None else now
        today = datetime.fromtimestamp(now).date()
        with self.lock, self.db:
            locked, minutes, words = self.db.execute('SELECT locked,minutes,words FROM parent_policy').fetchone()
            if active and not locked:
                # Overlapping tabs count once. A gap beyond the heartbeat lease is idle time.
                if self.last_active is not None and 0 < now - self.last_active <= 25:
                    midnight = datetime.combine(today, datetime.min.time()).timestamp()
                    for day, elapsed in ((today - timedelta(days=1), midnight - self.last_active),
                                         (today, now - max(midnight, self.last_active))):
                        if elapsed <= 0:
                            continue
                        used = self.db.execute('SELECT seconds FROM device_usage WHERE day=?',
                                               (day.isoformat(),)).fetchone()
                        if minutes:
                            elapsed = min(elapsed, minutes * 60 - (used[0] if used else 0))
                        if elapsed > 0:
                            self.db.execute('''INSERT INTO device_usage VALUES(?,?) ON CONFLICT(day)
                                               DO UPDATE SET seconds=seconds+excluded.seconds''',
                                            (day.isoformat(), elapsed))
                self.last_active = now
            row = self.db.execute('SELECT seconds FROM device_usage WHERE day=?', (today.isoformat(),)).fetchone()
            seconds = int(row[0]) if row else 0
            limit = bool(minutes and seconds >= minutes * 60)
            return dict(locked=bool(locked), limit_reached=limit, daily_minutes=minutes, seconds=seconds,
                        words=json.loads(words), pin_ready=self.pin_ready)

    @property
    def pin_generation(self):
        with self.lock:
            row = self.db.execute('SELECT generation FROM guardian_pin WHERE id=1').fetchone()
            return row[0] if row else 0

    @property
    def pin_ready(self):
        return bool(self.legacy_pin or self.pin_generation)

    def block(self, text='', *, active=False):
        state = self.status(active=active)
        if state['locked']:
            return 'takeover', TAKEOVER
        if state['limit_reached']:
            return 'limit', BREAK
        value = normalize(text)
        if any(normalize(word) in value for word in state['words']):
            return 'custom', WORD
        return None

    def takeover(self):
        with self.lock, self.db:
            self._takeover()

    def _takeover(self, incident=None):
        """Pause in the caller's transaction, using an explicitly recovered record when supplied."""
        if self.db.execute('UPDATE parent_policy SET locked=1 WHERE locked=0').rowcount or incident is not None:
            identifier, opened = (incident['id'], incident['opened']) if incident else (uuid4().hex, int(time.time()))
            self.db.execute('INSERT OR REPLACE INTO takeover_incident(singleton,id,opened) VALUES(1,?,?)',
                            (identifier, opened))
        self.last_active = None

    def incident(self):
        with self.lock:
            row = self.db.execute('SELECT id,opened,closed FROM takeover_incident WHERE singleton=1').fetchone()
            return dict(zip(('id', 'opened', 'closed'), row)) if row else None

    def verify(self, entered):
        with self.verify_lock:
            with self.lock:
                stored = self.db.execute('SELECT generation,salt,digest,iterations FROM guardian_pin WHERE id=1').fetchone()
            if stored is None and not self.legacy_pin:
                raise ValueError(PIN_SETUP)
            generation = stored[0] if stored else 0
            if generation != self.attempt_generation:
                self.attempt_generation, self.failures, self.retry_at = generation, 0, 0
            if time.monotonic() < self.retry_at:
                raise ValueError('验证次数过多，请稍后再试')
            valid = isinstance(entered, str) and PIN_PATTERN.fullmatch(entered)
            if valid:
                if stored:
                    _, salt, digest, iterations = stored
                    valid = hmac.compare_digest(digest, _pin_digest(entered, salt, iterations))
                else:
                    valid = hmac.compare_digest(self.legacy_pin, entered)
            if self.pin_generation != generation:
                raise ValueError(PIN_CHANGED)
            if not valid:
                self.failures += 1
                if self.failures >= 5:
                    self.retry_at = time.monotonic() + 60
                    self.failures = 0
                raise ValueError('家长验证码不正确')
            self.failures = 0
            return generation

    def configure_pin(self, current, new):
        if not isinstance(new, str) or not PIN_PATTERN.fullmatch(new):
            raise ValueError('新家长验证码须为 6 至 12 位数字')
        generation = self.verify(current) if self.pin_ready else 0
        salt, iterations = secrets.token_bytes(16), 600_000
        digest = _pin_digest(new, salt, iterations)
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if self.pin_generation != generation:
                raise ValueError(PIN_CHANGED)
            self.db.execute('''INSERT INTO guardian_pin VALUES(1,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                generation=excluded.generation,salt=excluded.salt,digest=excluded.digest,iterations=excluded.iterations''',
                            (generation + 1, salt, digest, iterations))

    def change(self, body):
        generation = self.verify(body.get('pin'))
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if self.pin_generation != generation:
                raise ValueError(PIN_CHANGED)
            if body.get('action') == 'unlock':
                self.db.execute('UPDATE parent_policy SET locked=0')
                self.db.execute('UPDATE takeover_incident SET closed=MAX(opened,?) WHERE closed IS NULL',
                                (int(time.time()),))
            elif body.get('action') == 'save':
                self._save_policy(validated_policy(body))
            else:
                raise ValueError('未知家长操作')
        return self.status()

    def _save_policy(self, policy):
        """Caller holds the database lock and transaction."""
        self.db.execute('UPDATE parent_policy SET minutes=?,words=?',
                        (policy['daily_minutes'], json.dumps(policy['words'])))
