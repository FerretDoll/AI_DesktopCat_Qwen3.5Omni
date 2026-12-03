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
from aiohttp import web
from aiohttp.test_utils import TestServer
from openai import OpenAI

from desktopcat import ai_settings
from desktopcat.aruco_persona import get_persona
from desktopcat.embodied_agent import EmbodiedAgent
from desktopcat.education import make_card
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
                 "recall_user_memory", "apply_emotion", "update_settings"}
        requests = []
        update = Mock(return_value={"volume": 50, "owner_name": "未公开昵称"})
        self.hub.on_update_profile = update

        def chat(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "expression1", "type": "function", "function": {
                        "name": "play_expression", "arguments": '{"expression":"excited"}'}
                }, {"id": "settings1", "type": "function", "function": {
                    "name": "update_settings",
                    "arguments": '{"volume":50,"sound_enabled":false,"interests":["诗词国学"]}',
                }}]}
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
            result = await EmbodiedAgent(self.hub).respond(
                "给我笑一个，把音量调到50，关闭播报，兴趣设为诗词国学", trusted=True, **self.context)
        self.assertEqual(result, {"blocked": False, "engine": "agno", "reply": "看，我笑啦！",
                                  "face_id": 5, "model": "qwen-flash",
                                  "tool_calls": ["robot.play_expression", "settings.update_profile"]})
        update.assert_called_once_with({"volume": 50, "sound_enabled": False, "interests": ["诗词国学"]})
        self.assertEqual(len(requests), 2)
        self.assertEqual({fn["function"]["name"] for fn in requests[0]["tools"]}, names)
        self.assertEqual(requests[1]["messages"][-1]["role"], "tool")
        self.assertNotIn("未公开昵称", str(requests[1]["messages"]))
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

    async def test_supported_facts_stay_local_and_unknown_explicit_checks_abstain(self):
        runner = Mock(side_effect=AssertionError('verified questions should not need a model'))
        brain = EmbodiedAgent(self.hub, runner=runner)
        result = await brain.respond('太阳绕着地球转吗？', **self.context)
        self.assertEqual(result['reply'], '地球绕着太阳转，绕一圈大约要一年。')
        self.assertEqual(result['fact_check']['url'], 'https://science.nasa.gov/earth/facts/')
        for question, answer in [('太阳围绕地球公转吗？', '地球绕着太阳转'), ('月球是一颗行星吗？', '天然卫星'),
                                 ('太阳系一共有 9 颗行星吗？', '太阳系有八颗行星'),
                                 ('核验：在海平面上，水在90℃会沸腾吗？', '一百摄氏度会沸腾'),
                                 ('纯水的冰点是多少摄氏度？', '冰点是零摄氏度')]:
            with self.subTest(question=question):
                result = await brain.respond(question, **self.context)
                self.assertIn(answer, result['reply'])
                self.assertEqual(result['fact_check']['label'], '已核对来源')
        for question, answer in [('二十三加七等于几？', '23加7等于30。'), ('５×６＝２０对吗？', '5乘6等于30。'),
                                 ('8÷3', '8除以3，商是2，余2。'), ('3除以零', '除数不能是零。')]:
            with self.subTest(question=question):
                result = await brain.respond(question, **self.context)
                self.assertEqual(result['reply'], answer)
                self.assertEqual(result['fact_check'], {'label': '本机计算'})
        self.assertEqual((await brain.respond('核验：下周会下雨吗？', **self.context))['fact_check'], {'label': '待核实'})
        blocked = await brain.respond('核验：我的电话是13800138000', **self.context)
        self.assertEqual(blocked['risk'], 'privacy')
        self.assertNotIn('fact_check', blocked)
        runner.assert_not_called()

    async def test_reviews_science_assertions_in_generated_replies(self):
        cases = (
            ('太阳围绕地球公转。', '地球绕着太阳转', 'earth/facts/'),
            ('月球是一颗行星。', '地球的天然卫星', 'moon/top-moon-questions/'),
            ('月亮会自己发光。', '反射了太阳光', 'moon/top-moon-questions/'),
            ('太阳系有九颗行星。', '太阳系有八颗行星', 'solar-system/solar-system-facts/'),
            ('纯水的冰点是10摄氏度。', '冰点是零摄氏度', 'gip219.pdf'),
            ('在标准大气压下，水在90℃沸腾。', '一百摄氏度会沸腾', 'gip219.pdf'),
            ('在海平面上，水的沸点是九十摄氏度。', '一百摄氏度会沸腾', 'gip219.pdf'),
        )
        for statement, expected, source in cases:
            with self.subTest(statement=statement):
                runner = Mock(return_value='一起看看吧。' + statement)
                result = await EmbodiedAgent(self.hub, runner=runner).respond('讲一个自然小知识', **self.context)
                self.assertIn(expected, result['reply'])
                self.assertNotIn(statement, result['reply'])
                self.assertEqual(result['fact_check']['label'], '已核对来源')
                self.assertIn(source, result['fact_check']['url'])

        for statement in ('有人曾说“太阳绕地球转”，现在我们知道地球绕着太阳转。',
                          '太阳围绕地球转吗？', '太阳系有8颗行星。', '海水的冰点低于0摄氏度。',
                          '海拔高的地方，水在90摄氏度会沸腾。', '水的冰点是32华氏度。',
                          '在标准大气压下，水在一百摄氏度才会沸腾。'):
            with self.subTest(statement=statement):
                runner = Mock(return_value=statement)
                result = await EmbodiedAgent(self.hub, runner=runner).respond('讲一个自然小知识', **self.context)
                self.assertNotIn('fact_check', result)
                self.assertEqual(result['reply'], statement)

    async def test_generated_wrong_equation_is_corrected_without_grading_quoted_examples(self):
        brain = EmbodiedAgent(self.hub, runner=Mock(return_value='我们来看这里。2+2=5。'))
        result = await brain.respond('给我一个办法练习算术。', **self.context)
        self.assertEqual(result['reply'], '2加2等于4。')
        self.assertEqual(result['fact_check']['label'], '本机计算')
        brain.runner.return_value = '你能找出“2+2=5”的错误吗？'
        result = await brain.respond('给我一个错例。', **self.context)
        self.assertNotIn('fact_check', result)
        self.assertIn('2+2=5', result['reply'])

    async def test_educational_hint_uses_only_reviewed_candidates_and_local_settings(self):
        requests = []
        replies = ['select', '不在审核过的候选里', 'redirect']
        card = make_card('number', 0, False)
        fallback = '再试一次。' + card['hint']
        task = {**card, 'feedback': fallback, 'learner_name': '家庭私有昵称', 'user_id': '非公开学习档案'}
        wrong = next(choice for choice in card['choices'] if choice != card['answer'])

        async def inference(request):
            data = await request.json()
            requests.append(data)
            self.assertNotIn('Authorization', request.headers)
            self.assertEqual(data['model'], 'default_model')
            self.assertEqual(data['max_tokens'], 1)
            self.assertEqual(set(data['logit_bias']), {'32', '33'})
            payload = json.loads(data['messages'][1]['content'])
            self.assertEqual(set(payload), {'skill', 'difficulty', 'question', 'visual', 'choice', 'hints', '偏差'})
            self.assertEqual(payload['choice'], wrong)
            self.assertNotIn(task['learner_name'], str(data))
            mode = replies.pop(0)
            if mode == 'select':
                mode = next(key for key, hint in payload['hints'].items() if hint != fallback)
            if mode == 'redirect':
                raise web.HTTPFound(location='/elsewhere')
            return web.json_response({'choices': [{'message': {'content': mode}}]})

        api = web.Application()
        api.router.add_post('/v1/chat/completions', inference)
        server = TestServer(api)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.env_path.write_text(f'DESKTOPCAT_CHILD_HINTS_URL={server.make_url("/v1")}\nQWEN_COMPAT_API_KEY=fake-cloud-key\n')
        agent = EmbodiedAgent(self.hub)
        self.assertIn('做个记号', await agent.task_hint(task, wrong))
        self.assertEqual(await agent.task_hint(task, wrong), fallback)
        self.assertEqual(await agent.task_hint(task, wrong), fallback)
        self.assertEqual(await agent.task_hint(task, '自由输入的文本'), fallback)
        self.assertEqual(len(requests), 3)
        self.env_path.write_text('DESKTOPCAT_CHILD_HINTS_URL=https://example.com/v1\nQWEN_COMPAT_API_KEY=fake-cloud-key\n')
        self.assertEqual(await EmbodiedAgent(self.hub).task_hint(task, wrong), fallback)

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

    async def test_settings_voice_commands_apply_offline_and_live(self):
        brain = EmbodiedAgent(self.hub, runner=Mock(side_effect=ConnectionError("offline")))
        update = Mock(side_effect=lambda patch: dict(patch))
        self.hub.on_update_profile = update
        profile = {"volume": 35, "max_reply_chars": 240}
        for phrase, changes, notice in (
            ("把音量调到 50", {"volume": 50}, "音量"),
            ("声音调大一点", {"volume": 50}, "音量"),
            ("声音调小一点", {"volume": 20}, "音量"),
            ("把输出长度改成 100 字", {"max_reply_chars": 100}, "上限"),
            ("回复简短一点", {"reply_length": "short", "max_reply_chars": 80}, "精简"),
            ("开启只听主人", {"owner_only_voice": True}, "只听主人"),
            ("关闭声音", {"sound_enabled": False}, "关闭声音"),
            ("把说话风格改为简洁高效", {"speaking_style": "concise"}, "简洁高效"),
            ("改成成年人模式", {"age_group": "18+"}, "18 岁以上"),
            ("把主人名字改成小明", {"owner_name": "小明"}, "称呼"),
        ):
            with self.subTest(phrase=phrase):
                offline = await brain.respond(phrase, profile=profile, trusted=True, **self.context)
                self.assertEqual(offline["engine"], "local_fallback")
                self.assertEqual(offline["tool_calls"], ["settings.update_profile"])
                self.assertIn(notice, offline["reply"])
                update.assert_called_with(changes)
                live = brain.dispatch_live_intent(phrase, "student", profile=profile, trusted=True)
                self.assertEqual(live["tool_calls"], ["settings.update_profile"])
                self.assertIn(notice, live["action_notice"])
                update.assert_called_with(changes)
        self.assertEqual(profile, {"volume": 35, "max_reply_chars": 240})

    async def test_live_setting_clauses_preserve_favorites_and_use_latest_volume(self):
        update = Mock(side_effect=lambda patch: dict(patch))
        self.hub.on_update_profile = update
        brain = EmbodiedAgent(self.hub)
        result = brain.dispatch_live_intent(
            "记住我喜欢荷花、竹子，把音量调到50，然后声音调大一点，再帮我点头",
            "student", profile={"volume": 30}, trusted=True)
        self.assertEqual(result["tool_calls"], ["memory.remember", "settings.update_profile",
                                               "settings.update_profile", "robot.move_joint"])
        self.assertEqual([call.args[0] for call in update.call_args_list], [{"volume": 50}, {"volume": 65}])
        self.assertIn("音量已调到百分之65", result["action_notice"])
        self.assertEqual(self.memory.snapshot("student")["core"][0]["value"], "荷花、竹子")

    async def test_unverified_speaker_cannot_change_settings(self):
        update = Mock()
        self.hub.on_update_profile = update
        brain = EmbodiedAgent(self.hub)
        result = brain.dispatch_live_intent("关闭只听主人", "student", trusted=False)
        self.assertIn("已验证", result["action_notice"])
        self.assertEqual(result["tool_calls"], [])
        offline = await brain.respond("关闭只听主人", trusted=False, **self.context)
        self.assertIn("已验证", offline["reply"])
        update.assert_not_called()

    async def test_profile_limit_trims_ordinary_replies_but_preserves_recitation(self):
        reply = "今天我们一起观察窗外的树叶。" * 20
        brain = EmbodiedAgent(self.hub, runner=Mock(return_value=reply))
        profile = {"max_reply_chars": 60}
        ordinary = await brain.respond("说说你今天在做什么", profile=profile, **self.context)
        self.assertLessEqual(len(ordinary["reply"]), 60)
        self.assertTrue(ordinary["reply"] and reply.startswith(ordinary["reply"]))
        recitation = await brain.respond("给我背一下出师表全文", profile=profile, **self.context)
        self.assertEqual(recitation["reply"], reply)
        offline = EmbodiedAgent(self.hub)
        with patch.object(offline, "_local", return_value=(reply, 5)):
            result = await offline.respond("讲讲树叶", profile=profile, **self.context)
        self.assertEqual(result["reply"], ordinary["reply"])

    async def test_cloud_guardrails_and_long_recitation_not_truncated_at_70(self):
        long_reply = (
            "先帝创业未半而中道崩殂，今天下三分，益州疲弊，此诚危急存亡之秋也。"
            "然侍卫之臣不懈于内，忠志之士忘身于外者，盖追先帝之殊遇，欲报之于陛下也。"
            "诚宜开张圣听，以光先帝遗德，恢弘志士之气，不宜妄自菲薄，引喻失义，以塞忠谏之路也。"
        )
        seen_instructions = []

        def runner(agent, _prompt):
            seen_instructions.append(agent.instructions)
            return long_reply

        result = await EmbodiedAgent(self.hub, runner=runner).respond("给我背一下出师表", **self.context)
        self.assertEqual(result["engine"], "agno")
        self.assertEqual(result["reply"], long_reply)
        self.assertIn("客观事实", seen_instructions[0])
        self.assertIn("电子书", seen_instructions[0])
        self.assertIn("适合儿童启蒙", seen_instructions[0])
        self.assertIn("日常闲聊简短自然", seen_instructions[0])

    async def test_profile_guides_cloud_audience_style_and_context(self):
        runner = Mock(return_value="我们来聊聊编程。")
        brain = EmbodiedAgent(self.hub, runner=runner)
        persona = {**self.context["persona"],
                   "prompt_hint": self.context["persona"]["prompt_hint"] + " 当前电量充足。"}
        turn_context = {**self.context, "persona": persona}
        for profile, summary, phrases in (
            ({"age_group": "3-5"}, "3–5 岁 · 温柔鼓励 · 适中自然",
             ("面向学龄前儿童", "一次讲一个意思", "温柔肯定尝试")),
            ({"age_group": "13-17", "reply_length": "detailed"}, "13–17 岁 · 温柔鼓励 · 详细展开",
             ("面向青少年", "平等伙伴", "分段展开原因和例子")),
            ({"age_group": "18+", "speaking_style": "concise", "reply_length": "short",
              "interests": ["编程科技"], "custom_persona_note": "先给结论"}, "18 岁以上 · 简洁高效 · 精简短句",
             ("面向成年人", "直说重点", "用一两句直答", "编程科技", "仅参考语气偏好", "先给结论")),
        ):
            with self.subTest(age=profile["age_group"]):
                result = await brain.respond("可以聊些什么？", profile=profile, **turn_context)
                self.assertEqual(result["engine"], "agno")
                agent, prompt = runner.call_args.args
                instructions = agent.instructions
                self.assertIn(f"个性化风格：{summary}", instructions)
                context = json.loads(prompt)
                self.assertEqual(context["个性化风格"], summary)
                self.assertEqual(context["角色"], persona["name"])
                self.assertIn("当前电量充足", context["人设"])
                for phrase in (*phrases, "客观事实", "电子书", "接着背出完整的一段",
                               "工具使用", "身份未获授权", "不复述本轮披露的敏感信息"):
                    self.assertIn(phrase, instructions)
                self.assertNotIn("约80字以内", instructions)
                if profile["age_group"] in ("13-17", "18+"):
                    for phrase in ("儿童启蒙", "适合儿童", "哄小孩"):
                        self.assertNotIn(phrase, instructions)
                        self.assertNotIn(phrase, context["人设"])
        self.assertIn("儿童启蒙", persona["prompt_hint"])

    async def test_cloud_failure_returns_retry_instead_of_offtopic_options(self):
        runner = Mock(side_effect=ConnectionError("offline"))
        brain = EmbodiedAgent(self.hub, runner=runner)
        result = await brain.respond("马上是多久", **self.context)
        self.assertEqual(result["engine"], "local_fallback")
        self.assertIn("云端", result["reply"])
        self.assertNotIn("我会唱儿歌", result["reply"])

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

    async def test_explicit_remember_persists_even_when_cloud_skips_tool(self):
        runner = Mock(return_value="好的，主人，我已经记下啦。你是位温柔的老师呢。")
        brain = EmbodiedAgent(self.hub, runner=runner)
        result = await brain.respond("记住我的职业是教师", trusted=True, **self.context)
        self.assertEqual(result["engine"], "agno")
        self.assertEqual(result["tool_calls"], ["memory.remember"])
        core = {row["key"]: row["value"] for row in self.memory.snapshot("student")["core"]}
        self.assertEqual(core.get("职业"), "教师")

    async def test_explicit_remember_not_duplicated_when_cloud_calls_tool(self):
        def runner(agent, _prompt):
            tools = {tool.__name__: tool for tool in agent.tools}
            tools["remember_user_info"]("职业是教师", "职业", "教师")
            return "好的，已经记住你的职业是教师啦。"

        brain = EmbodiedAgent(self.hub, runner=runner)
        result = await brain.respond("记住我的职业是教师", trusted=True, **self.context)
        self.assertEqual(result["tool_calls"], ["memory.remember"])
        self.assertEqual(self.hub.traces()[0]["source"], "agno_agent")

    async def test_explicit_remember_variants_live_and_privacy_guard(self):
        brain = EmbodiedAgent(self.hub)
        r1 = brain.dispatch_live_intent("记住我的职业是教师", "student", trusted=True)
        self.assertEqual(r1["tool_calls"], ["memory.remember"])
        self.assertIn("职业是教师", r1["action_notice"])

        r2 = brain.dispatch_live_intent("记住我是一名小学老师", "student", trusted=True)
        self.assertEqual(r2["tool_calls"], ["memory.remember"])

        r3 = brain.dispatch_live_intent("记住我每天七点起床", "student", trusted=True)
        self.assertEqual(r3["tool_calls"], ["memory.remember"])

        r4 = brain.dispatch_live_intent("你记住我了吗？", "student", trusted=True)
        self.assertEqual(r4["tool_calls"], [])

        snap = self.memory.snapshot("student")
        core = {row["key"]: row["value"] for row in snap["core"]}
        self.assertEqual(core.get("职业"), "教师")
        self.assertEqual(core.get("身份"), "小学老师")
        self.assertTrue(any("每天七点起床" in ep["summary"] for ep in snap["episodic"]))

        blocked = await brain.respond("记住我的手机号是13812345678", trusted=True, **self.context)
        self.assertTrue(blocked["blocked"])
        self.assertNotIn("手机号", {row["key"] for row in self.memory.snapshot("student")["core"]})

    async def test_direct_motion_executes_even_when_cloud_skips_tool(self):
        runner = Mock(return_value="我慢慢把头转向右边啦。")
        brain = EmbodiedAgent(self.hub, runner=runner)
        for phrase, expected in (
            ("脑袋转向左边", [(2, 110)]),
            ("脑袋转向右边", [(2, 70)]),
            ("耳朵朝向两边", [(0, 125), (1, 55)]),
        ):
            self.moved.clear()
            with self.subTest(phrase=phrase):
                result = await brain.respond(phrase, trusted=True, **self.context)
                self.assertEqual(result["engine"], "agno")
                self.assertIn("robot.move_joint", result["tool_calls"])
                self.assertEqual(self.moved, expected)

        refuse_runner = Mock(return_value="我不能真的把头转向右边，因为我没有身体。")
        refuse_brain = EmbodiedAgent(self.hub, runner=refuse_runner)
        self.moved.clear()
        fixed = await refuse_brain.respond("脑袋转向右边", trusted=True, **self.context)
        self.assertEqual(self.moved, [(2, 70)])
        self.assertNotIn("没有身体", fixed["reply"])


if __name__ == "__main__":
    unittest.main()
