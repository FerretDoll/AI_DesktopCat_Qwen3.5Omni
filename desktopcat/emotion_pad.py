"""Pleasure-Arousal-Dominance mood that eases back to a resting baseline."""

import math
import time

HALF_LIFE_S = 25.0
_LAMBDA = math.log(2.0) / HALF_LIFE_S
_HISTORY_LIMIT = 30

EVENTS = {
    "hand_wave": {"dp": 0.36, "da": 0.42, "dd": 0.06, "de": 0.12, "df": 0.05},
    "face_reunion": {"dp": 0.25, "da": 0.25, "dd": 0.10, "de": 0.10, "df": 0.16},
    "persona_switch": {"dp": 0.20, "da": 0.38, "dd": 0.14, "de": 0.11, "df": 0.04},
    "praise_correct": {"dp": 0.42, "da": 0.06, "dd": 0.18, "de": 0.08, "df": 0.12},
    "memory_recall": {"dp": 0.24, "da": 0.04, "dd": 0.05, "de": 0.04, "df": 0.14},
    "posture_alert": {"dp": -0.22, "da": 0.30, "dd": 0.24, "de": 0.06, "df": 0.0},
    "privacy_guard": {"dp": -0.30, "da": 0.20, "dd": 0.48, "de": 0.05, "df": -0.04},
    "idle_decay": {"dp": -0.06, "da": -0.40, "dd": -0.08, "de": -0.16, "df": 0.0},
    "reset": {"reset": True},
}


def _clamp(value, low, high):
    return low if value < low else high if value > high else value


def interpret(p, a, d):
    """Map a PAD point onto a Chinese mood, a face, and servo scaling."""
    if p <= 0.0 and d >= 0.40 and a >= 0.08:
        label, expression = "严肃守护", "thinking"
    elif a <= -0.12:
        label, expression = "慵懒犯困", "sleepy"
    elif p <= 0.12 and a >= 0.18 and d >= 0.22:
        label, expression = "关切提醒", "surprise"
    elif p >= 0.40 and a >= 0.28:
        label, expression = "愉悦兴奋", "excited"
    elif p >= 0.32 and a < 0.30:
        label, expression = "温暖开心", "happy"
    elif a >= 0.22 and p >= 0.12:
        label, expression = "好奇专注", "listening"
    else:
        label, expression = "平静惬意", "listening"
    motion_gain = _clamp(0.95 + 0.30 * a, 0.65, 1.25)
    speed_scale = _clamp(1.025 + 0.22 * a + 0.055 * p, 0.75, 1.30)
    return label, expression, motion_gain, speed_scale


class PADEmotionEngine:
    """Continuous PAD state with a 25s half-life toward the resting point."""

    p0 = 0.15
    a0 = 0.05
    d0 = 0.10
    energy0 = 0.50
    affinity0 = 0.42
    half_life_s = HALF_LIFE_S

    def __init__(self):
        self.p = self.p0
        self.a = self.a0
        self.d = self.d0
        self.energy = self.energy0
        self.affinity = self.affinity0
        self.history = []
        self._event = ""
        self._note = ""
        self._t = None

    def tick(self, now=None):
        self._advance(now)
        return self.snapshot()

    def apply_event(self, event_name, note="", now=None):
        spec = EVENTS.get(event_name)
        if spec is None:
            raise KeyError(event_name)
        self._advance(now)
        if spec.get("reset"):
            self.p, self.a, self.d = self.p0, self.a0, self.d0
            self.energy, self.affinity = self.energy0, self.affinity0
        else:
            self._impulse(spec["dp"], spec["da"], spec["dd"], spec.get("de", 0.0), spec.get("df", 0.0))
        self._event = event_name
        self._note = note
        self._remember(event_name)
        return self.snapshot()

    def apply_delta(self, dp, da, dd, label="", note="", now=None):
        self._advance(now)
        self._impulse(dp, da, dd, 0.05 * da, 0.04 * dp)
        self._event = label or "delta"
        self._note = note
        self._remember(self._event)
        return self.snapshot()

    def snapshot(self, now=None):
        if now is not None or self._t is None:
            self._advance(now)
        label, expression, motion_gain, speed_scale = interpret(self.p, self.a, self.d)
        return {
            "p": self.p,
            "a": self.a,
            "d": self.d,
            "energy": self.energy,
            "affinity": self.affinity,
            "baseline": {"p": self.p0, "a": self.a0, "d": self.d0},
            "label": label,
            "expression": expression,
            "motion_gain": motion_gain,
            "speed_scale": speed_scale,
            "event": self._event,
            "note": self._note,
            "history": [dict(item) for item in self.history],
        }

    def _impulse(self, dp, da, dd, de, df):
        self.p = _clamp(self.p + float(dp), -1.0, 1.0)
        self.a = _clamp(self.a + float(da), -1.0, 1.0)
        self.d = _clamp(self.d + float(dd), -1.0, 1.0)
        self.energy = _clamp(self.energy + float(de), 0.0, 1.0)
        self.affinity = _clamp(self.affinity + float(df), 0.0, 1.0)

    def _advance(self, now):
        current = time.monotonic() if now is None else float(now)
        if self._t is None:
            self._t = current
            return
        elapsed = current - self._t
        if elapsed <= 0:
            return
        factor = math.exp(-_LAMBDA * elapsed)
        self.p = self.p0 + (self.p - self.p0) * factor
        self.a = self.a0 + (self.a - self.a0) * factor
        self.d = self.d0 + (self.d - self.d0) * factor
        self.energy = self.energy0 + (self.energy - self.energy0) * factor
        self.affinity = self.affinity0 + (self.affinity - self.affinity0) * factor
        self._t = current

    def _remember(self, event):
        label, _expression, _motion, _speed = interpret(self.p, self.a, self.d)
        self.history.append({
            "t": self._t,
            "p": self.p,
            "a": self.a,
            "d": self.d,
            "label": label,
            "event": event,
        })
        if len(self.history) > _HISTORY_LIMIT:
            del self.history[:-_HISTORY_LIMIT]
