import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from desktopcat.insights import InsightsEngine
from desktopcat.memory_store import LocalMemoryStore


AXES = ["语言表达", "荆楚文化", "逻辑探索", "专注自律", "情绪共情", "安全习惯"]


def at(day, hour=12):
    return datetime.combine(day, time(hour))


class InsightsTests(unittest.TestCase):
    def setUp(self):
        self.today = date.today()
        self.store = LocalMemoryStore()
        self.addCleanup(self.store.close)
        self.persona = Mock()
        self.persona.current.return_value = {"name": "黄鹤灵伴"}
        self.persona.list_personas.return_value = [{"name": "黄鹤灵伴", "slug": "crane"}]
        self.engine = InsightsEngine(self.store, persona_engine=self.persona)

    def overview(self):
        return self.engine.build_overview("kid", "小雨", include_demo_history=False)

    def test_graph_details_clustering_and_isolation(self):
        self.store.set_core("kid", "interest", "楚辞")
        self.store.set_core("other", "interest", "不在这个图里")
        episodes = [self.store.add_episode("kid", "一起读了一首很长的诗" * 6, category="learning",
                                           tags=("诗词", slug, "诗词"), importance=importance)
                    for slug, importance in (("crane", 1), ("chime", 0))]
        graph = self.engine.build_memory_graph("kid", "小雨")
        nodes = {n["id"]: n for n in graph["nodes"]}
        edges = {(e["source"], e["target"]) for e in graph["edges"]}
        self.assertEqual(graph["stats"], {"node_count": len(nodes), "edge_count": len(edges)})
        self.assertEqual(graph["stats"]["edge_count"], len(graph["edges"]))
        self.assertIn(("user", "robot"), edges)
        self.assertEqual((nodes["user"]["label"], nodes["user"]["group"], nodes["user"]["radius"]), ("小雨", "owner", 26))
        self.assertEqual((nodes["robot"]["label"], nodes["robot"]["group"], nodes["robot"]["radius"]), ("黄鹤灵伴", "robot", 22))
        self.assertIn(("user", "core:interest"), edges)
        self.assertEqual(nodes["core:interest"]["radius"], 16)
        self.assertEqual(nodes["core:interest"]["group"], "core")
        for tag in ("learning", "诗词"):
            self.assertEqual(nodes[f"tag:{tag}"]["group"], "tag")
            self.assertEqual(nodes[f"tag:{tag}"]["radius"], 10)
        for row, target, radius in zip(episodes, ("robot", "persona:楚韵编钟"), (15, 11)):
            key = f"episode:{row['id']}"
            self.assertEqual((nodes[key]["group"], nodes[key]["radius"]), ("episodic", radius))
            self.assertEqual(nodes[key]["detail"]["text"], row["summary"])
            self.assertEqual(nodes[key]["detail"]["time"], row["created_at"])
            self.assertIn("诗词", nodes[key]["detail"]["tags"])
            for neighbor in ("tag:诗词", "tag:learning", target):
                self.assertIn((key, neighbor), edges)
        for n in nodes.values():
            self.assertEqual(set(n["detail"]), {"text", "time", "tags", "layer"})
        self.assertNotIn("不在这个图里", str(nodes))
        recent = nodes[f"episode:{episodes[0]['id']}"]["opacity"]
        later = episodes[0]["created_at"] + 30 * 86400
        with patch("desktopcat.insights.time.time", return_value=later):
            aged = self.engine.build_memory_graph("kid")
        faded = next(n for n in aged["nodes"] if n["id"] == f"episode:{episodes[0]['id']}")
        self.assertLess(faded["opacity"], recent)

    def test_live_activity_updates_redacted_heatmap_parent_and_weekly_radar(self):
        secret = "我的电话号码是13812345678"
        for hour, (kind, axis) in enumerate((("chat", 0), ("persona", 1), ("learning", 2),
                                              ("posture_good", 3), ("feed", 4), ("privacy_blocked", 5)), 8):
            with self.subTest(kind=kind):
                before = self.overview()
                entry = self.engine.record_activity("kid", kind=kind, category=secret, summary=secret,
                                                    minutes=3, now=at(self.today, hour))
                after = self.overview()
                self.assertEqual(after["heatmap"][-1]["count"], before["heatmap"][-1]["count"] + 1)
                self.assertGreater(after["radar6"]["current"][axis], before["radar6"]["current"][axis])
                self.assertEqual(after["radar6"]["previous"], before["radar6"]["previous"])
                self.assertEqual(after["parent_report"]["today_timeline"][0], entry)
                focus = 3 if kind in {"learning", "posture_good"} else 0
                self.assertEqual(after["parent_report"]["hourly_focus"][hour - 8],
                                 {"hour": hour, "count": 1, "minutes": 3, "focus_minutes": focus})
                self.assertNotIn(secret, json.dumps(after, ensure_ascii=False))
        self.engine.record_activity("kid", kind="posture_alert", summary=secret, minutes=0, now=at(self.today, 23))
        after = self.overview()
        parent = after["parent_report"]
        self.assertEqual(parent["today_summary"], {"total_minutes": 18, "interactions": 7, "learning_minutes": 3,
                                                   "privacy_blocks": 1, "posture_alerts": 1})
        self.assertEqual(after["heatmap"][-1]["focus_minutes"], 6)
        self.assertEqual(sum(h["minutes"] for h in parent["hourly_focus"]), 18)
        self.assertEqual(sum(h["focus_minutes"] for h in parent["hourly_focus"]), 6)
        self.assertEqual(after["posture_good_rate"], 50)
        self.assertEqual(after["privacy_blocks"], 1)
        self.assertEqual(after["total_interactions"], 7)
        self.assertEqual([h["hour"] for h in parent["hourly_focus"]], list(range(8, 23)))
        self.assertEqual(sum(h["count"] for h in parent["hourly_focus"]), 6)
        self.assertLessEqual(len(parent["suggestions"]), 3)
        self.assertGreaterEqual(len(parent["suggestions"]), 2)
        disk_rows = self.store._db.execute("SELECT * FROM insights_activity").fetchall()
        self.assertNotIn(secret, repr([tuple(row) for row in disk_rows]))

    def test_calendar_week_comparison_and_historical_milestones(self):
        monday = self.today - timedelta(days=self.today.weekday())
        self.engine.record_activity("kid", kind="learning", summary="", now=at(monday - timedelta(days=1)))
        self.engine.record_activity("kid", kind="chat", summary="", now=at(monday))
        oldest = self.today - timedelta(days=100)
        self.engine.record_activity("kid", kind="feed", summary="", now=at(oldest))
        result = self.overview()
        self.assertEqual(result["days_together"], 101)
        self.assertEqual(result["total_interactions"], 3)
        radar = result["radar6"]
        self.assertEqual(radar["axes"], AXES)
        self.assertEqual(radar["previous"], [1, 0, 4, 2, 0, 0])
        self.assertEqual(radar["current"], [4, 0, 1, 0, 1, 0])
        self.assertEqual(len(result["heatmap"]), 84)
        self.assertEqual(sum(cell["count"] for cell in result["heatmap"]), 2)

    def test_demo_is_repeatable_opt_in_history_never_fabricates_today(self):
        engine = InsightsEngine()
        plain = engine.build_overview()
        seeded = engine.build_overview(include_demo_history=True)
        self.assertEqual(engine.build_overview(include_demo_history=True), seeded)
        self.assertEqual(plain["days_together"], 0)
        self.assertFalse(plain["is_demo_baseline"])
        self.assertIsNone(plain["posture_good_rate"])
        self.assertTrue(seeded["is_demo_baseline"])
        self.assertEqual(seeded["demo_days"], 13)
        for field in ("days_together", "streak_days", "total_interactions", "posture_good_rate", "parent_report",
                      "how_robot_sees_owner", "education", "recent_practice"):
            self.assertEqual(seeded[field], plain[field], field)
        cells = seeded["heatmap"]
        self.assertEqual(len(cells), 84)
        for i, cell in enumerate(cells):
            day = self.today - timedelta(days=83 - i)
            self.assertEqual((cell["date"], cell["weekday"], cell["is_today"]), (day.isoformat(), day.weekday(), i == 83))
            self.assertIn(cell["level"], range(5))
        self.assertEqual(cells[-1]["count"], 0)
        self.assertEqual(sum(cell["count"] > 0 for cell in cells), 13)
        self.assertEqual(sum(cell["is_demo"] for cell in cells), 13)
        self.assertFalse(cells[-1]["is_demo"])
        self.assertFalse(any(cell["is_demo"] for cell in plain["heatmap"]))
        self.assertTrue(any(seeded["radar6"]["current"] + seeded["radar6"]["previous"]))
        self.assertEqual(seeded["parent_report"]["today_timeline"], [])
        engine.record_activity("guest", kind="feed", summary="")
        updated = engine.build_overview(include_demo_history=True)
        self.assertEqual(updated["heatmap"][:-1], cells[:-1])
        self.assertEqual(updated["streak_days"], 1)
        self.assertEqual(updated["heatmap"][-1]["count"], 1)
        self.assertEqual(engine.build_overview()["total_interactions"], 1)
        self.assertEqual(updated["total_interactions"], 1)
        engine.record_activity("guest", kind="learning", summary="", now=at(self.today - timedelta(days=2)))
        preview = engine.build_overview(include_demo_history=True)
        self.assertEqual(preview["demo_days"], 11)
        self.assertEqual([(day["count"], day["is_demo"]) for day in preview["heatmap"][-3:]],
                         [(1, False), (0, False), (1, False)])
        self.assertEqual(preview["streak_days"], 1)

    def test_portrait_favorite_emotions_and_true_earliest_memory(self):
        oldest = self.today - timedelta(days=42)
        memory = Mock()
        memory.snapshot.return_value = {"core": [{"key": "interest", "value": "青铜礼乐", "updated_at": at(oldest).timestamp()}]}
        emotion = Mock()
        emotion.snapshot.return_value = {"label": "温暖开心", "history": [{"label": "温暖开心"}] * 2, "affinity": .6}
        life = Mock()
        life.snapshot.return_value = {"affection": 78}
        engine = InsightsEngine(memory, life, emotion, self.persona)
        for item in ("楚韵编钟", "黄鹤灵伴", "chime"):
            engine.record_activity("kid", kind="persona", summary=item)
        engine.record_activity("kid", kind="posture_good", summary="")
        engine.record_activity("kid", kind="chat", summary="")
        overview = engine.build_overview("kid", "小雨")
        self.assertFalse(overview["is_demo_baseline"])
        self.assertEqual(overview["days_together"], 43)
        self.assertEqual(overview["favorite_persona"], "楚韵编钟")
        portrait = overview["how_robot_sees_owner"]
        for word in ("小雨", "青铜礼乐", "楚韵编钟", "坐", "想法"):
            self.assertIn(word, portrait["monologue"])
        self.assertIn(len(portrait["traits"]), (4, 5))
        for trait in portrait["traits"]:
            self.assertIn(trait["weight"], range(101))
        self.assertEqual(overview["emotion_stats"], dict(current_mood="温暖开心", mood_counts={"温暖开心": 2},
                                                         affinity=.6, affection=78))

    def test_sqlite_survives_restart_scopes_and_clears_activity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.db"
            store = LocalMemoryStore(path)
            try:
                engine = InsightsEngine(store)
                for user in ("a", "b"):
                    engine.record_activity(user, kind="chat", summary="")
            finally:
                store.close()
            reopened = LocalMemoryStore(path)
            try:
                engine = InsightsEngine(reopened)
                self.assertEqual(engine.build_overview("a", include_demo_history=False)["total_interactions"], 1)
                engine.clear_user("a")
                self.assertEqual(engine.build_overview("a", include_demo_history=False)["total_interactions"], 0)
                self.assertEqual(engine.build_overview("b", include_demo_history=False)["total_interactions"], 1)
            finally:
                reopened.close()

    def test_optional_components_and_identity_boundaries(self):
        broken = Mock()
        broken.snapshot.side_effect = RuntimeError("device disconnected")
        broken.current.side_effect = RuntimeError("device disconnected")
        engine = InsightsEngine(broken, broken, broken, broken)
        for method in (engine.build_overview, engine.build_memory_graph):
            for invalid in (None, "", "  "):
                with self.assertRaises(ValueError):
                    method(invalid)
        broken.snapshot.assert_not_called()
        engine.record_activity(" kid ", kind="chat", summary="")
        self.assertEqual(engine.build_overview("kid", include_demo_history=False)["total_interactions"], 1)
        self.assertEqual(engine.build_memory_graph("kid")["stats"], {"node_count": 2, "edge_count": 1})
        engine.clear_user(" kid ")
        self.assertEqual(engine.build_overview("kid", include_demo_history=False)["total_interactions"], 0)

    def test_focus_minutes_ignore_chat_feed_and_persona(self):
        stamp = at(self.today, 10)
        for kind, minutes in (("chat", 5), ("feed", 4), ("persona", 3), ("learning", 2), ("posture_good", 6)):
            self.engine.record_activity("kid", kind=kind, summary="黄鹤灵伴", minutes=minutes, now=stamp)
        overview = self.overview()
        slot = overview["parent_report"]["hourly_focus"][2]
        self.assertEqual(slot, {"hour": 10, "count": 5, "minutes": 20, "focus_minutes": 8})
        today = overview["heatmap"][-1]
        self.assertEqual((today["count"], today["minutes"], today["focus_minutes"]), (5, 20, 8))


if __name__ == "__main__":
    unittest.main()
