import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from agno.agent import Agent
from agno.models.openai.like import OpenAILike
from agno.run.agent import RunOutput
from agno.run.base import RunStatus
from openai import OpenAI

from desktopcat import ai_settings
from desktopcat.aruco_persona import get_persona
from desktopcat.embodied_agent import EmbodiedAgent
from desktopcat.mcp_hub import EmbodiedMCPHub
from desktopcat.memory_store import LocalMemoryStore


class EmbodiedAgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.env_path = Path(directory) / ".env"
        self.enterContext(patch.object(ai_settings, "ENV_PATH", self.env_path))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.memory = LocalMemoryStore()
        self.addCleanup(self.memory.close)
        self.moved = []
        self.hub = EmbodiedMCPHub(memory_store=self.memory, on_switch_persona=get_persona,
                                  on_move_joint=lambda c, a: self.moved.append((c, a)) or {"angle": a})
        self.context = dict(user_id="student", user_name="星星", persona=get_persona(0),
                            emotion={"p": 0.6, "a": 0.4, "d": 0.2, "label": "开心"})

    async def test_real_agno_registers_and_dispatches_tools(self):
        names = {"switch_persona", "move_joint", "play_expression", "remember_user_info",
                 "recall_user_memory", "apply_emotion"}
        requests = []

        def chat(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "expression1", "type": "function", "function": {
                        "name": "play_expression", "arguments": '{"expression":"excited"}'}
                }]}
            else:
                message = {"role": "assistant", "content": "看，我笑啦！"}
            return httpx.Response(200, json={
                "id": "response", "created": 1, "model": "qwen-flash", "object": "chat.completion",
                "choices": [{"index": 0, "message": message,
                             "finish_reason": "tool_calls" if len(requests) == 1 else "stop"}],
            })

        http = self.enterContext(httpx.Client(transport=httpx.MockTransport(chat)))
        sdk = OpenAI(api_key="test-only", http_client=http)
        self.env_path.write_text("QWEN_COMPAT_API_KEY=test-only\n")
        with patch.object(OpenAILike, "get_client", return_value=sdk):
            result = await EmbodiedAgent(self.hub).respond("给我笑一个", **self.context)
        self.assertEqual(result, {"blocked": False, "engine": "agno", "reply": "看，我笑啦！",
                                  "face_id": 5, "model": "qwen-flash", "tool_calls": ["robot.play_expression"]})
        self.assertEqual(len(requests), 2)
        self.assertEqual({fn["function"]["name"] for fn in requests[0]["tools"]}, names)
        self.assertEqual(requests[1]["messages"][-1]["role"], "tool")
        self.assertEqual(self.hub.traces()[0]["source"], "agno_agent")

    async def test_privacy_gate_precedes_recall_and_runner(self):
        runner = Mock(side_effect=AssertionError("guard must run first"))
        result = await EmbodiedAgent(self.hub, runner=runner).respond("13800138000", **self.context)
        self.assertTrue(result["blocked"])
        self.assertEqual((result["risk"], result["engine"], result["face_id"], result["tool_calls"]),
                         ("privacy", "safety_guard", 7, []))
        runner.assert_not_called()
        self.assertEqual([(t["source"], t["tool"]) for t in self.hub.traces()],
                         [("agno_guard", "safety.audit_input")])

    async def test_runner_uses_scoped_memory_persona_and_servo_guard(self):
        for i in range(4):
            self.memory.add_episode("student", f"学过童谣{i}")
        self.memory.add_episode("other", "隔壁班的童谣")
        self.env_path.write_text("QWEN_TEXT_MODEL=custom-fast\n")

        def runner(agent, prompt):
            self.assertIsInstance(agent, Agent)
            context = json.loads(prompt)
            self.assertEqual(len(context["本地记忆"]), 3)
            self.assertNotIn("隔壁班", prompt)
            self.assertEqual(context["情绪"]["p"], 0.6)
            self.assertEqual(context["称呼"], "星星")
            self.assertEqual(context["人设"], self.context["persona"]["prompt_hint"])
            self.assertEqual(context["场景"], "classroom")
            tools = {tool.__name__: tool for tool in agent.tools}
            self.assertEqual(tools["switch_persona"]("黄鹤")["data"]["id"], 1)
            self.assertTrue(tools["remember_user_info"]("喜欢看云", "喜好", "看云")["ok"])
            self.assertFalse(tools["remember_user_info"]("电话 13800138000")["ok"])
            self.assertTrue(tools["move_joint"](3, 85)["ok"])
            self.assertFalse(tools["move_joint"](3, 120)["ok"])
            return "黄鹤来啦，记得你喜欢看云。"

        result = await EmbodiedAgent(self.hub, runner=runner).respond("变成黄鹤吧", scene="classroom", **self.context)
        self.assertEqual((result["engine"], result["model"]), ("agno", "custom-fast"))
        self.assertEqual(result["tool_calls"], ["robot.switch_persona", "memory.remember",
                                                "memory.remember", "robot.move_joint", "robot.move_joint"])
        self.assertEqual(self.moved, [(3, 85)])
        self.assertEqual(self.memory.snapshot("student")["core"][0]["value"], "看云")
        traces = self.hub.traces()
        self.assertTrue(all(t["source"] == "agno_agent" for t in traces[:-1]))
        self.assertEqual([t["guard_check"] for t in traces[:2]], ["BLOCKED", "PASS"])

    async def test_cloud_passes_working_conversation_history_even_with_many_episodes(self):
        for i in range(6):
            self.memory.add_episode("student", f"很久以前的旧事件{i}", importance=0.8)
        self.memory.store_live_exchange("student", "我养了一只叫豆豆的小狗", "豆豆一定很可爱！")
        requests = []

        def chat(request):
            body = json.loads(request.content)
            requests.append(body)
            return httpx.Response(200, json={
                "id": "response", "created": 1, "model": "qwen-flash", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "你刚才说它叫豆豆呀！"},
                             "finish_reason": "stop"}],
            })

        http = self.enterContext(httpx.Client(transport=httpx.MockTransport(chat)))
        sdk = OpenAI(api_key="test-only", http_client=http)
        self.env_path.write_text("QWEN_COMPAT_API_KEY=test-only\n")
        with patch.object(OpenAILike, "get_client", return_value=sdk):
            result = await EmbodiedAgent(self.hub).respond("它叫什么名字？", **self.context)
        self.assertEqual(result["reply"], "你刚才说它叫豆豆呀！")
        messages = requests[0]["messages"]
        self.assertIn("星星", messages[0]["content"])
        self.assertIn("星期", messages[0]["content"])
        self.assertTrue(any(m["role"] == "user" and "豆豆" in m["content"] for m in messages[1:-1]))
        self.assertTrue(any(m["role"] == "assistant" and "豆豆" in m["content"] for m in messages[1:-1]))
        self.assertEqual(messages[-1], {"role": "user", "content": "它叫什么名字？"})

    async def test_agno_error_run_output_falls_back_and_disables_proxy_env(self):
        seen_trust_env = []

        def runner(agent, _prompt):
            seen_trust_env.append(agent.model.http_client._trust_env)
            return RunOutput(content="Connection error.", status=RunStatus.error)

        brain = EmbodiedAgent(self.hub, runner=runner)
        result = await brain.respond("点点头", **self.context)
        self.assertEqual(seen_trust_env, [False])
        self.assertEqual(result["engine"], "local_fallback")
        self.assertNotIn("Connection error", result["reply"])
        self.assertIn("robot.move_joint", result["tool_calls"])

    async def test_network_failure_routes_offline_tools(self):
        runner = Mock(side_effect=ConnectionError("offline"))
        brain = EmbodiedAgent(self.hub, runner=runner)
        for phrase, tool in (("换江豚", "robot.switch_persona"), ("换编钟", "robot.switch_persona"),
                             ("换萌猫", "robot.switch_persona"), ("记住我喜欢荷花", "memory.remember"),
                             ("还记得我吗", "memory.recall"), ("动动耳朵", "robot.move_joint"),
                             ("点点头", "robot.move_joint"), ("转头", "robot.move_joint")):
            with self.subTest(phrase=phrase):
                result = await brain.respond(phrase, **self.context)
                self.assertEqual(result["engine"], "local_fallback")
                self.assertIn(tool, result["tool_calls"])
                self.assertEqual(self.hub.traces()[0]["source"], "local_agent_fallback")
                if tool == "memory.recall":
                    self.assertIn("荷花", result["reply"])
        self.assertEqual(self.moved, [(0, 110), (1, 70), (3, 80), (2, 110)])

    async def test_no_key_preserves_offline_companion_dialogue(self):
        with patch.object(Agent, "run") as run:
            brain = EmbodiedAgent(self.hub)
            await brain.respond("猜谜语", **self.context)
            result = await brain.respond("是小猫", **self.context)
        self.assertIn("猜对啦", result["reply"])
        self.assertEqual(result["engine"], "local_fallback")
        run.assert_not_called()

    async def test_timeout_prevents_late_and_replayed_actions(self):
        release = threading.Event()
        done = threading.Event()
        late_results = []

        def slow_runner(agent, prompt):
            tools = {tool.__name__: tool for tool in agent.tools}
            tools["move_joint"](0, 110)
            release.wait(3)
            late_results.append(tools["move_joint"](3, 88))
            done.set()
            return "迟到的回复"

        brain = EmbodiedAgent(self.hub, runner=slow_runner)
        try:
            result = await brain.respond("动动耳朵", timeout_s=0.2, **self.context)
        finally:
            release.set()
        self.assertTrue(await asyncio.to_thread(done.wait, 2))
        self.assertEqual(result["engine"], "local_fallback")
        self.assertFalse(late_results[0]["ok"])
        self.assertEqual(self.moved, [(0, 110), (1, 70)])
        moves = [t["source"] for t in reversed(self.hub.traces()) if t["tool"] == "robot.move_joint"]
        self.assertEqual(moves, ["agno_agent", "local_agent_fallback"])


if __name__ == "__main__":
    unittest.main()
