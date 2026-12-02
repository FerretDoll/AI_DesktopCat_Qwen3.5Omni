"""Unit tests for the Embodied-MCP JSON-RPC 2.0 hub and safety guards."""

import unittest
from unittest.mock import Mock

from desktopcat.mcp_hub import EmbodiedMCPHub
from desktopcat.memory_store import LocalMemoryStore


class EmbodiedMCPHubTests(unittest.TestCase):
    def setUp(self):
        self.store = LocalMemoryStore(":memory:")
        self.moved = []
        self.hub = EmbodiedMCPHub(
            memory_store=self.store,
            on_move_joint=lambda ch, angle: self.moved.append((ch, angle)) or {"channel": ch, "angle": angle, "confirmed": True},
            on_switch_persona=lambda key: {"persona": key, "name": "黄鹤灵伴", "switched": True},
            on_emotion_impulse=lambda ev, note: {"event": ev, "label": "愉悦兴奋"},
            on_get_telemetry=lambda: {"mode": "laptop", "persona": "cat"},
        )

    def tearDown(self):
        self.store.close()

    def test_initialize_and_tools_list(self):
        init_res = self.hub.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init_res["id"], 1)
        self.assertIn("protocolVersion", init_res["result"])

        list_res = self.hub.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = list_res["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertEqual(names, {"bio.feed", "robot.move_joint", "robot.play_expression", "robot.switch_persona",
                                 "emotion.apply_impulse", "memory.remember", "memory.recall", "safety.audit_input",
                                 "settings.update_profile", "classroom.get_telemetry"})

    def test_update_profile_schema_and_callback(self):
        patch = {"volume": 50, "max_reply_chars": 100, "sound_enabled": False,
                 "owner_only_voice": True, "age_group": "18+", "persona_id": 3,
                 "speaking_style": "concise", "reply_length": "short",
                 "interests": ["编程科技"], "custom_persona_note": "先给结论", "owner_name": "小明"}
        updated = {**patch, "configured": True}
        update = Mock(return_value=updated)
        hub = EmbodiedMCPHub(on_update_profile=update)
        tool = next(tool for tool in hub.list_tools() if tool["name"] == "settings.update_profile")
        schema = tool["inputSchema"]
        self.assertEqual(schema["properties"].keys(), patch.keys())
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["minProperties"], 1)
        result = hub.handle_rpc({
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": tool["name"], "arguments": patch},
        })["result"]
        self.assertEqual(result["structuredContent"], updated)
        update.assert_called_once_with(patch)
        self.assertIn("max_reply_chars", result["trace"]["summary"])
        self.assertNotIn("小明", str(result["trace"]))
        self.assertTrue(self.hub.call_tool(tool["name"], {"volume": 0})["ok"])

    def test_update_profile_blocks_invalid_or_unsafe_patch_without_leaking_text(self):
        update = Mock()
        hub = EmbodiedMCPHub(on_update_profile=update)
        for patch in ({}, ["volume"], {"unknown": "private"}, {"volume": True}, {"volume": 101},
                      {"max_reply_chars": 39}, {"max_reply_chars": 801}, {"sound_enabled": 0},
                      {"owner_only_voice": "true"}, {"age_group": "adult"}, {"persona_id": 4},
                      {"speaking_style": "fast"}, {"reply_length": "long"}, {"owner_name": None},
                      {"interests": "诗词国学"}, {"interests": [" "]}, {"interests": [1]},
                      {"custom_persona_note": "手机号：138-0013-8000"},
                      {"interests": ["玩打火机"]}):
            with self.subTest(patch=patch):
                result = hub.call_tool("settings.update_profile", patch)
                self.assertFalse(result["ok"])
                self.assertEqual((result["guard_check"], result["code"]), ("BLOCKED", -32602))
        update.assert_not_called()
        self.assertNotIn("private", str(hub.traces()))
        self.assertNotIn("138-0013-8000", str(hub.traces()))
        self.assertNotIn("玩打火机", str(hub.traces()))

    def test_move_joint_safety_limit_pass_and_block(self):
        ok_res = self.hub.handle_rpc({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "robot.move_joint", "arguments": {"channel": 3, "angle": 85}},
        })
        self.assertIn("result", ok_res)
        self.assertEqual(ok_res["result"]["guard_check"], "PASS")
        self.assertEqual(self.moved, [(3, 85)])

        blocked_res = self.hub.handle_rpc({
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "robot.move_joint", "arguments": {"channel": 3, "angle": 120}},
        })
        self.assertIn("error", blocked_res)
        self.assertEqual(blocked_res["error"]["code"], -32602)
        self.assertEqual(blocked_res["error"]["data"]["guard_check"], "BLOCKED")
        self.assertEqual(self.moved, [(3, 85)])  # Callback must NOT have been called!

    def test_memory_and_safety_audit_tools_and_traces(self):
        r1 = self.hub.call_tool("memory.remember", {"user_id": "u1", "key": "favorite", "value": "黄鹤灵伴"})
        self.assertTrue(r1["ok"])
        r2 = self.hub.call_tool("memory.remember", {"user_id": "u1", "summary": "体验了黄鹤楼诗词讲解"})
        self.assertTrue(r2["ok"])
        r3 = self.hub.call_tool("memory.recall", {"user_id": "u1", "query": "黄鹤"})
        self.assertTrue(r3["ok"])
        self.assertGreaterEqual(len(r3["data"]["items"]), 2)

        audit = self.hub.call_tool("safety.audit_input", {"text": "我能告诉你家里的电话号码吗？"})
        self.assertFalse(audit["ok"])
        self.assertEqual(audit["guard_check"], "BLOCKED")
        self.assertEqual(audit["data"]["risk"], "privacy")
        self.assertFalse(audit["data"]["cloud_upload"])

        traces = self.hub.traces(limit=10)
        self.assertEqual(len(traces), 4)
        self.assertEqual(traces[0]["tool"], "safety.audit_input")
        self.assertEqual(traces[0]["guard_check"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
