import unittest

import cv2
import numpy as np

from desktopcat.aruco_persona import DICTIONARY_ID, PERSONAS, ArucoPersonaEngine, get_persona


def marker_image(marker_id, side=240, canvas=560, quality=82):
    dictionary = cv2.aruco.getPredefinedDictionary(DICTIONARY_ID)
    marker = cv2.aruco.generateImageMarker(dictionary, marker_id, side, borderBits=1)
    image = np.full((canvas, canvas, 3), 255, np.uint8)
    origin = (canvas - side) // 2
    image[origin:origin + side, origin:origin + side] = cv2.cvtColor(marker, cv2.COLOR_GRAY2BGR)
    ok, encoded = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("jpeg encode failed")
    return encoded.tobytes(), image


class ArucoPersonaTests(unittest.TestCase):
    def test_catalog_lookup_by_id_slug_and_name(self):
        self.assertEqual(set(PERSONAS), {0, 1, 2, 3})
        expected = {
            0: ("cat", "知学侠 · 萌猫", "longjielidou", 1, "happy"),
            1: ("crane", "黄鹤灵伴", "longling", 1, "excited"),
            2: ("porpoise", "长江江豚", "Tina", 17, "happy"),
            3: ("chime", "楚韵编钟", "Raymond", 19, "thinking"),
        }
        for persona_id, (slug, name, voice, action_id, expression) in expected.items():
            record = PERSONAS[persona_id]
            self.assertEqual(
                (record["slug"], record["name"], record["voice"], record["action_id"], record["expression"]),
                (slug, name, voice, action_id, expression),
            )
            self.assertEqual(set(record["theme"]), {"ear", "paw", "accent", "bg"})
            self.assertTrue(record["greeting"] and record["badge"] and record["prompt_hint"])
        self.assertEqual(get_persona("crane")["id"], 1)
        self.assertEqual(get_persona("CRANE")["name"], "黄鹤灵伴")
        self.assertEqual(get_persona("长江江豚")["slug"], "porpoise")
        self.assertEqual(get_persona("2")["action_id"], 17)
        copied = get_persona(0)
        copied["name"] = "changed"
        copied["theme"]["ear"] = "#000000"
        self.assertEqual(PERSONAS[0]["name"], "知学侠 · 萌猫")
        self.assertEqual(PERSONAS[0]["theme"]["ear"], "#cc9c66")
        with self.assertRaises(ValueError):
            get_persona("not-a-persona")

    def test_jpeg_and_bgr_recognition_of_known_and_unknown_markers(self):
        engine = ArucoPersonaEngine()
        for marker_id in (1, 2, 3, 42):
            jpeg, bgr = marker_image(marker_id)
            seen = (
                engine.detect_bgr(bgr, now=0),
                ArucoPersonaEngine().detect_jpeg(jpeg, now=0),
            )
            for result in seen:
                self.assertEqual([item["id"] for item in result["markers"]], [marker_id])
                marker = result["markers"][0]
                self.assertEqual(marker["known"], marker_id in PERSONAS)
                self.assertEqual(
                    marker["persona_name"],
                    PERSONAS[marker_id]["name"] if marker_id in PERSONAS else "",
                )
                self.assertEqual(len(marker["corners"]), 4)
                self.assertEqual(len(marker["center"]), 2)
                self.assertAlmostEqual(marker["center"][0], 0.5, delta=0.06)
                self.assertAlmostEqual(marker["center"][1], 0.5, delta=0.06)
                xs = [point[0] for point in marker["corners"]]
                ys = [point[1] for point in marker["corners"]]
                self.assertTrue(all(0.0 <= value <= 1.0 for value in xs + ys))
                self.assertAlmostEqual(max(xs) - min(xs), 240 / 560, delta=0.04)
                self.assertAlmostEqual(max(ys) - min(ys), 240 / 560, delta=0.04)

    def test_unknown_marker_never_switches(self):
        engine = ArucoPersonaEngine()
        _jpeg, bgr = marker_image(42)
        for step in range(5):
            result = engine.detect_bgr(bgr, now=step)
            self.assertFalse(result["switched"])
            self.assertEqual(result["active_id"], 0)
            self.assertEqual(result["persona"]["slug"], "cat")
            self.assertFalse(result["markers"][0]["known"])

    def test_confirm_frames_cooldown_and_flicker(self):
        engine = ArucoPersonaEngine(confirm_frames=2, cooldown_s=1.2)
        _jpeg, crane = marker_image(1)
        _jpeg, porpoise = marker_image(2)
        first = engine.detect_bgr(crane, now=10.0)
        self.assertFalse(first["switched"])
        self.assertEqual(first["active_id"], 0)
        self.assertEqual(first["markers"][0]["persona_name"], "黄鹤灵伴")
        second = engine.detect_bgr(crane, now=10.1)
        self.assertTrue(second["switched"])
        self.assertEqual(second["active_id"], 1)
        self.assertEqual(second["persona"]["slug"], "crane")
        self.assertEqual(second["persona"]["theme"]["accent"], "#b86b11")
        held = engine.detect_bgr(crane, now=10.2)
        self.assertFalse(held["switched"])
        self.assertEqual(held["active_id"], 1)

        early = engine.detect_bgr(porpoise, now=10.3)
        blocked = engine.detect_bgr(porpoise, now=10.4)
        self.assertFalse(early["switched"])
        self.assertFalse(blocked["switched"])
        self.assertEqual(engine.current()["id"], 1)
        released = engine.detect_bgr(porpoise, now=11.4)
        self.assertTrue(released["switched"])
        self.assertEqual(released["active_id"], 2)
        self.assertEqual(released["persona"]["voice"], "Tina")

        flicker = ArucoPersonaEngine(confirm_frames=2, cooldown_s=1.2)
        for step in range(6):
            frame = crane if step % 2 == 0 else porpoise
            result = flicker.detect_bgr(frame, now=step * 2.0)
            self.assertFalse(result["switched"])
        self.assertEqual(flicker.current()["slug"], "cat")

    def test_manual_switch_and_listing(self):
        engine = ArucoPersonaEngine()
        self.assertEqual(engine.current()["slug"], "cat")
        switched = engine.set_persona("chime")
        self.assertEqual(switched["id"], 3)
        self.assertEqual(switched["expression"], "thinking")
        self.assertEqual(engine.current()["name"], "楚韵编钟")
        self.assertEqual(engine.set_persona(0)["slug"], "cat")
        self.assertEqual(engine.set_persona("长江江豚")["action_id"], 17)
        listed = engine.list_personas()
        self.assertEqual([item["id"] for item in listed], [0, 1, 2, 3])
        listed[0]["theme"]["bg"] = "#000000"
        self.assertEqual(PERSONAS[0]["theme"]["bg"], "#fff7e8")
        with self.assertRaises(ValueError):
            engine.set_persona("missing")
        blank = engine.detect_jpeg(b"not-a-jpeg", now=0)
        self.assertEqual(blank["markers"], [])
        self.assertFalse(blank["switched"])
        self.assertEqual(blank["active_id"], 2)


if __name__ == "__main__":
    unittest.main()
