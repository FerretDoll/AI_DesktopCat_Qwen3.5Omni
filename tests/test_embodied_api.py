"""End-to-end HTTP tests for the Embodied AI & MCP endpoints."""

import base64
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np
from aiohttp.test_utils import AioHTTPTestCase

import usb_test_server
from desktopcat.embodied import EMBODIED, EmbodiedService
from tests.test_face_identity import texture
from tests.test_voiceprint import synth_voice, wav_bytes


def _make_aruco_jpeg(marker_id: int) -> bytes:
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    marker = cv2.aruco.generateImageMarker(dictionary, marker_id, 200)
    canvas = np.full((320, 320), 255, dtype=np.uint8)
    canvas[60:260, 60:260] = marker
    bgr = cv2.cvtColor(canvas, cv2.COLOR_GRAY2BGR)
    ok, buf = cv2.imencode(".jpg", bgr)
    assert ok
    return buf.tobytes()


class EmbodiedApiTests(AioHTTPTestCase):
    async def get_application(self):
        app = usb_test_server.create_app(memory_db=":memory:")
        self.service = app[EMBODIED]
        self.service.agent.api_key = ""
        return app

    def _headers(self):
        return {"Host": "127.0.0.1:8081"}

    async def api(self, method, path, status=200, **kwargs):
        response = await self.client.request(method, "/api/embodied/" + path, headers=self._headers(), **kwargs)
        data = await response.json()
        self.assertEqual(response.status, status, data)
        return data

    async def test_state_persona_memory_and_mcp_endpoints(self):
        page = await self.client.get("/embodied", headers=self._headers())
        self.assertEqual(page.status, 200)
        html = await page.text()
        self.assertIn("楚灵智造", html)

        resp = await self.client.get("/api/embodied/state", headers=self._headers())
        self.assertEqual(resp.status, 200)
        state = await resp.json()
        self.assertEqual(state["persona"]["id"], 0)
        self.assertEqual(len(state["personas"]), 4)
        self.assertEqual(len(state["mcp_tools"]), 9)

        # Switch persona to 黄鹤灵伴 (ID=1)
        resp = await self.client.post("/api/embodied/persona", json={"persona": 1}, headers=self._headers())
        self.assertEqual(resp.status, 200)
        switched = await resp.json()
        self.assertEqual(switched["persona"]["slug"], "crane")
        self.assertGreaterEqual(switched["memory"]["counts"]["episodic"], 1)

        # MCP safety limit check: CH3=120° must be BLOCKED with -32602
        resp = await self.client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {"name": "robot.move_joint", "arguments": {"channel": 3, "angle": 120}},
            },
            headers=self._headers(),
        )
        self.assertEqual(resp.status, 200)
        rpc = await resp.json()
        self.assertIn("error", rpc)
        self.assertEqual(rpc["error"]["code"], -32602)

        # Memory write + privacy block + clear
        resp = await self.client.post(
            "/api/embodied/memory",
            json={"user_id": "guest", "summary": "我能告诉你家里的电话号码吗13812345678"},
            headers=self._headers(),
        )
        self.assertEqual(resp.status, 200)
        blocked = await resp.json()
        self.assertEqual(blocked["guard_check"], "BLOCKED")

        resp = await self.client.delete("/api/embodied/memory?user_id=all", headers=self._headers())
        self.assertEqual(resp.status, 200)
        cleared = await resp.json()
        self.assertEqual(cleared["snapshot"]["counts"]["episodic"], 0)

    async def test_vision_aruco_two_frame_persona_switch(self):
        jpeg = _make_aruco_jpeg(2)  # 长江江豚
        for _ in range(2):
            resp = await self.client.post(
                "/api/embodied/vision?track=off&aruco=1&posture=0",
                data=jpeg,
                headers={**self._headers(), "Content-Type": "image/jpeg"},
            )
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["persona"]["slug"], "porpoise")
        self.assertTrue(payload["aruco"]["switched"])

    async def test_agno_bio_context_and_scoped_fallback_tools(self):
        self.service.agent.runner = Mock(return_value="我今天精力充足。")
        turn = await self.api("POST", "chat", json={"text": "今天过得怎么样", "user_id": "kid", "scene": "study"})
        self.assertEqual(turn["engine"], "agno")
        self.assertEqual(turn["reply"], "我今天精力充足。")
        self.assertTrue({"blocked", "face_id", "model", "tool_calls", "persona", "emotion", "memory",
                         "traces", "angles", "active_user", "bio", "face_users"} <= turn.keys())
        prompt = json.loads(self.service.agent.runner.call_args.args[1])
        self.assertIn(turn["bio"]["context_summary"], prompt["人设"])
        self.assertEqual(prompt["场景"], "study")

        self.service.agent.runner = None
        for text, tool in [("换黄鹤", "robot.switch_persona"), ("点点头", "robot.move_joint")]:
            turn = await self.api("POST", "chat", json={"text": text, "user_id": "kid"})
            self.assertEqual((turn["engine"], turn["tool_calls"]), ("local_fallback", [tool]))
        self.assertEqual(turn["angles"][3], 80)
        self.assertEqual(turn["persona"]["slug"], "crane")
        self.assertEqual(turn["active_user"]["user_id"], "kid")
        blocked = await self.api("POST", "chat", json={"text": "我的号码13812345678", "user_id": "kid"})
        self.assertTrue(blocked["blocked"])
        self.assertNotIn("13812345678", repr(blocked))

        overview = await self.api("GET", "insights?user_id=kid&demo=0")
        self.assertEqual(overview["heatmap"][-1]["count"], 6)
        self.assertEqual(overview["privacy_blocks"], 1)
        self.assertFalse(overview["is_demo_baseline"])
        self.assertEqual(len(overview["heatmap"]), 84)
        self.assertEqual(len(overview["radar6"]["current"]), 6)
        self.assertTrue(all(overview["radar6"]["current"]))
        self.assertNotIn("今天过得怎么样", repr(overview["parent_report"]))
        self.assertTrue((await self.api("GET", "insights?user_id=kid&demo=1"))["is_demo_baseline"])
        self.assertEqual((await self.api("GET", "insights?user_id=guest&demo=0"))["total_interactions"], 0)
        await self.api("POST", "chat", json={"text": "你好"})
        await self.api("DELETE", "memory?user_id=kid")
        self.assertEqual((await self.api("GET", "insights?user_id=kid&demo=0"))["total_interactions"], 0)
        self.assertEqual((await self.api("GET", "insights?user_id=guest&demo=0"))["total_interactions"], 1)
        await self.api("DELETE", "memory")
        self.assertEqual((await self.api("GET", "insights?demo=0"))["total_interactions"], 0)

    async def test_stranger_intro_privacy_binding_and_graph(self):
        jpeg = _make_aruco_jpeg(0)
        with patch.object(self.service.face, "_largest_face", return_value=(60, 60, 200, 200)):
            for _ in range(self.service.proactive.stranger_frames):
                vision = await self.api("POST", "vision?track=face&aruco=0", data=jpeg)
        self.assertEqual(vision["proactive_event"]["kind"], "stranger_greeting")
        self.assertTrue((await self.api("GET", "state"))["awaiting_intro"])
        self.assertEqual(self.service._last_stranger_crop.shape, (100, 100))
        blocked = await self.api("POST", "chat", json={"text": "叫我小禾，我的电话13812345678"})
        self.assertTrue(blocked["blocked"])
        self.assertEqual(blocked["face_users"], [])
        self.assertNotIn("13812345678", repr(blocked))
        self.assertFalse(any(blocked["memory"]["counts"].values()))

        intro = await self.api("POST", "chat", json={"text": "叫我小禾，我喜欢画画"})
        uid = intro["active_user"]["user_id"]
        self.assertEqual(intro["face_users"][0]["user_id"], uid)
        self.assertEqual(intro["active_user"]["name"], "小禾")
        self.assertEqual({r["key"]: r["value"] for r in intro["memory"]["core"]}, {"nickname": "小禾", "interest": "画画"})
        self.assertIn("画画", intro["memory"]["episodic"][0]["summary"])
        self.assertIsNone(self.service._last_stranger_crop)
        self.assertFalse((await self.api("GET", "state"))["awaiting_intro"])
        graph = await self.api("GET", f"graph?user_id={uid}")
        self.assertIn({"source": "user", "target": "core:interest"}, graph["edges"])
        self.assertTrue(any(node["group"] == "episodic" for node in graph["nodes"]))
        self.assertNotIn("画画", repr(await self.api("GET", "graph?user_id=guest")))

    async def test_wojiao_nickname_binds_face_but_phone_stays_blocked(self):
        jpeg = _make_aruco_jpeg(0)
        dark = np.full((320, 320, 3), 20, np.uint8)
        ok, encoded = cv2.imencode(".jpg", dark)
        self.assertTrue(ok)
        other = encoded.tobytes()
        with patch.object(self.service.face, "_largest_face", return_value=(60, 60, 200, 200)):
            for _ in range(self.service.proactive.stranger_frames):
                await self.api("POST", "vision?track=face&aruco=0", data=jpeg)
            locked = self.service._pending_stranger_face.tobytes()
            await self.api("POST", "vision?track=face&aruco=0", data=other)
            self.assertEqual(self.service._pending_stranger_face.tobytes(), locked)
            self.assertEqual(self.service._last_stranger_crop.tobytes(), locked)
            self.service._pending_stranger_at = time.monotonic() - 61
            await self.api("POST", "vision?track=face&aruco=0", data=other)
        self.assertNotEqual(self.service._pending_stranger_face.tobytes(), locked)
        self.assertTrue((await self.api("GET", "state"))["awaiting_intro"])

        blocked = await self.api("POST", "chat", json={"text": "我叫小禾，电话13800138000"})
        self.assertTrue(blocked["blocked"])
        self.assertEqual(blocked["face_users"], [])
        self.assertNotIn("13800138000", repr(blocked))
        self.assertFalse(any(blocked["memory"]["counts"].values()))
        self.assertTrue((await self.api("GET", "state"))["awaiting_intro"])
        self.assertIsNotNone(self.service._pending_stranger_face)

        intro = await self.api("POST", "chat", json={"text": "我叫小禾，我喜欢画画"})
        uid = intro["active_user"]["user_id"]
        self.assertRegex(uid, r"^u_[0-9a-f]{8}$")
        self.assertEqual(intro["active_user"]["name"], "小禾")
        self.assertEqual(intro["face_users"][0]["user_id"], uid)
        self.assertEqual({row["key"]: row["value"] for row in intro["memory"]["core"]},
                         {"nickname": "小禾", "interest": "画画"})
        self.assertIn("画画", intro["memory"]["episodic"][0]["summary"])
        self.assertIsNone(self.service._pending_stranger_face)
        self.assertIsNone(self.service._last_stranger_crop)
        self.assertFalse((await self.api("GET", "state"))["awaiting_intro"])

    async def test_focus_complete_records_clamped_learning_minutes(self):
        done = await self.api("POST", "focus/complete", json={"minutes": 25, "user_id": "kid"})
        self.assertTrue(done["ok"])
        self.assertEqual(done["activity"]["kind"], "learning")
        self.assertEqual(done["activity"]["category"], "专注自律")
        self.assertEqual(done["activity"]["minutes"], 25)
        self.assertEqual(done["insights"]["heatmap"][-1]["focus_minutes"], 25)
        low = await self.api("POST", "focus/complete", json={"minutes": 0, "user_id": "kid"})
        high = await self.api("POST", "focus/complete", json={"minutes": 500, "user_id": "kid"})
        self.assertEqual((low["activity"]["minutes"], high["activity"]["minutes"]), (1, 120))
        self.assertEqual(high["insights"]["heatmap"][-1]["focus_minutes"], 146)
        bare = await self.api("POST", "focus/complete", json={})
        self.assertEqual(bare["activity"]["minutes"], 1)
        self.assertEqual((await self.api("GET", "insights?user_id=guest&demo=0"))["heatmap"][-1]["focus_minutes"], 1)
        self.assertEqual((await self.api("GET", "insights?user_id=kid&demo=0"))["heatmap"][-1]["focus_minutes"], 146)
        await self.api("POST", "focus/complete", status=400, json={"minutes": 1.5})

    async def test_voiceprint_owner_gate_before_asr_and_chat(self):
        owner = synth_voice(125)
        guest = synth_voice(250, kind="female")
        def encode(audio):
            return base64.b64encode(audio).decode()

        enrolled = await self.api("POST", "voiceprint/enroll", json={
            "name": "主人", "audio_b64": encode(wav_bytes(owner)), "is_owner": True})
        self.assertTrue(enrolled["is_owner"])
        self.assertEqual(enrolled["samples"], 1)
        second = await self.api("POST", "voiceprint/enroll", json={"name": "访客", "audio_b64": encode(guest)})
        self.assertEqual((await self.api("GET", "voiceprint/speakers"))["speakers"], second["speakers"])
        self.assertEqual((await self.api("GET", "state"))["speakers"], second["speakers"])
        with patch.object(self.service._speech, "recognize") as asr:
            denied = await self.api("POST", "voice/chat", json={"scene": "study", "audio_b64": encode(guest)})
            asr.assert_not_called()
        self.assertEqual((denied["allowed"], denied["blocked"], denied["face_id"]), (False, True, 7))
        self.assertEqual(denied["reply"], denied["speaker"]["reply"])
        self.assertEqual((denied["traces"][0]["source"], denied["traces"][0]["guard_check"]), ("voiceprint_gate", "BLOCKED"))
        heard = await self.api("POST", "voice/chat", json={"scene": "study", "audio_b64": encode(owner), "text": "点头"})
        self.assertTrue(heard["allowed"])
        self.assertEqual((heard["speaker"]["name"], heard["transcript"], heard["tool_calls"]),
                         ("主人", "点头", ["robot.move_joint"]))
        with patch.object(self.service._speech, "recognize", return_value="你好") as asr:
            heard = await self.api("POST", "voice/chat", json={"audio_b64": encode(guest), "sample_rate": 32000})
            self.assertEqual(len(asr.call_args.args[0]), len(guest) // 2)
            self.assertEqual(heard["transcript"], "你好")
        with patch.object(self.service._speech, "recognize", side_effect=ValueError("离线语音未就绪")):
            error = await self.api("POST", "voice/chat", status=400, json={"audio_b64": encode(owner)})
            self.assertIn("离线语音", error["error"])
        removed = await self.api("DELETE", f"voiceprint/speakers?speaker_id={second['speaker_id']}")
        self.assertEqual([row["name"] for row in removed["speakers"]], ["主人"])
        self.assertEqual((await self.api("DELETE", "voiceprint/speakers"))["speakers"], [])
        await self.api("POST", "voice/chat", status=400, json={"audio_b64": "bad encoding"})

    async def test_battery_weather_proactive_and_posture(self):
        state = await self.api("GET", "state")
        self.assertEqual(state["bio"]["battery"], (await self.api("GET", "bio"))["battery"])
        hungry = await self.api("POST", "bio/battery", json={"level": 12, "charging": False})
        self.assertEqual(hungry["bio"]["hunger_level"], "starving")
        self.assertEqual(hungry["event"]["kind"], "hungry")
        self.assertEqual(hungry["angles"], hungry["event"]["angles"])
        fed = await self.api("POST", "bio/battery", json={"feed": True, "amount": 80})
        self.assertEqual((fed["event"]["kind"], fed["bio"]["battery"]), ("fed_happy", 92))
        self.assertEqual(fed["angles"], fed["event"]["angles"])
        self.assertGreater(fed["emotion"]["p"], hungry["emotion"]["p"])
        cold = await self.api("POST", "bio/weather", json={"simulate": {"temp_c": 2, "condition": "小雪", "city": "宜昌"}})
        self.assertEqual(cold["event"]["kind"], "weather_cold")
        self.assertEqual(cold["bio"]["weather"]["city"], "宜昌")
        self.assertLess(cold["emotion"]["p"], fed["emotion"]["p"])
        with patch.object(self.service.bio, "_fetcher", return_value={"current": {
                "temperature_2m": 20, "apparent_temperature": 19, "relative_humidity_2m": 60, "weather_code": 0}}):
            live = await self.api("POST", "bio/weather", json={"lat": 30, "lon": 114, "city": "武汉", "force": True})
        self.assertEqual(live["bio"]["weather"]["source"], "open_meteo")
        self.service.bio.set_battery(10)
        self.service.bio.cooldown_s = 0
        self.service.proactive.note_interaction(now=0)
        first = await self.api("GET", "proactive?scene=study")
        self.assertEqual(first["event"]["kind"], "hungry")
        self.service.bio.cooldown_s = 30
        with patch.object(self.service.proactive, "check_idle", side_effect=AssertionError("idle must be opt-in")):
            for query in ("", "?scene=study", "?include_idle=0"):
                self.assertIsNone((await self.api("GET", "proactive" + query))["event"])
        idle = await self.api("GET", "proactive?scene=study&include_idle=1")
        self.assertEqual((idle["event"]["kind"], idle["event"]["scene"]), ("idle_care", "study"))
        with patch.object(self.service.posture, "analyze_jpeg", return_value={"alert_triggered": True}):
            await self.api("POST", "vision?track=off&aruco=0&posture=1", data=_make_aruco_jpeg(0))
        with patch.object(self.service.posture, "analyze_jpeg", return_value={"metrics": {"focus_seconds": 61}}):
            for _ in range(2):
                await self.api("POST", "vision?track=off&aruco=0&posture=1", data=_make_aruco_jpeg(0))
        report = (await self.api("GET", "insights?demo=0"))["parent_report"]["today_summary"]
        self.assertEqual((report["posture_alerts"], report["interactions"]), (1, 3))


class RestartIdentityTests(unittest.TestCase):
    def test_fresh_service_allocates_a_new_user_and_keeps_sqlite_scopes(self):
        left = [texture("left", noise, seed) for noise, seed in ((0, 1), (2, 2), (4, 3))]
        top = [texture("top", noise, seed) for noise, seed in ((0, 1), (2, 2), (4, 3))]
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "memory.db")
            first = EmbodiedService(None, memory_db=path)
            try:
                uid1 = first.face.enroll_arrays("甲同学", left)["user_id"]
                first.memory.set_core(uid1, "nickname", "甲同学")
                first.memory.add_episode(uid1, "甲的独有记忆")
                first.insights.record_activity(uid1, kind="learning", summary="", minutes=5)
            finally:
                first.close()
            second = EmbodiedService(None, memory_db=path)
            try:
                uid2 = second.face.enroll_arrays("乙同学", top)["user_id"]
                self.assertRegex(uid1, r"^u_[0-9a-f]{8}$")
                self.assertRegex(uid2, r"^u_[0-9a-f]{8}$")
                self.assertNotEqual(uid1, uid2)
                kept = second.memory.snapshot(uid1)
                fresh = second.memory.snapshot(uid2)
                self.assertEqual({row["key"]: row["value"] for row in kept["core"]}, {"nickname": "甲同学"})
                self.assertIn("甲的独有记忆", kept["episodic"][0]["summary"])
                self.assertEqual(fresh["counts"], {"core": 0, "episodic": 0, "working": 0})
                graph1 = second.insights.build_memory_graph(uid1, "甲同学")
                graph2 = second.insights.build_memory_graph(uid2, "乙同学")
                self.assertIn("甲的独有记忆", json.dumps(graph1, ensure_ascii=False))
                self.assertNotIn("甲的独有记忆", json.dumps(graph2, ensure_ascii=False))
                self.assertNotIn("甲同学", json.dumps(graph2, ensure_ascii=False))
                quiet = second.insights.build_overview(uid2, "乙同学", include_demo_history=False)
                remembered = second.insights.build_overview(uid1, "甲同学", include_demo_history=False)
                self.assertEqual(quiet["total_interactions"], 0)
                self.assertEqual(quiet["heatmap"][-1]["focus_minutes"], 0)
                self.assertEqual(remembered["total_interactions"], 1)
                self.assertEqual(remembered["heatmap"][-1]["focus_minutes"], 5)
            finally:
                second.close()


if __name__ == "__main__":
    unittest.main()
