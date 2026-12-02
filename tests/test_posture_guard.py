import math
import unittest

import cv2
import numpy as np

from desktopcat.posture_guard import PostureGuardEngine


def run(guard, box, eyes=None, times=(0, 1, 2)):
    seen = None
    for moment in times:
        seen = guard.analyze_geometry(box, eyes=eyes, now=moment)
    return seen


class PostureGuardTests(unittest.TestCase):
    def test_too_close_alerts_only_after_three_frames(self):
        guard = PostureGuardEngine()
        box = [0.25, 0.20, 0.40, 0.30]
        first = guard.analyze_geometry(box, now=0)
        self.assertEqual(first['status'], 'good')
        self.assertFalse(first['alert_triggered'])
        self.assertGreater(first['metrics']['face_width_ratio'], 0.34)

        second = guard.analyze_geometry(box, now=1)
        self.assertFalse(second['alert_triggered'])
        self.assertEqual(second['status'], 'good')

        third = guard.analyze_geometry(box, now=2)
        self.assertEqual(third['status'], 'too_close')
        self.assertTrue(third['alert_triggered'])
        self.assertIn('近', third['message'])
        self.assertAlmostEqual(third['metrics']['face_width_ratio'], 0.40)
        self.assertEqual(third['face_box'], box)

    def test_single_frame_does_not_false_alarm(self):
        guard = PostureGuardEngine()
        seen = guard.analyze_geometry([0.20, 0.20, 0.50, 0.30], now=5)
        self.assertFalse(seen['alert_triggered'])
        self.assertEqual(seen['status'], 'good')
        self.assertTrue(seen['detected'])

    def test_eye_line_over_14_degrees_is_head_tilt(self):
        guard = PostureGuardEngine()
        box = [0.30, 0.25, 0.22, 0.28]
        eyes = [[0.34, 0.36], [0.52, 0.42]]
        expected = abs(math.degrees(math.atan2(0.06, 0.18)))
        self.assertGreater(expected, 14.0)
        seen = run(guard, box, eyes)
        self.assertEqual(seen['status'], 'head_tilt')
        self.assertTrue(seen['alert_triggered'])
        self.assertAlmostEqual(seen['metrics']['tilt_deg'], expected)
        self.assertEqual(seen['eye_centers'], eyes)
        self.assertIn('歪', seen['message'])
        self.assertLess(seen['metrics']['center_y'], 0.72)

    def test_low_head_is_slouch(self):
        guard = PostureGuardEngine()
        box = [0.32, 0.70, 0.20, 0.20]
        eyes = [[0.36, 0.78], [0.50, 0.78]]
        seen = run(guard, box, eyes)
        self.assertEqual(seen['status'], 'slouch')
        self.assertTrue(seen['alert_triggered'])
        self.assertGreater(seen['metrics']['center_y'], 0.72)
        self.assertAlmostEqual(seen['metrics']['tilt_deg'], 0.0)
        self.assertIn('趴', seen['message'])

    def test_alert_cooldown_blocks_repeat_for_eight_seconds(self):
        guard = PostureGuardEngine()
        box = [0.20, 0.20, 0.42, 0.30]
        third = run(guard, box)
        self.assertTrue(third['alert_triggered'])
        held = guard.analyze_geometry(box, now=2 + 7.9)
        self.assertEqual(held['status'], 'too_close')
        self.assertFalse(held['alert_triggered'])
        resumed = guard.analyze_geometry(box, now=2 + 8.0)
        self.assertTrue(resumed['alert_triggered'])

    def test_calibrate_retunes_too_close_ratio(self):
        guard = PostureGuardEngine()
        self.assertAlmostEqual(guard.calibrate(0.10)['too_close_ratio'], 0.24)
        self.assertAlmostEqual(guard.calibrate(0.50)['too_close_ratio'], 0.55)
        tuned = guard.calibrate(0.20)
        self.assertAlmostEqual(tuned['too_close_ratio'], 0.264)
        guard.reset()
        box = [0.30, 0.20, 0.30, 0.30]
        seen = run(guard, box)
        self.assertEqual(seen['status'], 'too_close')
        self.assertTrue(seen['alert_triggered'])

        fresh = PostureGuardEngine()
        before = run(fresh, box)
        self.assertEqual(before['status'], 'good')
        self.assertFalse(before['alert_triggered'])

    def test_blank_jpeg_is_absent_and_good_posture_counts_focus(self):
        guard = PostureGuardEngine()
        gray = np.full((180, 240), 128, np.uint8)
        ok, encoded = cv2.imencode('.jpg', cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR))
        self.assertTrue(ok)
        missing = guard.analyze_jpeg(encoded.tobytes(), now=1)
        self.assertFalse(missing['detected'])
        self.assertEqual(missing['status'], 'absent')
        self.assertIsNone(missing['face_box'])
        self.assertEqual(missing['eye_centers'], [])
        self.assertFalse(missing['alert_triggered'])

        guard.reset()
        near = [0.30, 0.30, 0.20, 0.20]
        guard.analyze_geometry(near, now=10)
        stayed = guard.analyze_geometry(near, now=12.5)
        self.assertEqual(stayed['status'], 'good')
        self.assertAlmostEqual(stayed['metrics']['focus_seconds'], 2.5)
        self.assertAlmostEqual(stayed['metrics']['center_y'], 0.40)


if __name__ == '__main__':
    unittest.main()
