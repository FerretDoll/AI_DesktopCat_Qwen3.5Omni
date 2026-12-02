import unittest

import cv2
import numpy as np

from desktopcat.face_identity import CONFIDENCE_THRESHOLD, FaceIdentityEngine


def texture(kind, noise=0, seed=0):
    image = np.zeros((100, 100), np.uint8)
    rng = np.random.default_rng(seed)
    if kind == 'left':
        image[:, :50] = 220
        image[:, 50:] = 40
        for y in range(0, 100, 8):
            band = image[y:y + 3, :].astype(np.int16) + 30
            image[y:y + 3, :] = np.clip(band, 0, 255)
        image[20:35, 20:40] = 180
        image[20:35, 60:80] = 180
        image[60:75, 30:70] = 90
    elif kind == 'top':
        image[:50, :] = 200
        image[50:, :] = 30
        for x in range(0, 100, 7):
            band = image[:, x:x + 2].astype(np.int16) + 40
            image[:, x:x + 2] = np.clip(band, 0, 255)
        image[15:30, 15:35] = 60
        image[15:30, 65:85] = 250
        image[70:88, 25:75] = 140
    else:
        yy, xx = np.mgrid[0:100, 0:100]
        image[:] = ((xx * 3 + yy * 5) % 17) * 12 + 20
        image[10:90, 10:30] = 250
        image[30:70, 40:90] = 10
    if noise:
        jitter = rng.integers(-noise, noise + 1, image.shape)
        image = np.clip(image.astype(np.int16) + jitter, 0, 255).astype(np.uint8)
    return image


