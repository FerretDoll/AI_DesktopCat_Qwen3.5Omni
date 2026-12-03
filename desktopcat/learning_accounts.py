"""Adult-managed, browser-scoped learner access and local class enrollment."""

import asyncio
import json
import secrets
import time
from uuid import uuid4

from aiohttp import web

from .identity_roles import name_key
from .parent_controls import PIN_CHANGED
from .safety import safety_redirect


AGES = ('3-5', '6-8', '9-12', '13-17')
STUDENT_PREFIX = 'learner_'
ADULT_COOKIE = 'desktopcat_guardian'
LEARNER_COOKIE = 'desktopcat_learner'
ADULT_SECONDS = 900
LEARNER_SECONDS = 4 * 60 * 60


def is_learner(uid):
    return isinstance(uid, str) and uid.strip().startswith(STUDENT_PREFIX)


def _label(value, field, limit):
    if not isinstance(value, str):
        raise ValueError(f'请填写{field}')
    value = value.strip()
    if not 1 <= len(value) <= limit or not value.isprintable() or safety_redirect(value, trusted=True):
        raise ValueError(f'{field}应为 1 至 {limit} 个可显示字符，请使用常用简称')
    return value


class LearningAccounts:
    def __init__(self, store, parent):
        self.db, self.lock = store._db, store._lock
        self.parent = parent
        self.sessions = {}
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS learning_classes (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS learning_profiles (
                    user_id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL, age_group TEXT NOT NULL,
                    class_id TEXT REFERENCES learning_classes(id), archived INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS learning_class_members ON learning_profiles(class_id, archived);
                CREATE UNIQUE INDEX IF NOT EXISTS learning_active_names ON
                    learning_profiles(COALESCE(class_id, ''), name_key) WHERE archived=0;
            """)

    @staticmethod
    def _response(data):
        return web.json_response(data, headers={'Cache-Control': 'no-store'})

    def _session(self, request, cookie):
        token = request.cookies.get(cookie)
        session = self.sessions.get(token)
        if session is not None and session[1] == cookie:
            if session[0] > time.monotonic() and session[3] == self.parent.pin_generation:
                return session
            self.sessions.pop(token, None)
        return None

    def _end(self, request, response, cookie):
        token = request.cookies.get(cookie)
        session = self.sessions.get(token)
        if session is not None and session[1] == cookie:
            self.sessions.pop(token, None)
        response.del_cookie(cookie, path='/' if cookie == LEARNER_COOKIE else '/api/embodied')

    def _begin(self, request, response, cookie, subject, seconds, generation):
        self._end(request, response, cookie)
        now = time.monotonic()
        self.sessions = {token: item for token, item in self.sessions.items() if item[0] > now}
        if len(self.sessions) >= 512:
            self.sessions.pop(next(iter(self.sessions)))
        token = secrets.token_urlsafe(32)
        self.sessions[token] = (now + seconds, cookie, subject, generation)
        response.set_cookie(cookie, token, max_age=seconds, httponly=True, samesite='Strict',
                            secure=request.secure, path='/' if cookie == LEARNER_COOKIE else '/api/embodied')

    def require_adult(self, request):
        session = self._session(request, ADULT_COOKIE)
        if session is None:
            raise web.HTTPUnauthorized(text=json.dumps({'error': '请先在「成长与家长」验证管理身份'}),
                                       content_type='application/json', headers={'Cache-Control': 'no-store'})
        return session[3]

    def learner(self, request):
        session = self._session(request, LEARNER_COOKIE)
        return self._profile(session[2]) if session else None

    def _profile(self, uid):
        with self.lock:
            row = self.db.execute('SELECT user_id, name, age_group, class_id FROM learning_profiles '
                                  'WHERE user_id=? AND archived=0', (uid,)).fetchone()
        return dict(row) if row is not None else None

    def has_profiles(self):
        with self.lock:
            return self.db.execute('SELECT 1 FROM learning_profiles LIMIT 1').fetchone() is not None

    def session_status(self, request):
        return self._response(dict(manage=bool(self._session(request, ADULT_COOKIE)),
                                   learner=self.learner(request), pin_ready=self.parent.pin_ready))

    async def change_session(self, request, body):
        action = body.get('action')
        if action == 'unlock':
            generation = await asyncio.to_thread(self.parent.verify, body.get('pin'))
            if generation != self.parent.pin_generation:
                raise ValueError(PIN_CHANGED)
            response = self._response(dict(manage=True, learner=self.learner(request), pin_ready=True))
            self._begin(request, response, ADULT_COOKIE, True, ADULT_SECONDS, generation)
            return response
        if action == 'select':
            generation = self.require_adult(request)
            uid = body.get('user_id')
            learner = self._profile(uid) if is_learner(uid) else None
            if learner is None:
                raise ValueError('请选择可用的学习档案')
            response = self._response(dict(manage=False, learner=learner, pin_ready=True))
            self._end(request, response, ADULT_COOKIE)
            self._begin(request, response, LEARNER_COOKIE, uid, LEARNER_SECONDS, generation)
            return response
        if action == 'exit':
            response = self._response(dict(manage=bool(self._session(request, ADULT_COOKIE)), learner=None,
                                           pin_ready=self.parent.pin_ready))
            self._end(request, response, LEARNER_COOKIE)
            return response
        if action == 'logout':
            response = self._response(dict(manage=False, learner=self.learner(request), pin_ready=self.parent.pin_ready))
            self._end(request, response, ADULT_COOKIE)
            return response
        raise ValueError('未知档案会话操作')

    def _class_name(self, class_id):
        row = self.db.execute('SELECT name FROM learning_classes WHERE id=?', (class_id,)).fetchone()
        if row is None:
            raise ValueError('请选择已有班级')
        return row[0]

    def roster(self):
        with self.lock:
            classes = [dict(row) for row in self.db.execute('SELECT id, name FROM learning_classes ORDER BY name_key')]
            profiles = [dict(row) for row in self.db.execute('SELECT user_id, name, age_group, class_id, archived '
                        'FROM learning_profiles ORDER BY archived, name_key, user_id')]
        return dict(classes=classes, profiles=profiles)

    def update_roster(self, body):
        action = body.get('action')
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if action == 'save_class':
                self._save_class(body)
            elif action == 'save_learner':
                self._save_profile(body)
            else:
                raise ValueError('未知档案操作')
        return self.roster()

    def _save_class(self, body):
        identifier = body.get('id')
        label = _label(body.get('name'), '班级名称', 32)
        key = name_key(label)
        if identifier is not None:
            if not isinstance(identifier, str):
                raise ValueError('请选择已有班级')
            self._class_name(identifier)
        conflict = self.db.execute('SELECT id FROM learning_classes WHERE name_key=?', (key,)).fetchone()
        if conflict is not None and conflict[0] != identifier:
            raise ValueError('该班级名称已存在')
        self.db.execute('INSERT INTO learning_classes VALUES(?,?,?) ON CONFLICT(id) DO UPDATE '
                        'SET name=excluded.name, name_key=excluded.name_key', (identifier or uuid4().hex, label, key))

    def _save_profile(self, body):
        uid, age, class_id = body.get('user_id'), body.get('age_group'), body.get('class_id')
        if class_id == '':
            class_id = None
        archived = body.get('archived', False)
        if age not in AGES or type(archived) is not bool:
            raise ValueError('请选择有效的年龄段和档案状态')
        if uid is not None and (not is_learner(uid) or not self.db.execute(
                'SELECT 1 FROM learning_profiles WHERE user_id=?', (uid,)).fetchone()):
            raise ValueError('请选择已有学习档案')
        if class_id is not None:
            if not isinstance(class_id, str):
                raise ValueError('请选择已有班级')
            self._class_name(class_id)
        label = _label(body.get('name'), '学习称呼', 24)
        key = name_key(label)
        if not archived and self.db.execute('SELECT 1 FROM learning_profiles WHERE COALESCE(class_id,\'\')=? '
                'AND name_key=? AND archived=0 AND user_id<>?', (class_id or '', key, uid or '')).fetchone():
            raise ValueError('同一班级已有相同的学习称呼')
        self.db.execute('INSERT INTO learning_profiles VALUES(?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET '
                        'name=excluded.name, name_key=excluded.name_key, age_group=excluded.age_group, '
                        'class_id=excluded.class_id, archived=excluded.archived',
                        (uid or STUDENT_PREFIX + uuid4().hex, label, key, age, class_id, archived))
        if archived:
            self.sessions = {token: session for token, session in self.sessions.items() if session[2] != uid}

    def class_summary(self, class_id, since, until):
        with self.lock:
            name = self._class_name(class_id)
            rows = self.db.execute("""
                SELECT p.name, COUNT(e.task_id) AS completed, COALESCE(SUM(e.first_correct), 0) AS correct,
                       COALESCE(SUM(e.hints), 0) AS hints, COALESCE(SUM(e.unclear), 0) AS unclear
                FROM learning_profiles p LEFT JOIN education_events e
                  ON e.user_id=p.user_id AND e.stamp>=? AND e.stamp<?
                WHERE p.class_id=? AND p.archived=0
                GROUP BY p.user_id ORDER BY p.name_key, p.user_id
            """, (since, until, class_id))
            members = [dict(row) for row in rows]
            skills = [dict(row) for row in self.db.execute("""
                SELECT e.skill, COUNT(*) AS completed, SUM(e.first_correct) AS correct,
                       SUM(e.hints) AS hints, SUM(e.unclear) AS unclear
                FROM education_events e JOIN learning_profiles p ON p.user_id=e.user_id
                WHERE p.class_id=? AND p.archived=0 AND e.stamp>=? AND e.stamp<?
                GROUP BY e.skill ORDER BY SUM(e.first_correct)*1.0/COUNT(*), e.skill
            """, (class_id, since, until))]
            materials = [dict(row) for row in self.db.execute("""
                SELECT p.name, COUNT(CASE WHEN m.kind='book' THEN 1 END) AS book,
                               COUNT(CASE WHEN m.kind='stroke' THEN 1 END) AS stroke
                FROM learning_profiles p LEFT JOIN material_progress m
                  ON m.user_id=p.user_id AND m.completed_at>=? AND m.completed_at<?
                WHERE p.class_id=? AND p.archived=0
                GROUP BY p.user_id ORDER BY p.name_key, p.user_id
            """, (since, until, class_id))]
        return dict(name=name, members=members, skills=skills,
                    participating=sum(row['completed'] > 0 for row in members),
                    completed=sum(row['completed'] for row in members),
                    materials=dict(members=materials,
                                   participating=sum(bool(row['book'] or row['stroke']) for row in materials),
                                   book=sum(row['book'] for row in materials), stroke=sum(row['stroke'] for row in materials)))
