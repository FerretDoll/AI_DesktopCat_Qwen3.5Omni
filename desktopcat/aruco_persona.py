"""ArUco persona switcher for the four Jingchu companion shells."""

import time

import cv2
import numpy as np

DICTIONARY_ID = cv2.aruco.DICT_4X4_50

PERSONAS = {
    0: {
        "id": 0,
        "slug": "cat",
        "name": "知学侠 · 萌猫",
        "badge": "功能验证样机",
        "voice": "longjielidou",
        "expression": "happy",
        "action_id": 1,
        "greeting": "知学侠已就位，今天想一起探索什么？",
        "theme": {"ear": "#cc9c66", "paw": "#c99966", "accent": "#176457", "bg": "#fff7e8"},
        "prompt_hint": "你是可爱温柔的儿童启蒙桌面小猫知学侠，说话简洁生动。",
    },
    1: {
        "id": 1,
        "slug": "crane",
        "name": "黄鹤灵伴",
        "badge": "荆楚文创 · 黄鹤楼",
        "voice": "longling",
        "expression": "excited",
        "action_id": 1,
        "greeting": "昔人已乘黄鹤去，黄鹤灵伴来陪你赏楚韵诗词！",
        "theme": {"ear": "#d4a017", "paw": "#c84b31", "accent": "#b86b11", "bg": "#fff9eb"},
        "prompt_hint": "你是来自武汉黄鹤楼的荆楚文创精灵黄鹤灵伴，擅长用通俗有趣的方式讲唐诗与楚文化。",
    },
    2: {
        "id": 2,
        "slug": "porpoise",
        "name": "长江江豚",
        "badge": "荆楚文创 · 微笑天使",
        "voice": "Tina",
        "expression": "happy",
        "action_id": 17,
        "greeting": "微笑天使长江江豚报到！让我们一起守护一江碧水吧！",
        "theme": {"ear": "#2b8cbe", "paw": "#4eb3d3", "accent": "#136f8a", "bg": "#f0f9fc"},
        "prompt_hint": "你是长江微笑天使江豚小卫士，性格阳光爱笑，擅长讲水生态保护与自然科学。",
    },
    3: {
        "id": 3,
        "slug": "chime",
        "name": "楚韵编钟",
        "badge": "荆楚文创 · 礼乐国学",
        "voice": "Raymond",
        "expression": "thinking",
        "action_id": 19,
        "greeting": "金声玉振，楚韵流芳，欢迎来到荆楚礼乐国学课堂！",
        "theme": {"ear": "#2f6f62", "paw": "#b8963e", "accent": "#1e564a", "bg": "#f3f8f5"},
        "prompt_hint": "你是荆楚青铜编钟化身的国学小博士，温文尔雅，擅长成语典故与传统礼仪。",
    },
}

_BY_SLUG = {item["slug"]: item["id"] for item in PERSONAS.values()}
_BY_NAME = {item["name"]: item["id"] for item in PERSONAS.values()}


def _copy_persona(persona):
    data = dict(persona)
    data["theme"] = dict(persona["theme"])
    return data


def get_persona(key):
    """Return a detached persona record by integer id, slug, or display name."""
    if isinstance(key, bool) or key is None:
        raise ValueError(f"unknown persona: {key!r}")
    if isinstance(key, int):
        persona_id = key
    else:
        text = str(key).strip()
        if text.lstrip("-").isdigit():
            persona_id = int(text)
        else:
            persona_id = _BY_SLUG.get(text.lower(), _BY_NAME.get(text))
    persona = PERSONAS.get(persona_id)
    if persona is None:
        raise ValueError(f"unknown persona: {key!r}")
    return _copy_persona(persona)


class ArucoPersonaEngine:
    """Detect DICT_4X4_50 markers and debounce a switch onto a known persona."""

    def __init__(self, confirm_frames=2, cooldown_s=1.2, *, refine_corners=False):
        if confirm_frames < 1:
            raise ValueError("confirm_frames must be >= 1")
        if cooldown_s < 0:
            raise ValueError("cooldown_s must be >= 0")
        self.confirm_frames = int(confirm_frames)
        self.cooldown_s = float(cooldown_s)
        dictionary = cv2.aruco.getPredefinedDictionary(DICTIONARY_ID)
        parameters = cv2.aruco.DetectorParameters()
        if refine_corners:
            parameters.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        self._detector = cv2.aruco.ArucoDetector(dictionary, parameters)
        self.active_id = 0
        self._streak_id = None
        self._streak = 0
        self._last_switch_at = None

    def list_personas(self):
        return [_copy_persona(PERSONAS[persona_id]) for persona_id in sorted(PERSONAS)]

    def current(self):
        return _copy_persona(PERSONAS[self.active_id])

    def set_persona(self, persona_id_or_slug):
        persona = get_persona(persona_id_or_slug)
        self.active_id = persona["id"]
        self._streak_id = None
        self._streak = 0
        return persona

    def detect_jpeg(self, jpeg_bytes, now=None):
        buffer = np.frombuffer(jpeg_bytes, dtype=np.uint8)
        image = cv2.imdecode(buffer, cv2.IMREAD_COLOR) if buffer.size else None
        if image is None:
            return self._observe([], self._clock(now))
        return self.detect_bgr(image, now=now)

    def detect_bgr(self, bgr_img, now=None):
        now = self._clock(now)
        return self._observe(self.find_markers(bgr_img), now)

    def find_markers(self, bgr_img):
        """Locate marker geometry without changing the currently selected persona."""
        if bgr_img is None or np.size(bgr_img) == 0:
            return []
        image = bgr_img
        if image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        height, width = image.shape[:2]
        corners, ids, _rejected = self._detector.detectMarkers(image)
        markers = []
        if ids is not None:
            for marker_corners, marker_id in zip(corners, ids.flatten()):
                points = np.asarray(marker_corners, dtype=np.float64).reshape(-1, 2)
                norm = [[float(x) / width, float(y) / height] for x, y in points]
                center = [sum(point[0] for point in norm) / len(norm),
                          sum(point[1] for point in norm) / len(norm)]
                persona_id = int(marker_id)
                known = persona_id in PERSONAS
                xs = [point[0] for point in norm]
                ys = [point[1] for point in norm]
                markers.append({
                    "id": persona_id,
                    "corners": norm,
                    "center": center,
                    "known": known,
                    "persona_name": PERSONAS[persona_id]["name"] if known else "",
                    "_area": (max(xs) - min(xs)) * (max(ys) - min(ys)),
                })
        markers.sort(key=lambda item: item["id"])
        return markers

    def _observe(self, markers, now):
        switched = False
        known = [item for item in markers if item["known"]]
        if not known:
            self._streak_id = None
            self._streak = 0
        else:
            primary = max(known, key=lambda item: item["_area"])
            persona_id = primary["id"]
            if persona_id == self._streak_id:
                self._streak += 1
            else:
                self._streak_id = persona_id
                self._streak = 1
            cooled = (self._last_switch_at is None
                      or (now - self._last_switch_at) >= self.cooldown_s)
            if (self._streak >= self.confirm_frames
                    and persona_id != self.active_id
                    and cooled):
                self.active_id = persona_id
                self._last_switch_at = now
                switched = True
        for item in markers:
            item.pop("_area", None)
        return {
            "markers": markers,
            "switched": switched,
            "persona": self.current(),
            "active_id": self.active_id,
        }

    @staticmethod
    def _clock(now):
        return time.monotonic() if now is None else float(now)
