"""Speech-oriented Agno agent with a local input guard and offline companion."""

import asyncio
import json
import re
import threading
from datetime import datetime
from time import monotonic
from urllib.parse import urlsplit

import httpx

from upload_facial_expression.integrated.server.spoken_text import NATURAL_SPEECH, spoken_text

from agno.agent import Agent
from agno.models.message import Message
from agno.models.openai.like import OpenAILike
from agno.run.base import RunStatus

from . import ai_settings, companion, safety
from .mcp_hub import EmbodiedMCPHub


_PERSONAS = {"萌猫": "0", "黄鹤": "1", "江豚": "2", "编钟": "3"}
_SWITCH = re.compile(r"(?:换|切换|变)(?:成|到|为|回)?\s*(萌猫|黄鹤|江豚|编钟|[0-3])")
_FAVORITE = re.compile(r"记住[，,：:\s]*我喜欢(.+?)[。！？!?]*$")
_MOTIONS = (
    (("动动耳朵", "动耳朵"), ((0, 110), (1, 70)), "看，我的耳朵动啦！"),
    (("点点头", "点头"), ((3, 80),), "好呀，我点点头。"),
    (("左看", "向左看", "往左看"), ((2, 110),), "我在看左边啦。"),
    (("右看", "向右看", "往右看"), ((2, 70),), "我在看右边啦。"),
    (("回中",), ((0, 90), (1, 90), (2, 90), (3, 90)), "我回到中间啦。"),
    (("转转头", "转头"), ((2, 110),), "我转过头啦！"),
)
_EXPRESSIONS = {"笑一个": "happy", "开心的表情": "happy", "开心表情": "happy",
                "惊讶": "surprise", "思考的表情": "thinking", "困了的表情": "sleepy"}
_FACES = {"happy": 5, "excited": 4, "thinking": 2, "listening": 1, "sleepy": 8}
_SETTINGS = ("DASHSCOPE_COMPAT_BASE", "QWEN_COMPAT_API_KEY", "DASHSCOPE_API_KEY",
             "QWEN_EMBODIED_MODEL", "QWEN_TEXT_MODEL")


_WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def local_clock_label(now=None) -> str:
    dt = (now or datetime.now()).astimezone()
    return f"{dt.year}年{dt.month}月{dt.day}日 {_WEEKDAYS[dt.weekday()]} {dt:%H:%M}"


def _memories(result):
    snippets = []
    for row in result.get("data", {}).get("items", [])[:3]:
        snippet = row.get("summary") or row.get("text") or f"{row.get('key', '')}是{row.get('value', '')}"
        snippets.append(snippet[:100])
    return snippets


class _Turn:
    """Bind tool authority, user scope and trace accounting to just this request."""

    def __init__(self, hub, user_id, deadline):
        self.hub = hub
        self.user_id = user_id
        self.deadline = deadline
        self.cloud_closed = threading.Event()
        self.lock = threading.Lock()
        self.calls = []
        self.completed = {}

    def call(self, tool, args, source="agno_agent", *, context_only=False):
        # wait_for cannot stop a running thread. Serialize the handover with
        # in-flight hardware calls, and refuse any later calls from that runner.
        with self.lock:
            if source == "agno_agent" and (self.cloud_closed.is_set() or monotonic() >= self.deadline):
                return {"ok": False, "error": "本轮云端工具调用已结束"}
            if tool == "robot.switch_persona":
                key = args["persona"]
                args = {"persona": _PERSONAS.get(key, key)}
            if tool.startswith("memory."):
                args = {**args, "user_id": self.user_id}
            signature = (tool, tuple(sorted(args.items())))
            if source == "local_agent_fallback" and signature in self.completed:
                return self.completed[signature]
            outcome = self.hub.call_tool(tool, args, source=source)
            if not context_only:
                self.calls.append(tool)
            # A trace contains the original arguments, even on a privacy block.
            # Only return the tool's reviewed result to the model.
            result = {k: v for k, v in outcome.items() if k != "trace"}
            if result["ok"] and source == "agno_agent" and tool != "memory.recall":
                self.completed[signature] = result
            return result

    def switch_persona(self, persona: str) -> dict:
        """切换角色，传入 0 萌猫、1 黄鹤、2 江豚、3 编钟的编号或名称。"""
        return self.call("robot.switch_persona", {"persona": persona})

    def move_joint(self, channel: int, angle: int) -> dict:
        """移动左耳(0)、右耳(1)、转头(2)或点头(3)。前三路限 50–130 度，点头限 70–96 度。"""
        return self.call("robot.move_joint", {"channel": channel, "angle": angle})

    def play_expression(self, expression: str) -> dict:
        """播放屏幕表情，例如 happy、excited、listening、surprise、thinking 或 sleepy。"""
        return self.call("robot.play_expression", {"expression": expression})

    def remember_user_info(self, summary: str, key: str = "", value: str = "") -> dict:
        """经隐私审核记下当前用户的互动摘要，或用 key 和 value 保存用户指定的偏好。"""
        return self.call("memory.remember", {"summary": summary, "key": key, "value": value})

    def recall_user_memory(self, query: str = "") -> dict:
        """按关键词召回当前用户的本地记忆，留空获取近期相关记忆。"""
        return self.call("memory.recall", {"query": query, "top_k": 3})

    def apply_emotion(self, event: str, note: str = "") -> dict:
        """向 PAD 注入情绪事件（如 hand_wave、face_reunion），可附中文说明。"""
        return self.call("emotion.apply_impulse", {"event": event, "note": note})


