"""End-to-end HTTP tests for the Embodied AI & MCP endpoints."""

import asyncio
import base64
import json
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import cv2
import numpy as np
from aiohttp.test_utils import AioHTTPTestCase

import usb_test_server
from desktopcat.embodied import EMBODIED, EmbodiedService, _decode_jpeg
from tests.test_face_identity import jpeg_of, texture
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
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.db_path = str(Path(tmp) / "memory.db")
        app = usb_test_server.create_app(memory_db=self.db_path)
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

    async def test_custom_words_do_not_mask_takeover_in_text_or_single_utterance(self):
        parent = self.service.parent
        audio = {"audio_b64": base64.b64encode(wav_bytes(synth_voice(125))).decode()}
        async def check(path, body):
            response = await self.api('POST', path, json=body)
            self.assertEqual((response['blocked'], response['risk']), (True, 'adult'))
            self.assertNotIn(body['text'], repr(response))
            self.assertFalse(response.get('transcript'))
            self.assertTrue(parent.status()['locked'])
            self.assertEqual(self.service.memory.snapshot('guest')['working'], [])
        with patch.object(parent, 'legacy_pin', '012345'):
            parent.change({'action': 'save', 'pin': '012345', 'daily_minutes': 0, 'words': ['积木']})
            custom = await self.api('POST', 'chat', json={'text': '我看到了积木'})
            self.assertEqual(custom['risk'], 'custom')
            self.assertFalse(parent.status()['locked'])
            text = '有人因为积木欺负我。'
            await check('chat', {'text': text})
            parent.change({'action': 'unlock', 'pin': '012345'})
            await check('voice/chat', {'text': text, **audio})

    async def test_profile_routes_validate_and_persist_persona_and_preferences(self):
        initial = await self.api("GET", "profile")
        self.assertEqual(set(initial), {"profile", "persona", "active_user", "face_users", "speakers", "memory"})
        self.assertEqual(initial["profile"]["options"]["volume"]["max"], 100)
        self.assertEqual((initial["active_user"]["user_id"], initial["active_user"]["name"]), ("guest", "访客"))
        changes = {"configured": True, "persona_id": 1, "age_group": "3-5", "volume": 35}
        posted = await self.api("POST", "profile", json=changes)
        self.assertEqual(posted["persona"]["id"], 1)
        for key, value in changes.items():
            self.assertEqual(posted["profile"][key], value)
        patched = await self.api("PATCH", "profile", json={"persona_id": 2, "age_group": "18+", "owner_only_voice": False})
        self.assertEqual((patched["persona"]["id"], patched["profile"]["age_group"], patched["profile"]["volume"]),
                         (2, "18+", 35))
        self.assertIs(patched["profile"]["owner_only_voice"], False)
        for invalid in ({"volume": True}, {"max_reply_chars": 801}, {"persona_id": 4}, {"age_group": []},
                        {"owner_only_voice": 1}, {"configured": "yes"}, {"unexpected": 1},
                        {"custom_persona_note": "手机号是13812345678"}):
            with self.subTest(invalid=invalid):
                await self.api("PATCH", "profile", json={"volume": 42, **invalid}, status=400)
        self.assertEqual(await self.api("GET", "profile"), patched)
        state = await self.api("GET", "state")
        self.assertEqual({key: state[key] for key in patched}, patched)
        restarted = EmbodiedService(None, memory_db=self.db_path)
        try:
            self.assertEqual(restarted.state_snapshot()["profile"], patched["profile"])
            self.assertEqual(restarted.state_snapshot()["persona"], patched["persona"])
        finally:
            restarted.close()

    async def test_owner_name_sync_enrollment_promotion_settings_and_reset(self):
        audio = {"audio_b64": base64.b64encode(wav_bytes(synth_voice(125))).decode()}
        picture = base64.b64encode(jpeg_of(texture("left"))).decode()
        other_picture = base64.b64encode(jpeg_of(texture("top"))).decode()

        async def assert_synced(response, name, uid, *, face=True):
            self.assertEqual(response["profile"]["owner_name"], name)
            self.assertEqual((response["active_user"]["user_id"], response["active_user"]["name"]), (uid, name))
            self.assertEqual(response["active_user"]["role"], "owner")
            if face:
                self.assertEqual(next(user["name"] for user in response["face_users"] if user["user_id"] == uid), name)
            self.assertEqual(next(speaker["name"] for speaker in response["speakers"] if speaker["is_owner"]), name)
            self.assertIn(("nickname", name), [(row["key"], row["value"]) for row in response["memory"]["core"]])
            self.assertIn(name, (await self.api("GET", "insights?demo=0"))["how_robot_sees_owner"]["monologue"])
            graph = await self.api("GET", "graph")
            labels = {node["id"]: node["label"] for node in graph["nodes"]}
            self.assertEqual((labels["user"], labels["core:nickname"]), (name, name))

        voice = await self.api("POST", "voiceprint/enroll", json={"name": "小禾", "role": "owner", **audio})
        voice_uid = self.service.voiceprint.profile_id(voice["speaker_id"])
        await assert_synced(voice, "小禾", voice_uid, face=False)

        with patch.object(self.service.face, "_largest_face", return_value=(0, 0, 100, 100)):
            face = await self.api("POST", "face/enroll", json={"name": "小林", "role": "family", "images": [picture]})
            await self.api("POST", "face/enroll", json={"name": "小雨", "role": "family", "images": [other_picture]})
            uid = face["user_id"]
            promoted = await self.api("PATCH", "face/users", json={"user_id": uid, "role": "owner"})
            await assert_synced(promoted, "小林", uid)
            face = await self.api("POST", "face/enroll", json={"name": "小宁", "role": "owner", "images": [picture]})
        await assert_synced(face, "小宁", uid)
        voice = await self.api("POST", "voiceprint/enroll", json={"name": "小竹", "role": "owner", **audio})
        await assert_synced(voice, "小竹", uid)
        patched = await self.api("PATCH", "profile", json={"owner_name": "小秋"})
        await assert_synced(patched, "小秋", uid)
        replied = await self.api("POST", "voice/chat", json={"text": "把主人名字改成小松", **audio})
        self.assertIn("settings.update_profile", replied["tool_calls"])
        self.assertEqual(replied["speaker"]["name"], "小松")
        self.assertEqual(replied["active_user"]["name"], "小松")
        self.assertEqual(replied["profile"]["owner_name"], "小松")
        await assert_synced(await self.api("GET", "profile"), "小松", uid)

        restarted = EmbodiedService(None, memory_db=self.db_path)
        try:
            self.assertEqual(restarted._profile_context(), await self.api("GET", "profile"))
            self.assertEqual(restarted._chat_identity(), ("guest", "访客", "guest"))
            self.assertEqual(restarted._user(voice_uid), (voice_uid, "小松"))
        finally:
            restarted.close()

        cleared = await self.api("DELETE", "memory")
        self.assertEqual(cleared["snapshot"]["counts"], {"core": 0, "episodic": 0, "working": 0})
        saved = await self.api("GET", "profile")
        self.assertEqual(saved["profile"]["owner_name"], "小松")
        self.assertTrue(saved["face_users"] and saved["speakers"])
        cleared = await self.api("DELETE", "memory?scope=all")
        self.assertEqual((cleared["active_user"]["user_id"], cleared["active_user"]["name"]), ("guest", "访客"))
        self.assertEqual((cleared["profile"]["owner_name"], cleared["face_users"], cleared["speakers"]), ("", [], []))
        restarted = EmbodiedService(None, memory_db=self.db_path)
        try:
            self.assertEqual(restarted._profile_context(), await self.api("GET", "profile"))
        finally:
            restarted.close()

    async def test_chat_quick_setting_and_agent_tool_update_all_preferences(self):
        self.service.face.enroll_arrays("小禾", [texture("left")], role="owner")
        owner, = self.service.face.list_users()
        self.service.active_user_id, self.service.active_user_name = owner["user_id"], owner["name"]
        audio = {"audio_b64": base64.b64encode(wav_bytes(synth_voice(125))).decode()}
        await self.api("POST", "voiceprint/enroll", json={"name": "小禾", "role": "owner", **audio})
        updated = await self.api("POST", "chat", json={"text": "音量调到百分之六十"})
        self.assertEqual(updated["profile"]["volume"], 60)
        voice = await self.api("POST", "voice/chat", json={"text": "输出字数设为一百二十字", **audio})
        self.assertEqual(voice["profile"]["max_reply_chars"], 120)

        changes = dict(volume=55, max_reply_chars=180, sound_enabled=False, owner_only_voice=False, age_group="18+",
                       persona_id=2, speaking_style="concise", reply_length="detailed", interests=["诗词国学"],
                       custom_persona_note="语气自然", owner_name="小明")

        def runner(agent, _prompt):
            tool = next(item for item in agent.tools if item.__name__ == "update_settings")
            self.assertTrue(tool(**changes)["ok"])
            return "设置已更新。"

        self.service.agent.runner = Mock(side_effect=runner)
        updated = await self.api("POST", "chat", json={"text": "把我的伙伴设置改成新的偏好"})
        self.assertEqual(updated["engine"], "agno")
        self.assertIn("settings.update_profile", updated["tool_calls"])
        self.assertEqual((updated["persona"]["id"], updated["active_user"]["name"]), (2, "小明"))
        self.assertEqual({key: updated["profile"][key] for key in changes}, changes)
        self.assertEqual((await self.api("GET", "profile"))["profile"], updated["profile"])

    async def test_state_persona_memory_and_mcp_endpoints(self):
        page = await self.client.get("/embodied", headers=self._headers())
        self.assertEqual(page.status, 200)
        html = await page.text()
        self.assertIn('<img class="brand-logo" src="/static/expressions/smile.webp" alt="知学侠"', html)

        resp = await self.client.get("/api/embodied/state", headers=self._headers())
        self.assertEqual(resp.status, 200)
        state = await resp.json()
        self.assertEqual(state["persona"]["id"], 0)
        self.assertEqual(len(state["personas"]), 4)
        self.assertIn("settings.update_profile", {tool["name"] for tool in state["mcp_tools"]})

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
        self.assertEqual(turn["bio"]["context_summary"], prompt["机体状态"])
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
        clean = await self.api("GET", "insights")
        self.assertFalse(clean["is_demo_baseline"])
        self.assertEqual(clean["total_interactions"], 0)
        for query in ("demo=typo", "demo=0&include_demo_history=true"):
            self.assertFalse((await self.api("GET", "insights?" + query))["is_demo_baseline"])
        for query in ("demo=1", "include_demo_history=true"):
            preview = await self.api("GET", "insights?" + query)
            self.assertTrue(preview["is_demo_baseline"])
            self.assertEqual(preview["demo_days"], 13)
            self.assertEqual(preview["total_interactions"], 0)
        self.assertEqual((await self.api("GET", "insights"))["heatmap"], clean["heatmap"])
        done = await self.api("POST", "focus/complete", json={"minutes": 25, "user_id": "kid"})
        self.assertTrue(done["ok"])
        self.assertEqual(done["activity"]["kind"], "learning")
        self.assertEqual(done["activity"]["category"], "专注自律")
        self.assertEqual(done["activity"]["minutes"], 25)
        self.assertFalse(done["insights"]["is_demo_baseline"])
        self.assertEqual(done["insights"]["total_interactions"], 1)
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

    async def test_manage_faces_and_trust_current_verified_profile_only(self):
        owner = self.service.face.enroll_arrays("甲主人", [texture("left")], role="owner")
        family = self.service.face.enroll_arrays("乙家人", [texture("top")], role="family")
        guest = self.service.face.enroll_arrays("丙访客", [texture("diagonal")], role="guest")
        a, b, c = (row["user_id"] for row in (owner, family, guest))
        self.service.memory.add_episode(a, "甲主人独有的故事")
        self.service.agent.runner = Mock(return_value="我记得你的称呼呀！")
        query = {"text": "我叫什么名字？"}
        for profile in (owner, family, guest):
            self.service.active_user_id = profile["user_id"]
            self.service.active_user_name = profile["name"]
            self.service.agent.runner.reset_mock()
            response = await self.api("POST", "chat", json=query)
            self.assertEqual(response["active_user"]["role"], profile["role"])
            if profile["role"] == "guest":
                self.assertTrue(response["blocked"])
                self.service.agent.runner.assert_not_called()
                self.assertNotIn("甲主人", repr(response))
            else:
                self.assertFalse(response["blocked"])
                self.assertEqual(response["engine"], "verified_identity")
                self.service.agent.runner.assert_not_called()
                self.assertEqual(response["reply"], f"我现在正在和{profile['name']}说话。")

        spoof = await self.api("POST", "chat", json={**query, "user_id": a, "trusted": True})
        self.assertTrue(spoof["blocked"])
        self.assertNotIn("甲主人", repr(spoof))
        selected = await self.api("PATCH", "face/users", json={"user_id": a, "select": True})
        self.assertEqual(selected["active_user"]["user_id"], a)
        self.assertTrue((await self.api("POST", "chat", json=query))["blocked"])
        self.assertFalse((await self.api("POST", "chat", json={"text": "电话是谁发明的"}))["blocked"])

        patched = await self.api("PATCH", "face/users", json={"user_ids": [a, b], "role": "family"})
        self.assertEqual(patched["result"]["updated"], 2)
        self.assertEqual([user["role"] for user in patched["users"]], ["family", "family", "guest"])
        await self.api("DELETE", "face/users", json={"user_ids": None}, status=400)
        deleted = await self.api("DELETE", "face/users", json={"user_ids": [a, c]})
        self.assertEqual(deleted["result"], {"ok": True, "removed": 2})
        self.assertEqual([profile["user_id"] for profile in deleted["users"]], [b])
        self.assertEqual(deleted["active_user"]["user_id"], "guest")
        archived = await self.api("POST", "chat", json={"user_id": a, "text": "你记得什么故事"})
        self.assertNotIn("甲主人独有的故事", repr(archived))
        self.assertEqual(archived["active_user"]["user_id"], "guest")
        self.assertEqual((await self.api("DELETE", f"face/users?user_id={b}"))["users"], [])

    async def test_face_enroll_accepts_guided_images_and_legacy_frames(self):
        picture = "data:image/jpeg;base64," + base64.b64encode(jpeg_of(texture("left"))).decode()
        with patch.object(self.service.face, "_largest_face", return_value=(0, 0, 100, 100)):
            enrolled = await self.api("POST", "face/enroll", json={
                "images": [picture] * 6, "name": "小禾", "role": "family",
            })
            update = await self.api("POST", "face/enroll", json={"frames": [picture], "name": "新称呼"})
        self.assertEqual((enrolled["accepted_samples"], enrolled["samples"]), (6, 6))
        self.assertEqual((update["user_id"], update["role"], update["samples"], update["updated"]),
                         (enrolled["user_id"], "family", 7, True))
        await self.api("POST", "face/enroll", json={"images": [42], "name": "小禾"}, status=400)

    async def test_rename_keeps_face_samples_and_linked_voice_and_matches_the_actual_speaker(self):
        face = self.service.face.enroll_arrays("小雨", [texture("top")], role="family")
        other = self.service.face.enroll_arrays("小川", [texture("left")], role="family")
        voice = synth_voice(250, seconds=3, kind="female")
        speaker = self.service.voiceprint.enroll("小雨", [voice], role="family")
        uid = face["user_id"]
        await self.api("PATCH", "face/users", status=400, json={"user_id": uid, "name": "小川"})
        renamed = await self.api("PATCH", "face/users", json={"user_id": uid, "name": "小满"})
        saved = next(item for item in renamed["users"] if item["user_id"] == uid)
        self.assertEqual((saved["name"], saved["samples"]), ("小满", 1))
        self.assertEqual(self.service.voiceprint.list_speakers()[0]["speaker_id"], speaker["speaker_id"])
        self.assertEqual(self.service.voiceprint.list_speakers()[0]["name"], "小满")
        self.service.active_user_id = other["user_id"]
        self.service.active_user_name = other["name"]
        payload = {"text": "你现在在和谁说话？", "audio_b64": base64.b64encode(wav_bytes(voice)).decode()}
        self.service._recent_faces = (time.monotonic(), (other["user_id"], uid))
        reply = await self.api("POST", "voice/chat", json=payload)
        self.assertEqual((reply["active_user"]["user_id"], reply["reply"]), (uid, "我现在正在和小满说话。"))
        self.service._recent_faces = (time.monotonic(), (other["user_id"],))
        reply = await self.api("POST", "voice/chat", json=payload)
        self.assertTrue(reply["blocked"])
        self.assertNotIn("小满", reply["reply"])
        self.assertNotIn("小川", reply["reply"])

    async def test_five_second_voice_role_can_answer_own_question_but_not_open_study_gate(self):
        owner = synth_voice(125, seconds=5)
        family = synth_voice(250, seconds=5, kind="female")
        guest = synth_voice(380, seconds=5, kind="female")
        payload = lambda pcm: {"audio_b64": base64.b64encode(wav_bytes(pcm)).decode()}
        for role, name, pcm in (("owner", "主人", owner), ("family", "家人", family), ("guest", "访客", guest)):
            profile = await self.api("POST", "voiceprint/enroll", json={"role": role, "name": name, **payload(pcm)})
            self.assertEqual(profile["role"], role)
            self.assertFalse(profile["updated"])
        updated = await self.api("POST", "voiceprint/enroll", json={"name": "家人新称呼", **payload(family)})
        self.assertTrue(updated["updated"])
        self.assertEqual(updated["role"], "family")
        self.assertEqual(len(updated["speakers"]), 3)
        for pcm, role in ((owner, "owner"), (family, "family"), (guest, "guest")):
            reply = await self.api("POST", "voice/chat", json={"text": "我叫什么名字", **payload(pcm)})
            self.assertEqual(reply["active_user"]["role"], role)
            self.assertEqual(reply["blocked"], role == "guest")
            if role == "guest":
                self.assertEqual(reply["transcript"], "")
            else:
                self.assertIn(reply["speaker"]["name"], reply["reply"])
        denied = await self.api("POST", "voice/chat", json={"scene": "study", "text": "我叫什么名字", **payload(family)})
        self.assertFalse(denied["allowed"])
        self.assertTrue(denied["speaker"]["is_family"])

    async def test_weather_grounding_for_chat_and_live_instructions(self):
        runner = self.service.agent.runner = Mock(return_value="你好呀，想听个小故事吗？")

        async def instructions():
            turn = await self.api("POST", "chat", json={"text": "你好"})
            self.assertEqual(turn["engine"], "agno")
            agent, prompt = runner.call_args.args
            return json.loads(prompt)["机体状态"], (agent.instructions, self.service.build_live_instructions())

        state, prompts = await instructions()
        self.assertIn("暂无可用实况", state)
        self.assertNotIn("多云", state)
        for prompt in prompts:
            self.assertIn("天气未知时用不涉及天气的问候", prompt)

        payload = {"current": {"temperature_2m": 20, "apparent_temperature": 19,
                               "relative_humidity_2m": 60, "weather_code": 3},
                   "daily": {"time": ["2026-12-03", "2026-12-04"], "weather_code": [3, 0],
                             "temperature_2m_min": [13, 15], "temperature_2m_max": [20, 22]}}
        with patch.object(self.service.bio, "_fetcher", return_value=payload), \
                patch.object(self.service, "_bio_event", side_effect=AssertionError("后台刷新不应触发照料提醒")):
            refreshed = await self.api("POST", "bio/weather", json={
                "lat": 30, "lon": 114, "city": "当地", "background": True,
            })
        self.assertIsNone(refreshed["event"])
        state, prompts = await instructions()
        self.assertIn("当地天气（实况）阴，20°C", state)
        self.assertIn("明天晴", state)
        for prompt in prompts:
            self.assertIn(state, prompt)
            self.assertIn("阴天不要说阳光明媚或阳光暖和", prompt)

        self.service.bio.weather["updated_at"] = "2000-01-01T00:00:00+08:00"
        state, _ = await instructions()
        self.assertIn("暂无可用实况", state)
        self.assertNotIn("明天晴", state)

        await self.api("POST", "bio/weather", json={"simulate": {"temp_c": 19, "condition": "小雨"}})
        state, prompts = await instructions()
        self.assertIn("天气（演示）小雨", state)
        for prompt in prompts:
            self.assertIn("演示天气仅用于模拟场景", prompt)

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
        with patch.object(self.service.posture, "analyze_bgr", return_value={"alert_triggered": True}):
            await self.api("POST", "vision?track=off&aruco=0&posture=1", data=_make_aruco_jpeg(0))
        with patch.object(self.service.posture, "analyze_bgr", return_value={"metrics": {"focus_seconds": 61}}):
            for _ in range(2):
                await self.api("POST", "vision?track=off&aruco=0&posture=1", data=_make_aruco_jpeg(0))
        report = (await self.api("GET", "insights?demo=0"))["parent_report"]["today_summary"]
        self.assertEqual((report["posture_alerts"], report["interactions"]), (1, 3))

    async def test_slow_face_inference_decodes_once_and_does_not_lock_status(self):
        entered, release = Event(), Event()
        decode_frame = self.service.face.detect_bgr
        jpeg = _make_aruco_jpeg(0)
        route = 'vision?track=face&aruco=1&posture=1'

        def slow_face(image, **kwargs):
            with self.service.face._lock:
                entered.set()
                if not release.wait(2):
                    raise AssertionError('vision fixture did not resume')
                return decode_frame(image, **kwargs)

        with patch.object(self.service.face, 'detect_bgr', side_effect=slow_face), \
             patch('desktopcat.embodied._decode_jpeg', wraps=_decode_jpeg) as decode:
            pending = asyncio.create_task(self.api('POST', route, data=jpeg))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                snapshot = await asyncio.wait_for(self.api('GET', 'state'), .8)
                self.assertIn('active_user', snapshot)
                await self.api('POST', route, status=429, data=jpeg)
                self.assertFalse(pending.done())
            finally:
                release.set()
            result = await pending
            self.assertIn('posture', result)
            decode.assert_called_once_with(jpeg)

    async def test_reunion_greeting_waits_out_dropout_and_skips_enrollment_logs(self):
        jpeg = jpeg_of(texture("left"))
        enrollment = "完成端侧离线人脸录入（样本 6 帧，未保存原始照片）"

        def recognized(uid, name):
            person = {"user_id": uid, "name": name, "confirmed": True}
            return {
                "detected": True, "user_id": uid, "name": name, "confirmed": True,
                "angles": {"yaw": 90, "pitch": 90}, "faces": [person],
            }

        missed = {
            "detected": False, "user_id": None, "name": None, "confirmed": False,
            "angles": None, "faces": [],
        }

        async def see(face):
            with patch.object(self.service.face, "detect_bgr", return_value=face):
                return await self.api("POST", "vision?track=face&aruco=0", data=jpeg)

        owner = "u_reunion_owner"
        self.service.memory.add_episode(owner, enrollment, category="interaction", importance=0.8)
        self.service.memory.add_episode(owner, "完成声纹录入", category="interaction", importance=0.8)
        first = await see(recognized(owner, "小禾"))
        self.assertEqual(first["reunion_greeting"], "欢迎回来，小禾！")
        self.assertEqual((first["active_user"]["user_id"], first["active_user"]["name"]), (owner, "小禾"))
        for marker in (enrollment, "声纹录入", "人脸录入", "未保存原始照片"):
            self.assertNotIn(marker, first["reunion_greeting"])

        dropped = await see(missed)
        self.assertEqual(dropped["active_user"], {"user_id": "guest", "name": "访客"})
        self.assertEqual(dropped["reunion_greeting"], "")

        # Same person returns 20s later, after the frame above dropped them to guest.
        self.service._last_reunion_at[owner] = time.monotonic() - 20
        again = await see(recognized(owner, "小禾"))
        self.assertEqual(again["reunion_greeting"], "")
        self.assertEqual((again["active_user"]["user_id"], again["active_user"]["name"]), (owner, "小禾"))

        poet = "u_reunion_poet"
        self.service.memory.add_episode(poet, enrollment, category="interaction", importance=0.9)
        self.service.memory.add_episode(poet, "今天一起读了李白的诗", importance=0.6)
        quoted = await see(recognized(poet, "小宁"))
        self.assertEqual(quoted["reunion_greeting"], "欢迎回来，小宁！ 我还记得：今天一起读了李白的诗")
        self.assertNotIn("完成端侧离线人脸录入", quoted["reunion_greeting"])

        painter = "u_reunion_painter"
        self.service.memory.add_episode(painter, "人脸录入已完成", category="interaction", importance=0.9)
        self.service.memory.set_core(painter, "interest", "画画")
        liked = await see(recognized(painter, "小秋"))
        self.assertEqual(liked["reunion_greeting"], "欢迎回来，小秋！ 我记得你喜欢画画！")
        self.assertNotIn("人脸录入", liked["reunion_greeting"])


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
