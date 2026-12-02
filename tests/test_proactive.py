import unittest

from desktopcat.proactive import STRANGER_PROMPT, ProactiveEngine

STRANGER = {"detected": True, "user_id": ""}
KNOWN = {"detected": True, "user_id": "u1"}


def push_stranger(engine, now, frames=3):
    triggered = None
    for _ in range(frames):
        seen = engine.on_vision_face(STRANGER, now=now)
        if seen is not None:
            triggered = seen
    return triggered


class ProactiveTests(unittest.TestCase):
    def test_stranger_greeting_needs_three_frames_and_then_cools_down(self):
        engine = ProactiveEngine()
        self.assertIsNone(engine.on_vision_face(STRANGER, now=0.0))
        self.assertIsNone(engine.on_vision_face(STRANGER, now=0.1))
        greeted = engine.on_vision_face(STRANGER, now=0.2)
        self.assertEqual(greeted, {
            "triggered": True,
            "kind": "stranger_greeting",
            "prompt": STRANGER_PROMPT,
            "face_id": 2,
        })
        self.assertTrue(engine.is_awaiting_intro())
        self.assertIn("怎么称呼", greeted["prompt"])

        # Still in front of the camera, and still waiting for a name: do not stack another greeting.
        self.assertIsNone(push_stranger(engine, now=1.0))
        intro = engine.consume_intro_reply("我叫林老师，喜欢黄鹤楼诗词")
        self.assertTrue(intro["handled"])
        self.assertFalse(engine.is_awaiting_intro())

        # 35s have not elapsed since t=0.2.
        self.assertIsNone(push_stranger(engine, now=34.0))
        self.assertFalse(engine.is_awaiting_intro())
        again = push_stranger(engine, now=36.0)
        self.assertEqual(again["kind"], "stranger_greeting")
        self.assertEqual(again["face_id"], 2)

    def test_known_face_or_empty_frame_breaks_the_stranger_streak(self):
        engine = ProactiveEngine()
        self.assertIsNone(engine.on_vision_face(STRANGER, now=0))
        self.assertIsNone(engine.on_vision_face(STRANGER, now=0))
        self.assertIsNone(engine.on_vision_face(KNOWN, now=0))
        self.assertIsNone(engine.on_vision_face(STRANGER, now=0))
        self.assertIsNone(engine.on_vision_face({"detected": False, "user_id": ""}, now=0))
        self.assertIsNone(engine.on_vision_face(STRANGER, now=0))
        self.assertIsNone(engine.on_vision_face(STRANGER, now=0))
        greeted = engine.on_vision_face(STRANGER, now=0)
        self.assertEqual(greeted["kind"], "stranger_greeting")

    def test_intro_reply_extracts_name_and_interest(self):
        samples = [
            ("我叫林老师，喜欢黄鹤楼诗词", "林老师", "黄鹤楼诗词"),
            ("我是小明，我喜欢画画", "小明", "画画"),
            ("叫我小王就行", "小王", ""),
        ]
        for index, (text, name, interest) in enumerate(samples):
            engine = ProactiveEngine()
            self.assertEqual(engine.consume_intro_reply(text)["handled"], False)
            greeted = push_stranger(engine, now=float(index))
            self.assertIsNotNone(greeted)
            parsed = engine.consume_intro_reply(text)
            self.assertTrue(parsed["handled"])
            self.assertEqual(parsed["name"], name)
            self.assertEqual(parsed["interest"], interest)
            self.assertIn(name, parsed["reply"])
            if interest:
                self.assertIn(interest, parsed["reply"])
            self.assertFalse(engine.is_awaiting_intro())
            self.assertEqual(engine.consume_intro_reply(text)["handled"], False)

    def test_idle_care_waits_out_the_quiet_stretch_and_does_not_spam(self):
        engine = ProactiveEngine()
        engine.note_interaction(now=0)
        self.assertIsNone(engine.check_idle(now=10, scene="companion"))
        self.assertIsNone(engine.check_idle(now=27.9, persona_name="知学侠"))
        companion = engine.check_idle(now=28.0, scene="companion", persona_name="知学侠")
        self.assertEqual(companion["triggered"], True)
        self.assertEqual(companion["kind"], "idle_care")
        self.assertEqual(companion["scene"], "companion")
        self.assertIn("文创", companion["prompt"])
        self.assertIn("成语接龙", companion["prompt"])
        self.assertIn("知学侠", companion["prompt"])
        self.assertIsNone(engine.check_idle(now=40.0, scene="companion"))

        study = engine.check_idle(now=56.0, scene="study", persona_name="知学侠")
        self.assertEqual(study["scene"], "study")
        self.assertIn("专注", study["prompt"])
        self.assertIn("知学侠", study["prompt"])
        self.assertIsNone(engine.check_idle(now=70.0, scene="study"))

    def test_cancel_and_reset_drop_a_pending_intro(self):
        engine = ProactiveEngine()
        push_stranger(engine, now=0)
        self.assertTrue(engine.is_awaiting_intro())
        self.assertIsNone(engine.check_idle(now=100, scene="companion"))
        engine.cancel_intro()
        self.assertFalse(engine.is_awaiting_intro())
        engine.reset(now=5)
        self.assertIsNone(engine.on_vision_face(STRANGER, now=5))
        self.assertIsNone(engine.check_idle(now=6, scene="companion"))
        self.assertEqual(engine.consume_intro_reply("我是小明，我喜欢画画")["handled"], False)


if __name__ == "__main__":
    unittest.main()