def jpeg_of(gray, quality=95):
    bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    ok, encoded = cv2.imencode('.jpg', bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError('jpeg encode failed')
    return encoded.tobytes()


class FullFrameEngine(FaceIdentityEngine):
    """Feed a known crop without depending on a photographed face."""

    def __init__(self, box=None):
        super().__init__()
        self.box = box

    def _detect_faces(self, bgr):
        if self.box is not None:
            return [self.box(bgr) if callable(self.box) else self.box]
        height, width = bgr.shape[:2]
        return [(0, 0, width, height)]


class FaceIdentityTests(unittest.TestCase):
    def setUp(self):
        self.engine = FullFrameEngine()
        self.left = [texture('left', noise, seed) for noise, seed in ((0, 1), (2, 2), (4, 3))]
        self.top = [texture('top', noise, seed) for noise, seed in ((0, 1), (2, 2), (4, 3))]
        enrolled_left = self.engine.enroll_arrays('甲同学', self.left)
        enrolled_top = self.engine.enroll_arrays('乙同学', self.top)
        self.left_id = enrolled_left['user_id']
        self.top_id = enrolled_top['user_id']
        self.assertRegex(self.left_id, r'^u_[0-9a-f]{8}$')
        self.assertRegex(self.top_id, r'^u_[0-9a-f]{8}$')
        self.assertNotEqual(self.left_id, self.top_id)
        self.assertEqual(enrolled_left['samples'], 3)
        self.assertEqual(enrolled_left['backend'], 'haar+lbph')
        self.assertEqual(
            self.engine.list_users(),
            [
                {'user_id': self.left_id, 'name': '甲同学', 'samples': 3},
                {'user_id': self.top_id, 'name': '乙同学', 'samples': 3},
            ],
        )

    def track(self, gray, angles=(90, 90)):
        return self.engine.detect_and_track(jpeg_of(gray), current_angles=angles)

    def test_lbph_distinguishes_two_textures_and_confirms_on_second_frame(self):
        first = self.track(self.left[0])
        self.assertEqual(first['user_id'], self.left_id)
        self.assertEqual(first['name'], '甲同学')
        self.assertLess(first['confidence'], CONFIDENCE_THRESHOLD)
        self.assertFalse(first['confirmed'])

        second = self.track(self.left[0])
        self.assertEqual(second['user_id'], self.left_id)
        self.assertTrue(second['confirmed'])

        other = self.track(self.top[0])
        self.assertEqual(other['user_id'], self.top_id)
        self.assertEqual(other['name'], '乙同学')
        self.assertLess(other['confidence'], CONFIDENCE_THRESHOLD)
        self.assertFalse(other['confirmed'])
        again = self.track(self.top[0])
        self.assertTrue(again['confirmed'])
        self.assertEqual(again['user_id'], self.top_id)

    def test_unknown_texture_is_rejected(self):
        stranger = texture('diagonal', noise=1, seed=9)
        seen = self.track(stranger)
        self.assertEqual(seen['name'], '新朋友')
        self.assertEqual(seen['user_id'], '')
        self.assertFalse(seen['confirmed'])
        self.assertGreaterEqual(seen['confidence'], CONFIDENCE_THRESHOLD)

    def test_follow_angles_match_hand_tracking_formula(self):
        def box(bgr):
            return (260, 160, 80, 80)

        engine = FullFrameEngine(box)
        frame = jpeg_of(np.full((400, 400), 128, np.uint8))
        seen = engine.detect_and_track(frame, current_angles=(90, 90))
        self.assertTrue(seen['detected'])
        self.assertAlmostEqual(seen['center'][0], 0.75)
        self.assertAlmostEqual(seen['center'][1], 0.5)
        self.assertEqual(seen['angles'], {'yaw': 83, 'pitch': 90})

        up_engine = FullFrameEngine((160, 40, 80, 80))   # cy = 0.2 -> face UP -> pitch > 90
        down_engine = FullFrameEngine((160, 280, 80, 80))  # cy = 0.8 -> face DOWN -> pitch < 90
        self.assertGreater(up_engine.detect_and_track(frame, current_angles=(90, 90))['angles']['pitch'], 90)
        self.assertLess(down_engine.detect_and_track(frame, current_angles=(90, 90))['angles']['pitch'], 90)

    def test_delete_one_user_then_clear_everyone(self):
        removed = self.engine.delete_user(self.left_id)
        self.assertEqual(removed, {'ok': True, 'removed': 1})
        self.assertEqual([item['user_id'] for item in self.engine.list_users()], [self.top_id])

        kept = self.track(self.top[0])
        self.assertEqual(kept['user_id'], self.top_id)
        self.assertLess(kept['confidence'], CONFIDENCE_THRESHOLD)
        forgotten = self.track(self.left[0])
        self.assertEqual(forgotten['name'], '新朋友')
        self.assertGreaterEqual(forgotten['confidence'], CONFIDENCE_THRESHOLD)

        cleared = self.engine.delete_user()
        self.assertEqual(cleared['ok'], True)
        self.assertEqual(self.engine.list_users(), [])
        blank = self.track(self.top[0])
        self.assertEqual(blank['name'], '新朋友')
        self.assertEqual(blank['user_id'], '')
        self.assertIsNone(blank['confidence'])

    def test_enroll_without_a_face_raises(self):
        engine = FaceIdentityEngine()
        frame = jpeg_of(np.full((180, 240), 128, np.uint8))
        with self.assertRaises(ValueError) as caught:
            engine.enroll('评委老师', [frame, frame])
        self.assertEqual(str(caught.exception), '画面中未检测到清晰人脸，请正对镜头后重试')
        self.assertEqual(engine.list_users(), [])

    def test_explicit_user_id_is_kept_and_a_fresh_engine_does_not_reuse_it(self):
        chosen = FullFrameEngine().enroll_arrays('丙同学', self.left, user_id='u1')
        self.assertEqual(chosen['user_id'], 'u1')
        fresh = FullFrameEngine().enroll_arrays('丁同学', self.top)
        self.assertRegex(fresh['user_id'], r'^u_[0-9a-f]{8}$')
        self.assertNotEqual(fresh['user_id'], 'u1')


if __name__ == '__main__':
    unittest.main()
