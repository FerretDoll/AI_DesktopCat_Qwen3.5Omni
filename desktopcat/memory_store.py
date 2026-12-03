"""Local, user-scoped memory. Only reviewed text reaches SQLite."""

import json
import math
import threading
import time
from collections import deque

from . import safety
from .database import connect, database_api
from .education import Education


def audit_input(text: str) -> dict:
    """Normalize the classroom safety API across repository versions."""
    checker = getattr(safety, "check_input", safety.safety_redirect)
    result = checker(text)
    if isinstance(result, dict):
        risk = result.get("risk") or result.get("category") or result.get("reason")
        denied = result.get("blocked") or result.get("allowed") is False
    else:
        risk, denied = result, False
    if risk in ("privacy", "danger", "adult"):
        return {"allowed": False, "risk": "danger" if risk == "adult" else risk}
    return {"allowed": not denied, "risk": "blocked" if denied else "safe"}


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须为非空字符串")
    return value.strip()


def _blocked(*fields):
    for field in fields:
        verdict = audit_input(field)
        if not verdict["allowed"]:
            return {"stored": False, "blocked": True, "reason": verdict["risk"]}
    return None


def _episode(row):
    return {**row, "tags": json.loads(row["tags"])}


class LocalMemoryStore:
    """Local memory with an eight-entry working window per user."""

    def __init__(self, db_path=":memory:", *, db_key=None):
        self._lock = threading.RLock()
        self._working = {}
        self._database_api = database_api(db_key)
        self._db = connect(db_path, key=db_key)
        try:
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA secure_delete=ON")
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS memory_core (
                    user_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
                    updated_at REAL NOT NULL, PRIMARY KEY(user_id, key));
                CREATE TABLE IF NOT EXISTS memory_episodes (
                    id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, category TEXT NOT NULL,
                    summary TEXT NOT NULL, tags TEXT NOT NULL, importance REAL NOT NULL,
                    created_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS episodes_by_user ON memory_episodes(user_id);
                CREATE TABLE IF NOT EXISTS live_working (
                    id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, role TEXT NOT NULL,
                    text TEXT NOT NULL, created_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS live_working_by_user ON live_working(user_id, id);
                CREATE TABLE IF NOT EXISTS material_progress (
                    user_id TEXT NOT NULL, kind TEXT NOT NULL, marker INTEGER NOT NULL, completed_at REAL NOT NULL,
                    PRIMARY KEY(user_id, kind, marker));
            """)
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                self._fts = self._setup_search()
            self.education = Education(self)
        except Exception:
            self._db.close()
            raise

    def _setup_search(self):
        try:
            self._db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                summary, tags, category, content='memory_episodes', content_rowid='id')""")
            self._db.execute("SELECT rowid FROM memory_fts LIMIT 0")
        except self._database_api.OperationalError as exc:
            if "no such module: fts5" not in str(exc).lower():
                raise
            # A database may move between Python builds with different extensions.
            for trigger in ("memory_fts_insert", "memory_fts_delete"):
                self._db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            return False
        if self._database_api.sqlite_version_info >= (3, 42, 0):
            self._db.execute("INSERT INTO memory_fts(memory_fts, rank) VALUES('secure-delete', 1)")
        if not self._db.execute("""SELECT 1 FROM sqlite_master WHERE type='trigger'
                AND name='memory_fts_insert'""").fetchone():
            self._db.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
            self._db.execute("""CREATE TRIGGER memory_fts_insert AFTER INSERT ON memory_episodes
                BEGIN INSERT INTO memory_fts(rowid, summary, tags, category)
                VALUES(new.id, new.summary, new.tags, new.category); END""")
            self._db.execute("""CREATE TRIGGER memory_fts_delete AFTER DELETE ON memory_episodes
                BEGIN INSERT INTO memory_fts(memory_fts, rowid, summary, tags, category)
                VALUES('delete', old.id, old.summary, old.tags, old.category); END""")
        return True

    def set_core(self, user_id, key, value) -> dict:
        user_id, key, value = _text(user_id, "user_id"), _text(key, "key"), _text(value, "value")
        blocked = _blocked(user_id, key, value)
        if blocked:
            return blocked
        if safety.private_memory_key(key):
            return {"stored": False, "blocked": True, "reason": "privacy"}
        row = dict(user_id=user_id, key=key, value=value, updated_at=time.time())
        with self._lock, self._db:
            self._db.execute("""INSERT INTO memory_core VALUES(:user_id, :key, :value, :updated_at)
                ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value,
                updated_at=excluded.updated_at""", row)
        return {"stored": True, "blocked": False, "tier": "core", **row}

    def add_episode(self, user_id, summary, *, category="interaction", tags=(), importance=0.6) -> dict:
        user_id, summary = _text(user_id, "user_id"), _text(summary, "summary")
        category = _text(category, "category")
        if isinstance(tags, str):
            tags = (tags,)
        tags = [_text(tag, "tag") for tag in tags]
        blocked = _blocked(user_id, summary, category, *tags)
        if blocked:
            return blocked
        if type(importance) not in (float, int) or not 0 <= importance <= 1:
            raise ValueError("importance 应在 0 到 1 之间")
        if category == "safety":
            summary, tags = "触发一次安全保护拦截", []
        row = dict(user_id=user_id, category=category, summary=summary, tags=tags,
                   importance=importance, created_at=time.time())
        with self._lock, self._db:
            episode_id = self._db.execute("""INSERT INTO memory_episodes
                (user_id, category, summary, tags, importance, created_at)
                VALUES(:user_id, :category, :summary, :tags, :importance, :created_at)""",
                {**row, "tags": json.dumps(tags, ensure_ascii=False)}).lastrowid
        return {"stored": True, "blocked": False, "tier": "episodic", "id": episode_id, **row}

    def push_working(self, user_id, role, text) -> dict:
        user_id, role, text = _text(user_id, "user_id"), _text(role, "role"), _text(text, "text")
        blocked = _blocked(user_id, role, text)
        if blocked:
            return blocked
        row = dict(user_id=user_id, role=role, text=text, created_at=time.time())
        with self._lock:
            self._working.setdefault(user_id, deque(maxlen=8)).append(row)
        return {"stored": True, "blocked": False, "tier": "working", **row}

    def store_live_exchange(self, user_id, user_text, assistant_reply):
        """Review both sides before committing the pair and trimming the durable window."""
        if not user_text.strip() or not assistant_reply.strip() or _blocked(user_id, user_text, assistant_reply):
            return False
        now = time.time()
        with self._lock, self._db:
            self._db.executemany("INSERT INTO live_working(user_id, role, text, created_at) VALUES(?,?,?,?)",
                                 [(user_id, "user", user_text, now), (user_id, "assistant", assistant_reply, now)])
            self._db.execute("""DELETE FROM live_working WHERE user_id=? AND id NOT IN
                (SELECT id FROM live_working WHERE user_id=? ORDER BY id DESC LIMIT 8)""", (user_id, user_id))
        return True

    def _working_rows(self, user_id=None):
        query = "SELECT user_id, role, text, created_at FROM live_working"
        sql = query + (" WHERE user_id=?" if user_id is not None else "") + " ORDER BY id"
        rows = [dict(row) for row in self._db.execute(sql, () if user_id is None else (user_id,))]
        rows.extend(row for uid, entries in self._working.items() if user_id is None or uid == user_id
                    for row in entries)
        windows = {}
        for row in sorted(rows, key=lambda row: row["created_at"]):
            windows.setdefault(row["user_id"], deque(maxlen=8)).append(row)
        return [row for entries in windows.values() for row in entries]

    def consolidate_working(self, user_id) -> dict:
        user_id = _text(user_id, "user_id")
        with self._lock:
            entries = self._working_rows(user_id)
            if not entries:
                return {"stored": False, "blocked": False, "count": 0}
            summary = "\n".join(f"{entry['role']} · {entry['text']}" for entry in entries)
            result = self.add_episode(user_id, summary)
            if result["stored"] or result["blocked"]:
                self._working.pop(user_id, None)
                with self._db:
                    self._db.execute("DELETE FROM live_working WHERE user_id=?", (user_id,))
            return {**result, "count": len(entries) if result["stored"] else 0}

    def _find_episodes(self, user_id, terms):
        ranks = {}
        if terms and self._fts:
            expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
            ranks = dict(self._db.execute("""SELECT e.id, bm25(memory_fts) FROM memory_fts
                JOIN memory_episodes e ON e.id=memory_fts.rowid
                WHERE memory_fts MATCH ? AND e.user_id=?""", (expression, user_id)))
        # Chinese text often has no word boundaries. Literal substring matches complement FTS.
        query = "SELECT * FROM memory_episodes WHERE user_id=?"
        params = [user_id]
        if terms:
            predicates = []
            for term in terms:
                escaped = term.replace("!", "!!").replace("%", "!%").replace("_", "!_")
                predicates.append("(summary || ' ' || tags || ' ' || category) LIKE ? ESCAPE '!'")
                params.append(f"%{escaped}%")
            if ranks:
                # Reuse the MATCH expression, keeping SQL size independent of the hit count.
                predicates.append("id IN (SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?)")
                params.append(expression)
            query += " AND (" + " OR ".join(predicates) + ")"
        return [_episode(row) for row in self._db.execute(query, params)], ranks

    def recall(self, user_id, query="", *, top_k=5) -> list[dict]:
        user_id = _text(user_id, "user_id")
        if not isinstance(query, str) or type(top_k) is not int or top_k < 0:
            raise ValueError("query 应为字符串，top_k 应为非负整数")
        if not top_k:
            return []
        terms = list(dict.fromkeys(query.lower().split()))
        now, hits = time.time(), []

        def rank(tier, row, searchable, importance, timestamp, fts_rank=None):
            matches = sum(term in searchable.lower() for term in terms)
            if terms and not matches and fts_rank is None:
                return
            lexical = matches / len(terms) if terms else 0.0
            fts = 0.0 if fts_rank is None else 1 - 1 / (1 + abs(fts_rank))
            freshness = math.exp(-max(0, now - timestamp) / (30 * 86400))
            score = 0.6 * lexical + 0.1 * fts + 0.2 * importance + 0.1 * freshness
            hits.append({**row, "tier": tier, "score": score})

        with self._lock:
            for row in self._db.execute("SELECT * FROM memory_core WHERE user_id=?", (user_id,)):
                rank("core", row, row["key"] + " " + row["value"], 0.85, row["updated_at"])
            episodes, ranks = self._find_episodes(user_id, terms)
            for row in episodes:
                body = " ".join([row["summary"], row["category"], *row["tags"]])
                rank("episodic", row, body, row["importance"], row["created_at"], ranks.get(row["id"]))
            for row in self._working_rows(user_id):
                rank("working", row, row["text"], 0.5, row["created_at"])
        hits.sort(key=lambda r: (r["score"], r.get("created_at", r.get("updated_at"))), reverse=True)
        return hits[:top_k]

    def snapshot(self, user_id=None) -> dict:
        clause, params = ("", ()) if user_id is None else (" WHERE user_id=?", (_text(user_id, "user_id"),))
        with self._lock:
            core = [dict(r) for r in self._db.execute(
                "SELECT * FROM memory_core" + clause + " ORDER BY user_id, key", params)]
            episodes = [_episode(r) for r in self._db.execute(
                "SELECT * FROM memory_episodes" + clause + " ORDER BY id DESC", params)]
            working = self._working_rows(user_id)
        tiers = {"core": core, "episodic": episodes, "working": working}
        return {**tiers, "counts": {tier: len(rows) for tier, rows in tiers.items()}}

    def clear_user(self, user_id=None) -> dict:
        clause, params = ("", ()) if user_id is None else (" WHERE user_id=?", (_text(user_id, "user_id"),))
        with self._lock:
            working = len(self._working_rows(user_id))
            with self._db:
                self._db.execute("DELETE FROM live_working" + clause, params)
                for table in ("education_tasks", "education_events", "education_mastery", "material_progress"):
                    self._db.execute("DELETE FROM " + table + clause, params)
                core = self._db.execute("DELETE FROM memory_core" + clause, params).rowcount
                episodes = self._db.execute("DELETE FROM memory_episodes" + clause, params).rowcount
            if params:
                self._working.pop(params[0], None)
            else:
                self._working.clear()
        return {"cleared": True, "counts": {"core": core, "episodic": episodes, "working": working}}

    def materials_progress(self, uid):
        with self._lock:
            rows = self._db.execute('SELECT kind, marker FROM material_progress WHERE user_id=? ORDER BY marker', (uid,))
            progress = {'book': [], 'stroke': []}
            for kind, marker in rows:
                progress[kind].append(marker)
            return progress

    def material_completions(self, uid, since=0, until=float('inf')):
        with self._lock:
            return self._db.execute('''SELECT kind, marker, completed_at FROM material_progress
                WHERE user_id=? AND completed_at>=? AND completed_at<?
                ORDER BY completed_at DESC, kind, marker''', (uid, since, until)).fetchall()

    def complete_material(self, uid, kind, marker):
        with self._lock, self._db:
            result = self._db.execute('INSERT OR IGNORE INTO material_progress VALUES(?,?,?,?)',
                                      (uid, kind, marker, time.time()))
            return result.rowcount == 1

    def close(self):
        with self._lock:
            self._db.close()
            self._working.clear()
