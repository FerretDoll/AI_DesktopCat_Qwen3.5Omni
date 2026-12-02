"""Unit tests for the Embodied-MCP JSON-RPC 2.0 hub and safety guards."""

import unittest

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
        self.assertEqual(len(tools), 9)
        names = {t["name"] for t in tools}
        self.assertTrue({"robot.move_joint", "robot.switch_persona", "memory.remember", "memory.recall", "safety.audit_input"}.issubset(names))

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
