"""User-scoped companion insights. Activity storage contains no conversation text."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import math
import sqlite3
from threading import RLock
import time


AXES = ("语言表达", "荆楚文化", "逻辑探索", "专注自律", "情绪共情", "安全习惯")
# Public descriptions and practice points, in AXES order.
ACTIVITIES = {
    "chat": ("和伙伴聊了一个话题", (4, 0, 1, 0, 1, 0)),
    "persona": ("体验了一位文创伙伴", (0, 5, 1, 0, 0, 0)),
    "posture_good": ("保持了舒适的坐姿", (0, 0, 0, 4, 0, 1)),
    "posture_alert": ("收到一次坐姿与护眼提醒", (0, 0, 0, 0, 0, 0)),
    "privacy_blocked": ("伙伴保护了一次个人隐私", (0, 0, 0, 0, 0, 4)),
    "learning": ("完成了一次学习探索", (1, 0, 4, 2, 0, 0)),
    "feed": ("给桌面伙伴补充了能量", (0, 0, 0, 0, 5, 0)),
}
DEFAULT_PERSONAS = {"cat": "知学侠 · 萌猫", "crane": "黄鹤灵伴", "porpoise": "长江江豚", "chime": "楚韵编钟"}
FOCUS_KINDS = frozenset({"learning", "posture_good"})
DAY = timedelta(days=1)


def _optional(obj, method, fallback, *args):
    try:
        result = getattr(obj, method)(*args)
    except Exception:  # Optional device/provider may be absent, offline or closed.
        return fallback
    return result if isinstance(result, type(fallback)) else fallback


def _user_id(value):
    # LocalMemoryStore.snapshot(None) is an administrative, all-user read.
    if not isinstance(value, str) or not value.strip():
        raise ValueError("user_id 必须为非空字符串")
    return value.strip()


@dataclass(frozen=True)
class _Activity:
    stamp: float
    kind: str
    category: str
    minutes: int
    persona: str

    def public(self):
        return dict(time=datetime.fromtimestamp(self.stamp).isoformat(timespec="seconds"),
                    kind=self.kind, category=self.category, minutes=self.minutes,
                    summary=ACTIVITIES[self.kind][0])


def _memory_dates(snapshot):
    for tier, field in (("core", "updated_at"), ("episodic", "created_at"), ("working", "created_at")):
        for row in snapshot.get(tier, []):
            if row.get(field) is not None:
                yield date.fromtimestamp(row[field])


def _demo_days(today, earliest):
    """Seed only the time before the first real observation, never today."""
    days = {}
    kinds = ("chat", "learning", "persona", "posture_good", "feed")
    for offset in range(1, 14):
        day = today - offset * DAY
        if day >= earliest:
            continue
        stamp = datetime.combine(day, datetime.min.time()).replace(hour=16).timestamp()
        days[day] = [
            _Activity(stamp + i * 300, kinds[(offset + i) % len(kinds)], "interaction", 3,
                      DEFAULT_PERSONAS["crane"])
            for i in range(1 + offset % 5)
        ]
    return days


def _radar(days, today):
    monday = today - today.weekday() * DAY

    def scores(start):
        counts = Counter(event.kind for day, events in days.items() if start <= day < start + 7 * DAY
                         for event in events)
        return [min(100, sum(n * ACTIVITIES[kind][1][axis] for kind, n in counts.items()))
                for axis in range(len(AXES))]

    current, previous = scores(monday), scores(monday - 7 * DAY)
    gains = [a - b for a, b in zip(current, previous)]
    if max(gains) > 0:
        summary = f"本周在「{AXES[gains.index(max(gains))]}」上的练习积分已超过上周。"
    elif any(current):
        summary = f"本周练习最多的是「{AXES[current.index(max(current))]}」。"
    else:
        summary = "本周的练习记录会从下一次互动开始积累。"
    return dict(axes=list(AXES), current=current, previous=previous, summary=summary)


def _parent_report(events):
    counts = Counter(event.kind for event in events)
    learning = sum(event.minutes for event in events if event.kind == "learning" or event.category == "learning")
    summary = dict(total_minutes=sum(e.minutes for e in events), interactions=len(events),
                   learning_minutes=learning, posture_alerts=counts["posture_alert"],
                   privacy_blocks=counts["privacy_blocked"])
    hourly = [dict(hour=h, count=0, minutes=0, focus_minutes=0) for h in range(8, 23)]
    for event in events:
        hour = datetime.fromtimestamp(event.stamp).hour
        if 8 <= hour <= 22:
            slot = hourly[hour - 8]
            slot["count"] += 1
            slot["minutes"] += event.minutes
            if event.kind in FOCUS_KINDS:
                slot["focus_minutes"] += event.minutes
    if learning:
        headline = f"今天孩子留了 {learning} 分钟给自己的好奇心，可以请孩子讲讲其中最有意思的一刻。"
    elif events:
        headline = f"今天的小小足迹里，孩子{ACTIVITIES[events[0].kind][0]}。"
    else:
        headline = "今天还没有陪伴记录，有空时一起聊一句就好。"
    suggestions = ["晚饭时可以问问孩子，今天最想把哪件事讲给家人听。"]
    if counts["posture_alert"]:
        suggestions.append("下次护眼提醒响起时，可以一起起身看看远处。")
    if counts["privacy_blocked"]:
        suggestions.append("可以和孩子约好，碰到索要个人信息的问题就一起商量。")
    if len(suggestions) == 1:
        suggestions.append("下次让孩子自己选一位文创伙伴，带着一个问题去探索。")
    return dict(headline=headline, today_summary=summary, today_timeline=[e.public() for e in events],
                hourly_focus=hourly, suggestions=suggestions)


class InsightsEngine:
    def __init__(self, memory_store=None, bio_life=None, emotion_engine=None, persona_engine=None):
        self.memory_store = memory_store
        self.bio_life = bio_life
        self.emotion_engine = emotion_engine
        self.persona_engine = persona_engine
        self._events = defaultdict(list)
        # LocalMemoryStore owns the connection and serializes its transactions with this lock.
        self._db = getattr(memory_store, "_db", None)
        self._lock = RLock()
        if isinstance(self._db, sqlite3.Connection):
            self._lock = getattr(memory_store, "_lock", None) or self._lock
            try:
                with self._lock, self._db:
                    self._db.execute("""CREATE TABLE IF NOT EXISTS insights_activity (
                        user_id TEXT NOT NULL, stamp REAL NOT NULL, kind TEXT NOT NULL,
                        category TEXT NOT NULL, minutes INTEGER NOT NULL, persona TEXT NOT NULL)""")
                    self._db.execute("CREATE INDEX IF NOT EXISTS insights_by_user ON insights_activity(user_id, stamp)")
            except sqlite3.Error:
                self._db = None
        else:
            self._db = None

    def _personas(self):
        aliases = DEFAULT_PERSONAS.copy()
        for item in _optional(self.persona_engine, "list_personas", []):
            if item.get("name") and item.get("slug"):
                aliases[item["slug"]] = item["name"]
        active = _optional(self.persona_engine, "current", {}).get("name") or aliases["cat"]
        aliases.update({name: name for name in (*aliases.values(), active)})
        return active, aliases

    def record_activity(self, user_id, *, kind, summary, category="interaction", minutes=1, now=None):
        """Record one event. Return exactly the redacted entry used by the parent timeline."""
        user_id = _user_id(user_id)
        if kind not in ACTIVITIES or type(minutes) is not int or minutes < 0:
            raise ValueError("活动类型无效或分钟数不是非负整数")
        if isinstance(now, datetime):
            now = now.timestamp()
        stamp = time.time() if now is None else float(now)
        persona = ""
        if kind == "persona":
            active, aliases = self._personas()
            persona = aliases.get(summary) or aliases.get(category) or active
        # Arbitrary category and summary values can both contain a child's words.
        safe_category = category if category in (*ACTIVITIES, "interaction", "culture", "posture", "safety", "专注自律") else "interaction"
        event = _Activity(stamp, kind, safe_category, minutes, persona)
        entry = event.public()
        with self._lock:
            if self._db is None:
                self._events[user_id].append(event)
            else:
                with self._db:
                    self._db.execute("INSERT INTO insights_activity VALUES (?, ?, ?, ?, ?, ?)",
                                     (user_id, stamp, kind, safe_category, minutes, persona))
        return entry

    def clear_user(self, user_id=None):
        """Erase activity alongside a user's memories. None clears every user's activity."""
        if user_id is not None:
            user_id = _user_id(user_id)
        with self._lock:
            if self._db is not None:
                with self._db:
                    if user_id is None:
                        self._db.execute("DELETE FROM insights_activity")
                    else:
                        self._db.execute("DELETE FROM insights_activity WHERE user_id=?", (user_id,))
            elif user_id is None:
                self._events.clear()
            else:
                self._events.pop(user_id, None)

    def _activities(self, user_id):
        with self._lock:
            if self._db is None:
                rows = self._events.get(user_id, ())
                return sorted(reversed(rows), key=lambda event: event.stamp, reverse=True)
            return [_Activity(*row) for row in self._db.execute("""
                SELECT stamp, kind, category, minutes, persona FROM insights_activity
                WHERE user_id=? ORDER BY stamp DESC, rowid DESC""", (user_id,))]

    def build_memory_graph(self, user_id="guest", user_name="主人") -> dict:
        user_id = _user_id(user_id)
        snapshot = _optional(self.memory_store, "snapshot", {}, user_id)
        active, aliases = self._personas()
        nodes, edges = {}, {}

        def node(key, label, group, radius, text, stamp=None, tags=(), opacity=1.0):
            nodes[key] = dict(id=key, label=label, group=group, radius=radius, opacity=opacity,
                              detail=dict(text=text, layer=group, time=stamp, tags=list(tags)))

        def link(source, target):
            edges[source, target] = dict(source=source, target=target)

        node("user", user_name, "owner", 26, user_name)
        node("robot", active, "robot", 22, f"当前陪伴{user_name}的文创伙伴是{active}")
        link("user", "robot")
        for row in snapshot.get("core", []):
            key, value = row["key"], row["value"]
            node_id = f"core:{key}"
            node(node_id, value, "core", 16, f"{key} · {value}", row.get("updated_at"), [key])
            link("user", node_id)
        now = time.time()
        for row in snapshot.get("episodic", []):
            node_id, body = f"episode:{row['id']}", row["summary"]
            tags = list(dict.fromkeys([row.get("category") or "interaction", *row.get("tags", [])]))
            stamp = row.get("created_at")
            age = max(0, now - stamp) if stamp is not None else 0
            importance = min(1.0, max(0.0, row.get("importance", 0.6)))
            opacity = round(0.25 + 0.75 * (0.3 + 0.7 * importance) * math.exp(-age / (30 * 86400)), 3)
            node(node_id, body[:24], "episodic", 11 + round(4 * importance), body, stamp, tags, opacity)
            link("user", node_id)
            for tag in tags:
                persona = aliases.get(tag)
                if persona == active:
                    target = "robot"
                elif persona:
                    target = f"persona:{persona}"
                    node(target, persona, "persona", 16, f"文创伙伴 · {persona}", tags=[persona])
                else:
                    target = f"tag:{tag}"
                    node(target, tag, "tag", 10, f"共享主题 · {tag}", tags=[tag])
                link(node_id, target)
        return dict(nodes=list(nodes.values()), edges=list(edges.values()),
                    stats=dict(node_count=len(nodes), edge_count=len(edges)))

    def build_overview(self, user_id="guest", user_name="主人", *, include_demo_history=True) -> dict:
        user_id = _user_id(user_id)
        today = date.today()
        snapshot = _optional(self.memory_store, "snapshot", {}, user_id)
        days = defaultdict(list)
        for event in self._activities(user_id):
            day = date.fromtimestamp(event.stamp)
            if day <= today:
                days[day].append(event)
        observed = {day for day in _memory_dates(snapshot) if day <= today} | set(days)
        demo = _demo_days(today, min(observed, default=today)) if include_demo_history else {}
        days.update(demo)
        observed.update(demo)
        streak, cursor = 0, today if today in observed else today - DAY
        while cursor in observed:
            streak += 1
            cursor -= DAY
        heatmap = []
        for offset in reversed(range(84)):
            day = today - offset * DAY
            entries = days.get(day, [])
            count = len(entries)
            highlights = list(dict.fromkeys(ACTIVITIES[e.kind][0] for e in entries))
            heatmap.append(dict(date=day.isoformat(), weekday=day.weekday(), count=count,
                                level=sum(count >= n for n in (1, 3, 5, 8)),
                                minutes=sum(e.minutes for e in entries),
                                focus_minutes=sum(e.minutes for e in entries if e.kind in FOCUS_KINDS),
                                highlights=highlights, is_today=day == today))
        counts = Counter(e.kind for entries in days.values() for e in entries)
        good = counts["posture_good"]
        posture_checks = good + counts["posture_alert"]
        active, aliases = self._personas()
        real_choices = Counter(e.persona for day, entries in days.items() if day not in demo
                               for e in entries if e.persona)
        core = {r["key"]: r["value"] for r in snapshot.get("core", [])}
        favorite = (real_choices.most_common(1)[0][0] if real_choices else
                    aliases.get(core.get("favorite_ip")) or active)
        radar = _radar(days, today)
        portrait = self._portrait(user_name, favorite, core, counts, radar["current"])
        emotion = _optional(self.emotion_engine, "snapshot", {})
        life = _optional(self.bio_life, "snapshot", {})
        moods = Counter(row["label"] for row in emotion.get("history", []) if row.get("label"))
        return dict(days_together=(today - min(observed)).days + 1 if observed else 0,
                    streak_days=streak, is_demo_baseline=bool(demo), total_interactions=sum(counts.values()),
                    favorite_persona=favorite, posture_good_rate=round(100 * good / posture_checks, 1) if posture_checks else None,
                    privacy_blocks=counts["privacy_blocked"], how_robot_sees_owner=portrait,
                    heatmap=heatmap, radar6=radar, parent_report=_parent_report(days.get(today, [])),
                    emotion_stats=dict(current_mood=emotion.get("label"), mood_counts=dict(moods),
                                       affinity=emotion.get("affinity"), affection=life.get("affection")))

    @staticmethod
    def _portrait(name, favorite, core, counts, scores):
        if counts["persona"]:
            title = "好奇的荆楚文化探索者"
        elif counts["chat"]:
            title = "爱提问题的小伙伴"
        else:
            title = "等待一起发现的小伙伴"
        parts = [f"{name}，下次见到{favorite}，你最想一起做什么？"]
        memory = next((v for k, v in core.items() if k not in ("nickname", "favorite_ip")), None)
        if memory:
            parts.append(f"你说过的「{memory}」，我还记得。")
        if counts["chat"]:
            parts.append("我喜欢听你慢慢把自己的想法讲出来。")
        if counts["posture_good"]:
            parts.append("看到你坐得舒舒服服，我也跟着放松了。")
        elif counts["posture_alert"]:
            parts.append("下一次，我们一起抬头看看窗外吧。")
        traits = [dict(label=label, weight=scores[axis]) for label, axis in
                  (("好奇心", 2), ("温柔度", 4), ("文化热爱", 1), ("自律度", 3))]
        return dict(title=title, monologue="".join(parts), traits=traits)
