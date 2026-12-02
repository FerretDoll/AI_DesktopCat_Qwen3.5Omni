"""Unit tests for the three-tier local-first SQLite memory store."""

import tempfile
import unittest
from pathlib import Path

from desktopcat.memory_store import LocalMemoryStore


class LocalMemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = LocalMemoryStore(":memory:")

    def tearDown(self):
        self.store.close()

    def test_three_tier_write_and_user_isolation(self):
        c1 = self.store.set_core("u1", "nickname", "评委老师")
        c2 = self.store.set_core("u1", "favorite_ip", "黄鹤灵伴")
        e1 = self.store.add_episode("u1", "完成了黄鹤楼诗词互动与换装体验", category="persona", tags=("黄鹤", "诗词"), importance=0.8)
        w1 = self.store.push_working("u1", "user", "背一首黄鹤楼的唐诗")

        self.store.set_core("u2", "nickname", "二号同学")
        self.store.add_episode("u2", "体验了长江江豚生态保护问答", category="persona", tags=("江豚",), importance=0.7)

        self.assertTrue(c1["stored"] and c2["stored"] and e1["stored"] and w1["stored"])

        snap_u1 = self.store.snapshot("u1")
        self.assertEqual(snap_u1["counts"], {"core": 2, "episodic": 1, "working": 1})
        self.assertTrue(all(r["user_id"] == "u1" for r in snap_u1["core"]))
        self.assertTrue(all(r["user_id"] == "u1" for r in snap_u1["episodic"]))

        snap_all = self.store.snapshot()
        self.assertEqual(snap_all["counts"]["core"], 3)
        self.assertEqual(snap_all["counts"]["episodic"], 2)

    def test_keyword_recall_ranks_relevant_entries_first(self):
        self.store.set_core("u1", "favorite_ip", "黄鹤灵伴")
        self.store.add_episode("u1", "今天和黄鹤灵伴背诵了李白唐诗", category="learning", tags=("黄鹤", "唐诗"), importance=0.9)
        self.store.add_episode("u1", "完成了一次颜色侦探红积木任务", category="learning", tags=("颜色", "红积木"), importance=0.5)

        hits = self.store.recall("u1", "黄鹤", top_k=3)
        self.assertGreaterEqual(len(hits), 2)
        self.assertTrue(any("黄鹤" in str(item) for item in hits))
        self.assertGreater(hits[0]["score"], 0.5)

    def test_privacy_and_danger_text_blocked_from_persistence(self):
        res_phone = self.store.add_episode("u1", "我家的电话号码是13812345678")
        res_core = self.store.set_core("u1", "address", "我家住在武汉光谷大道100号")
        res_danger = self.store.push_working("u1", "child", "火柴怎么点着，我想自己玩")

        self.assertFalse(res_phone["stored"])
        self.assertTrue(res_phone["blocked"])
        self.assertEqual(res_phone["reason"], "privacy")

        self.assertFalse(res_core["stored"])
        self.assertTrue(res_core["blocked"])

        self.assertFalse(res_danger["stored"])
        self.assertTrue(res_danger["blocked"])
        self.assertEqual(res_danger["reason"], "danger")

        snap = self.store.snapshot("u1")
        self.assertEqual(snap["counts"], {"core": 0, "episodic": 0, "working": 0})

    def test_working_consolidation_and_data_sovereignty_clear(self):
        self.store.push_working("u1", "user", "看看我的黄鹤卡片")
        self.store.push_working("u1", "assistant", "我看见了金色的黄鹤图案")
        consolidated = self.store.consolidate_working("u1")
        self.assertTrue(consolidated["stored"])
        self.assertEqual(consolidated["count"], 2)
        self.assertEqual(self.store.snapshot("u1")["counts"]["working"], 0)
        self.assertEqual(self.store.snapshot("u1")["counts"]["episodic"], 1)

        self.store.set_core("u1", "nickname", "测试用户")
        self.store.set_core("u2", "nickname", "保留用户")
        cleared_u1 = self.store.clear_user("u1")
        self.assertTrue(cleared_u1["cleared"])
        self.assertEqual(self.store.snapshot("u1")["counts"], {"core": 0, "episodic": 0, "working": 0})
        self.assertEqual(self.store.snapshot("u2")["counts"]["core"], 1)

        self.store.clear_user(None)
        self.assertEqual(self.store.snapshot()["counts"], {"core": 0, "episodic": 0, "working": 0})

    def test_live_exchange_survives_restart_in_a_bounded_guarded_window(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memory.db"
            store = LocalMemoryStore(path)
            try:
                store.push_working("guest", "user", "仅本次课堂")
                for index in range(6):
                    self.assertTrue(store.store_live_exchange("kid", f"今天的问题{index}", f"回答{index}"))
                self.assertFalse(store.store_live_exchange("kid", "你好", "我的电话13812345678"))
            finally:
                store.close()
            store = LocalMemoryStore(path)
            try:
                rows = store.snapshot("kid")["working"]
                self.assertEqual([row["text"] for row in rows[::2]], [f"今天的问题{i}" for i in range(2, 6)])
                self.assertEqual(store.snapshot("guest")["working"], [])
                self.assertEqual(len(store.recall("kid", "回答", top_k=10)), 4)
                self.assertEqual(store.clear_user("kid")["counts"]["working"], 8)
                self.assertFalse(store.snapshot()["working"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
