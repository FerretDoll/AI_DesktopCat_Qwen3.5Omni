"""Proactive greetings: stranger small-talk and quiet-time check-ins.

The engine only decides when to speak and what to say. It does not store
audio, faces, or long-term memory.
"""

import re
import time

STRANGER_PROMPT = "咦，你好呀！我好像是第一次见到你，请问怎么称呼你，平时最喜欢什么呢？"
STUDY_REPLY_HINT = "专注"

_NAME_PATTERNS = (
    re.compile(r"(?:我叫|我的名字是|我名字是|名字是)\s*([A-Za-z0-9\u4e00-\u9fff·]{1,12})"),
    re.compile(r"(?:请叫我|叫我|称呼我为|称呼我|称呼是)\s*([A-Za-z0-9\u4e00-\u9fff·]{1,12})"),
    re.compile(r"(?:我是)\s*([A-Za-z0-9\u4e00-\u9fff·]{1,12})"),
)
_INTEREST_PATTERN = re.compile(r"(?:我)?(?:最)?喜欢\s*([^，,。！!？?\n；;]{1,24})")
_NAME_TAIL = re.compile(r"(就行了|就可以了|就好了|就行|就可以|好了|吧|呀|啊|哦|呢|哈|了|的)+$")
_INTEREST_TAIL = re.compile(r"(就行了|就可以了|呀|啊|哦|呢|吧|了|的)+$")
_NON_INTRO = re.compile(r"[？?]|(?:什么|哪里|在哪|怎么|谁|吗|为何|何时|几岁|多少)|我叫你")


def _now(now):
    return time.time() if now is None else float(now)


def _clean_name(raw):
    name = _NAME_TAIL.sub("", raw.strip())
    name = name.split("喜欢", 1)[0]
    return name.strip(" ，,。！？、")


def _clean_interest(raw):
    interest = raw.strip()
    interest = _INTEREST_TAIL.sub("", interest)
    return interest.strip(" ，,。！？、")


def _parse_intro(text):
    source = "" if text is None else str(text).strip()
    if _NON_INTRO.search(source):
        return "", ""
    name = ""
    for pattern in _NAME_PATTERNS:
        match = pattern.search(source)
        if match:
            name = _clean_name(match.group(1))
            if name:
                break
    if not name:
        compact = re.sub(r"[\s，,。！？、]", "", source)
        if compact and "喜欢" not in compact and 1 <= len(compact) <= 6:
            name = _clean_name(compact)
    interest = ""
    found = _INTEREST_PATTERN.search(source)
    if found:
        interest = _clean_interest(found.group(1))
    return name, interest


def _confirm_reply(name, interest):
    if name and interest:
        return f"你好呀，{name}！我记住啦，你喜欢{interest}。很高兴认识你！"
    if name:
        return f"你好呀，{name}！很高兴认识你，以后我就这样称呼你。"
    if interest:
        return f"原来你喜欢{interest}呀，我记住啦。很高兴认识你！"
    return "好呀，很高兴认识你！有空再告诉我怎么称呼你吧。"


def _idle_prompt(scene, persona_name):
    name = persona_name.strip() if isinstance(persona_name, str) and persona_name.strip() else "知学侠"
    key = str(scene or "companion").strip().lower()
    if key in {"study", "learn", "learning", "focus", "课堂", "学习", "专注"}:
        prompt = (
            f"{name}一直在旁边陪着你。专注学习的时候不用着急说话，"
            "保持专注就好，你已经做得很棒啦。"
        )
        return "study", prompt
    prompt = f"{name}想和你说说话。要不要一起聊聊荆楚文创，或者玩一轮成语接龙？"
    return "companion", prompt


class ProactiveEngine:
    """Stranger greeting and idle check-in, with cooldowns against nagging."""

    def __init__(self, stranger_frames=3, stranger_cooldown_s=35.0, idle_prompt_s=28.0,
                 idle_cooldown_s=28.0):
        self.stranger_frames = int(stranger_frames)
        self.stranger_cooldown_s = float(stranger_cooldown_s)
        self.idle_prompt_s = float(idle_prompt_s)
        self.idle_cooldown_s = float(idle_cooldown_s)
        self.awaiting_intro = False
        self._stranger_streak = 0
        self._last_stranger_greet_at = None
        self._last_idle_at = None
        self._last_interaction_at = time.time()

    def note_interaction(self, now=None) -> dict:
        self._last_interaction_at = _now(now)
        return {"ok": True, "at": self._last_interaction_at}

    def is_awaiting_intro(self) -> bool:
        return bool(self.awaiting_intro)

    def cancel_intro(self) -> dict:
        self.awaiting_intro = False
        return {"ok": True, "awaiting_intro": False}

    def reset(self, now=None) -> dict:
        self.awaiting_intro = False
        self._stranger_streak = 0
        self._last_stranger_greet_at = None
        self._last_idle_at = None
        self._last_interaction_at = _now(now)
        return {"ok": True}

    def on_vision_face(self, face_res: dict, *, now=None) -> dict | None:
        now = _now(now)
        detected = bool(face_res.get("detected")) if isinstance(face_res, dict) else False
        user_id = face_res.get("user_id") if isinstance(face_res, dict) else None
        if not detected or user_id:
            self._stranger_streak = 0
            return None
        self._stranger_streak += 1
        if self._stranger_streak < self.stranger_frames:
            return None
        if self.awaiting_intro:
            return None
        if (self._last_stranger_greet_at is not None
                and now - self._last_stranger_greet_at < self.stranger_cooldown_s):
            return None
        self.awaiting_intro = True
        self._last_stranger_greet_at = now
        self._stranger_streak = 0
        return {
            "triggered": True,
            "kind": "stranger_greeting",
            "prompt": STRANGER_PROMPT,
            "face_id": 2,
        }

    def consume_intro_reply(self, text: str) -> dict:
        if not self.awaiting_intro:
            return {"handled": False, "name": "", "interest": "", "reply": ""}
        name, interest = _parse_intro(text)
        if not (name or interest):
            return {"handled": False, "name": "", "interest": "", "reply": ""}
        self.awaiting_intro = False
        return {
            "handled": True,
            "name": name,
            "interest": interest,
            "reply": _confirm_reply(name, interest),
        }

    def check_idle(self, *, now=None, scene="companion", persona_name="知学侠") -> dict | None:
        now = _now(now)
        if self._last_interaction_at is None:
            self._last_interaction_at = now
            return None
        if self.awaiting_intro:
            return None
        quiet = now - self._last_interaction_at
        if quiet < self.idle_prompt_s:
            return None
        if (self._last_idle_at is not None
                and self._last_idle_at >= self._last_interaction_at
                and now - self._last_idle_at < self.idle_cooldown_s):
            return None
        scene_name, prompt = _idle_prompt(scene, persona_name)
        self._last_idle_at = now
        return {
            "triggered": True,
            "kind": "idle_care",
            "scene": scene_name,
            "persona_name": persona_name if isinstance(persona_name, str) and persona_name.strip() else "知学侠",
            "prompt": prompt,
        }
