import unittest

from desktopcat.emotion_pad import EVENTS, HALF_LIFE_S, PADEmotionEngine, interpret

EXPRESSIONS = {"happy", "excited", "listening", "surprise", "thinking", "sleepy"}
LABELS = {"愉悦兴奋", "温暖开心", "好奇专注", "关切提醒", "严肃守护", "平静惬意", "慵懒犯困"}


class PADEmotionTests(unittest.TestCase):
    def test_axes_clamp_to_unit_interval(self):
        engine = PADEmotionEngine()
        high = engine.apply_delta(5, 4, 3, label="surge", now=0)
        self.assertEqual((high["p"], high["a"], high["d"]), (1.0, 1.0, 1.0))
        self.assertLessEqual(high["energy"], 1.0)
        self.assertLessEqual(high["affinity"], 1.0)
        low = engine.apply_delta(-5, -4, -3, label="drop", now=1)
        self.assertEqual((low["p"], low["a"], low["d"]), (-1.0, -1.0, -1.0))
        self.assertGreaterEqual(low["energy"], 0.0)
        self.assertGreaterEqual(low["affinity"], 0.0)
        for _ in range(12):
            engine.apply_event("praise_correct", now=10)
            engine.apply_event("idle_decay", now=11)
        snap = engine.snapshot(now=11)
        self.assertTrue(-1.0 <= snap["p"] <= 1.0)
        self.assertTrue(-1.0 <= snap["a"] <= 1.0)
        self.assertTrue(-1.0 <= snap["d"] <= 1.0)
        self.assertTrue(0.0 <= snap["energy"] <= 1.0)
        self.assertTrue(0.0 <= snap["affinity"] <= 1.0)

    def test_event_directions_and_labels(self):
        self.assertEqual(set(EVENTS), {
            "hand_wave", "face_reunion", "persona_switch", "praise_correct",
            "memory_recall", "posture_alert", "privacy_guard", "idle_decay", "reset",
        })
        resting = PADEmotionEngine().snapshot(now=0)
        self.assertEqual((resting["p"], resting["a"], resting["d"]), (0.15, 0.05, 0.10))
        self.assertEqual(resting["label"], "平静惬意")

        def impulse(name):
            return PADEmotionEngine().apply_event(name, note="demo", now=0)

        wave = impulse("hand_wave")
        self.assertGreater(wave["p"], 0.15)
        self.assertGreater(wave["a"], 0.05)
        self.assertEqual(wave["label"], "愉悦兴奋")
        self.assertEqual(wave["expression"], "excited")
        reunion = impulse("face_reunion")
        self.assertAlmostEqual(reunion["p"], 0.40)
        self.assertAlmostEqual(reunion["a"], 0.30)
        self.assertEqual(reunion["label"], "愉悦兴奋")
        self.assertEqual(impulse("persona_switch")["label"], "好奇专注")
        self.assertEqual(impulse("praise_correct")["label"], "温暖开心")
        self.assertGreater(impulse("praise_correct")["p"], 0.15)
        self.assertEqual(impulse("memory_recall")["label"], "温暖开心")
        posture = impulse("posture_alert")
        self.assertLess(posture["p"], 0.15)
        self.assertGreater(posture["a"], 0.05)
        self.assertGreater(posture["d"], 0.10)
        self.assertEqual(posture["label"], "关切提醒")
        guard = impulse("privacy_guard")
        self.assertLess(guard["p"], 0.15)
        self.assertGreater(guard["d"], 0.10)
        self.assertEqual(guard["label"], "严肃守护")
        idle = impulse("idle_decay")
        self.assertLess(idle["a"], 0.05)
        self.assertEqual(idle["label"], "慵懒犯困")
        self.assertEqual(idle["expression"], "sleepy")
        engine = PADEmotionEngine()
        engine.apply_delta(0.5, 0.5, 0.5, now=0)
        reset = engine.apply_event("reset", note="clear", now=1)
        self.assertEqual((reset["p"], reset["a"], reset["d"]), (engine.p0, engine.a0, engine.d0))
        self.assertEqual(reset["event"], "reset")
        self.assertEqual(reset["note"], "clear")
        self.assertEqual(reset["label"], "平静惬意")
        with self.assertRaises(KeyError):
            engine.apply_event("not-an-event", now=2)

    def test_half_life_returns_toward_baseline(self):
        engine = PADEmotionEngine()
        kicked = engine.apply_delta(0.8, 0.6, 0.4, now=0)
        self.assertAlmostEqual(kicked["p"], 0.95)
        mid = engine.tick(now=HALF_LIFE_S)
        self.assertAlmostEqual(mid["p"], engine.p0 + (0.95 - engine.p0) * 0.5, places=5)
        self.assertAlmostEqual(mid["a"], engine.a0 + (0.65 - engine.a0) * 0.5, places=5)
        self.assertAlmostEqual(mid["d"], engine.d0 + (0.50 - engine.d0) * 0.5, places=5)
        settled = engine.tick(now=HALF_LIFE_S * 16)
        self.assertAlmostEqual(settled["p"], engine.p0, places=3)
        self.assertAlmostEqual(settled["a"], engine.a0, places=3)
        self.assertAlmostEqual(settled["d"], engine.d0, places=3)
        self.assertEqual(settled["label"], "平静惬意")

    def test_motion_gain_and_expression_ranges(self):
        engine = PADEmotionEngine()
        samples = [engine.snapshot(now=0)]
        samples.append(engine.apply_delta(2, 2, 2, now=1))
        samples.append(engine.apply_delta(-4, -4, -4, now=2))
        for name in EVENTS:
            samples.append(PADEmotionEngine().apply_event(name, now=0))
        for state in samples:
            self.assertIn(state["label"], LABELS)
            self.assertIn(state["expression"], EXPRESSIONS)
            self.assertGreaterEqual(state["motion_gain"], 0.65)
            self.assertLessEqual(state["motion_gain"], 1.25)
            self.assertGreaterEqual(state["speed_scale"], 0.75)
            self.assertLessEqual(state["speed_scale"], 1.30)
        low_label, low_expr, low_gain, low_speed = interpret(-1, -1, -1)
        high_label, high_expr, high_gain, high_speed = interpret(1, 1, 1)
        self.assertEqual(low_expr, "sleepy")
        self.assertEqual(high_label, "愉悦兴奋")
        self.assertAlmostEqual(low_gain, 0.65)
        self.assertAlmostEqual(high_gain, 1.25)
        self.assertAlmostEqual(low_speed, 0.75)
        self.assertAlmostEqual(high_speed, 1.30)

    def test_history_keeps_the_latest_thirty_points(self):
        engine = PADEmotionEngine()
        self.assertEqual(engine.snapshot(now=0)["history"], [])
        for step in range(40):
            engine.apply_delta(0.01, 0.0, 0.0, label="nudge", now=step)
        history = engine.snapshot(now=39)["history"]
        self.assertEqual(len(history), 30)
        self.assertEqual(history[0]["t"], 10)
        self.assertEqual(history[-1]["t"], 39)
        self.assertEqual(history[-1]["event"], "nudge")
        self.assertEqual(set(history[-1]), {"t", "p", "a", "d", "label", "event"})
        self.assertIn(history[-1]["label"], LABELS)
        self.assertGreater(history[-1]["p"], history[0]["p"])


if __name__ == "__main__":
    unittest.main()