class EmbodiedAgent:
    """An injected synchronous runner(agent, prompt) may return text or an Agno RunOutput."""

    def __init__(self, mcp_hub: EmbodiedMCPHub, *, companion_engine=None, runner=None):
        self.hub = mcp_hub
        self.runner = runner
        self.companion = companion_engine
        self._companions = {}
        self._companion_lock = threading.Lock()
        values = ai_settings.read_values(ai_settings.ENV_PATH, names=_SETTINGS)
        self.model = values["QWEN_EMBODIED_MODEL"] or values["QWEN_TEXT_MODEL"] or "qwen-flash"
        self.base_url = values["DASHSCOPE_COMPAT_BASE"] or ai_settings.COMPAT_BASE
        target = urlsplit(self.base_url)
        self.api_key = values["QWEN_COMPAT_API_KEY"]
        if target.scheme == "https" and target.port in (None, 443) and ai_settings.trusted_host(target.hostname or ""):
            self.api_key = self.api_key or values["DASHSCOPE_API_KEY"]

    def _cloud(self, turn, text, user_name, persona, emotion, scene, timeout_s):
        recalled = turn.call("memory.recall", {"query": "", "top_k": 3}, context_only=True)
        memories = _memories(recalled)
        memory = getattr(self.hub, "memory_store", None)
        working = memory.snapshot(turn.user_id).get("working", []) if memory is not None else []
        recent_dialogue = []
        history_messages = []
        last_assistant = None
        for row in working:
            body = str(row.get("text") or "").strip()[:200]
            if not body:
                continue
            is_user = row.get("role") in ("user", "child")
            if not is_user and body == last_assistant:
                continue
            if not is_user:
                last_assistant = body
            recent_dialogue.append(f"{'用户' if is_user else '助手'}：{body}")
            history_messages.append(Message(role="user" if is_user else "assistant", content=body))
        now_label = local_clock_label()
        context = {
            "当前时间": now_label,
            "角色": persona.get("name"), "人设": persona.get("prompt_hint"),
            "称呼": user_name, "场景": scene,
            "情绪": {k: emotion[k] for k in ("p", "a", "d", "label") if k in emotion},
            "本地记忆": memories,
            "最近对话": recent_dialogue,
            "用户说": text,
        }
        mode_label = "专注学习" if scene == "study" else "自由陪伴"
        memory_text = "；".join(memories) if memories else "暂无"
        state_brief = (
            f"【当前状态】当前时间：{now_label}；角色：{persona.get('name') or '知学侠'}；"
            f"人设：{persona.get('prompt_hint') or ''}；"
            f"当前伙伴称呼：{user_name}；场景：{mode_label}；"
            f"当前情绪：{emotion.get('label', '平静')}；本地记忆：{memory_text}。"
        )
        with httpx.Client(trust_env=False, timeout=timeout_s) as http_client:
            agent = Agent(
                model=OpenAILike(id=self.model, base_url=self.base_url, api_key=self.api_key,
                                 timeout=timeout_s, max_retries=0, http_client=http_client),
                instructions=(NATURAL_SPEECH + "用适合儿童听的自然中文口语回答，一到两句话，不超过70字。"
                              "直接针对用户最新一句话自然作答，结合历史对话上下文，不要复读上一轮回复。"
                              "根据请求用工具切换角色、做动作或读写当前用户的记忆。"
                              "根据工具结果回答，只有执行成功才能说已完成。\n" + state_brief),
                tools=[turn.switch_persona, turn.move_joint, turn.play_expression,
                       turn.remember_user_info, turn.recall_user_memory, turn.apply_emotion],
                user_id=turn.user_id, telemetry=False,
            )
            prompt = json.dumps(context, ensure_ascii=False)
            if turn.cloud_closed.is_set() or monotonic() >= turn.deadline:
                raise TimeoutError
            if self.runner is not None:
                output = self.runner(agent, prompt)
            elif history_messages:
                output = agent.run([*history_messages, Message(role="user", content=text)])
            else:
                output = agent.run(text)
        status = getattr(output, "status", None)
        if status in (RunStatus.error, RunStatus.cancelled) or str(status).lower() in ("error", "runstatus.error", "cancelled", "runstatus.cancelled"):
            raise RuntimeError(str(getattr(output, "content", "") or "云端模型连接失败"))
        reply = getattr(output, "content", output)
        if not isinstance(reply, str) or not reply.strip():
            raise ValueError("模型没有返回可播报文本")
        return spoken_text(reply).strip()

    def _local_action(self, turn, text, source="local_agent_fallback"):
        def call(tool, **args):
            return turn.call(tool, args, source=source)

        if match := _FAVORITE.search(text.strip()):
            value = match[1].strip()
            result = call("memory.remember", summary=f"喜欢{value}", key="喜好", value=value)
            return ("记住啦，你喜欢" + value + "！", 5) if result["ok"] else ("这条信息没有记下来。", 1)
        if "还记得我" in text or "我喜欢什么" in text:
            result = call("memory.recall", query="", top_k=3)
            memories = _memories(result)
            if not result["ok"]:
                return "我暂时读不到记忆，等会儿再试试吧。", 1
            return ("记得呀，" + memories[0] + "。", 5) if memories else ("我们刚认识，你喜欢什么呀？", 1)
        if match := _SWITCH.search(text):
            key = match[1]
            result = call("robot.switch_persona", persona=key)
            if result["ok"]:
                name = result["data"].get("name") or next((n for n, i in _PERSONAS.items() if i == key), key)
                return f"换好啦，我现在是{name}！", 4
            return "这次没能换好角色，再试一次吧。", 1
        for words, positions, line in _MOTIONS:
            if any(word in text for word in words):
                for channel, angle in positions:
                    if not call("robot.move_joint", channel=channel, angle=angle)["ok"]:
                        return "这个动作没做完，先歇一下吧。", 1
                return line, 4
        if any(word in text for word in ("喂食", "喂你", "喂猫", "喂小猫", "喂宠物")):
            result = call("bio.feed")
            return ("吃饱啦，谢谢你！", 5) if result["ok"] else ("这次没有吃到。", 1)
        for phrase, expression in _EXPRESSIONS.items():
            if phrase in text:
                result = call("robot.play_expression", expression=expression)
                return ("看我的表情！", _FACES.get(expression, 4)) if result["ok"] else ("这次没做好。", 1)

    def _local(self, turn, text):
        action = self._local_action(turn, text)
        if action:
            return action
        with self._companion_lock:
            engine = self.companion
            if engine is None:
                if turn.user_id not in self._companions:
                    self._companions[turn.user_id] = companion.Companion()
                engine = self._companions[turn.user_id]
            line, expression = engine.reply(text)
        return companion.LINES[line], _FACES.get(expression, 5)

    def _guard(self, text):
        audit = self.hub.call_tool("safety.audit_input", {"text": text}, source="agno_guard")
        if not audit["ok"]:
            data = audit.get("data", {})
            return {"blocked": True, "risk": data.get("risk", "blocked"),
                    "reply": data.get("reply", safety.LINES["pause"]), "face_id": 7,
                    "engine": "safety_guard", "tool_calls": []}

    def dispatch_live_intent(self, text, user_id):
        blocked = self._guard(text)
        if blocked:
            return blocked
        turn = _Turn(self.hub, user_id, float("inf"))
        notices = []
        face_id = 1
        # Split on command boundaries, preserving punctuation inside preferences.
        clauses = re.split(r"(?:[，,。；;、]\s*|然后|再帮我)(?=(?:请|帮我|给我)?"
                           r"(?:换|切换|变|记住|还记得|动|点|转|左看|右看|向|往|回中|喂|笑|做|来个|开心|惊讶))", text)
        for clause in clauses:
            action = self._local_action(turn, clause.strip(), source="live_agent")
            if action:
                line, face_id = action
                notices.append(line)
        return {"blocked": False, "action_notice": "".join(notices), "face_id": face_id,
                "tool_calls": turn.calls}

    async def respond(self, text: str, *, user_id: str, user_name: str, persona: dict,
                      emotion: dict, scene: str = "companion", timeout_s: float = 8.0) -> dict:
        blocked = self._guard(text)
        if blocked:
            return blocked
        turn = _Turn(self.hub, user_id, monotonic() + timeout_s)
        if self.runner is not None or self.api_key:
            try:
                reply = await asyncio.wait_for(asyncio.to_thread(
                    self._cloud, turn, text, user_name, persona, emotion, scene, timeout_s
                ), timeout=timeout_s)
                return {"blocked": False, "reply": spoken_text(reply)[:70], "face_id": _FACES.get(emotion.get("expression"), 5),
                        "engine": "agno", "tool_calls": list(turn.calls), "model": self.model}
            except Exception:
                # An unavailable upstream or unusable response leaves local skills operational.
                pass
            finally:
                turn.cloud_closed.set()
        reply, face_id = await asyncio.to_thread(self._local, turn, text)
        return {"blocked": False, "reply": spoken_text(reply)[:70], "face_id": face_id,
                "engine": "local_fallback", "tool_calls": list(turn.calls), "model": "local"}
