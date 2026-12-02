import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from desktopcat.face_identity import CONFIDENCE_THRESHOLD, ROOT, FaceIdentityEngine


YU_NET = ROOT / '.models' / 'face_detection_yunet_2023mar.onnx'
S_FACE = ROOT / '.models' / 'face_recognition_sface_2021dec.onnx'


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

    def _load_yunet(self, models_dir):
        # Synthetic fixtures provide their own boxes, regardless of installed models.
        pass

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
                {'user_id': self.left_id, 'name': '甲同学', 'samples': 3, 'embedding_count': 0,
                 'role': 'owner', 'is_owner': True, 'is_family': False},
                {'user_id': self.top_id, 'name': '乙同学', 'samples': 3, 'embedding_count': 0,
                 'role': 'family', 'is_owner': False, 'is_family': True},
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

    def test_simultaneous_multi_face_recognition_and_sqlite_persistence(self):
        class TwoFaceEngine(FaceIdentityEngine):
            def _detect_faces(self, bgr):
                return [(0, 0, 100, 100), (100, 0, 100, 100)]

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'faces.db'
            first = TwoFaceEngine(db_path=db)
            uid_a = first.enroll_arrays('甲同学', self.left)['user_id']
            uid_b = first.enroll_arrays('乙同学', self.top)['user_id']
            first.close()

            reopened = TwoFaceEngine(db_path=db)
            try:
                self.assertEqual([u['name'] for u in reopened.list_users()], ['甲同学', '乙同学'])
                combined = np.hstack([self.left[0], self.top[0]])
                frame = jpeg_of(combined)
                f1 = reopened.detect_and_track(frame)
                self.assertEqual(len(f1['faces']), 2)
                self.assertEqual({item['user_id'] for item in f1['faces']}, {uid_a, uid_b})
                self.assertTrue(all(not item['confirmed'] for item in f1['faces']))

                f2 = reopened.detect_and_track(frame)
                self.assertEqual({item['name'] for item in f2['faces']}, {'甲同学', '乙同学'})
                self.assertTrue(all(item['confirmed'] for item in f2['faces']))
                self.assertEqual({f['role'] for f in f2['faces']}, {'owner', 'family'})
                self.assertEqual(f2['role'], f2['faces'][0]['role'])

                self.assertEqual(reopened.delete_user(uid_a), {'ok': True, 'removed': 1})
            finally:
                reopened.close()

            after_delete = TwoFaceEngine(db_path=db)
            try:
                self.assertEqual([u['user_id'] for u in after_delete.list_users()], [uid_b])
            finally:
                after_delete.close()

    def test_old_database_migrates_and_reenrollment_keeps_id_and_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'faces.db'
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE enrolled_faces (user_id TEXT PRIMARY KEY, name TEXT NOT NULL, '
                           'samples_blob BLOB NOT NULL, sample_count INTEGER NOT NULL, created_at REAL NOT NULL)')
                sample = cv2.equalizeHist(self.left[0])
                db.execute('INSERT INTO enrolled_faces VALUES (?,?,?,?,?)', ('legacy', '旧主人', sample.tobytes(), 1, 10))
            engine = FaceIdentityEngine(db_path=path)
            self.assertTrue(engine.list_users()[0]['is_owner'])
            with patch.object(engine, '_detect_faces', return_value=[(0, 0, 100, 100)]):
                self.assertEqual(engine.detect_and_track(jpeg_of(self.left[0]))['user_id'], 'legacy')
            updated = engine.enroll_arrays('新称呼', [self.left[0]], role='family')
            self.assertEqual((updated['user_id'], updated['updated'], updated['matched_by']), ('legacy', True, 'biometric'))
            rechecked = engine.enroll_arrays(' 新称呼 ', [self.top[0]])
            self.assertTrue(rechecked['updated'])
            self.assertEqual(rechecked['matched_by'], 'name')
            self.assertEqual(rechecked['role'], 'family')
            engine.close()
            reopened = FaceIdentityEngine(db_path=path)
            self.addCleanup(reopened.close)
            self.assertEqual([(u['user_id'], u['name'], u['role']) for u in reopened.list_users()],
                             [('legacy', '新称呼', 'family')])

    def test_jpeg_reenrollment_updates_the_same_profile(self):
        picture = jpeg_of(self.left[0])
        before = self.engine.enroll_jpegs('第一次称呼', [picture], role='family')
        after = self.engine.enroll_jpegs('改过的称呼', [picture])
        self.assertEqual((after['user_id'], after['role'], after['updated']),
                         (before['user_id'], 'family', True))
        self.assertEqual(len(self.engine.list_users()), 2)


class FaceQualityAndModelsTests(unittest.TestCase):
    def test_missing_models_and_quality_filter_with_best_frame_fallback(self):
        with tempfile.TemporaryDirectory() as path:
            engine = FaceIdentityEngine(models_dir=path)
            self.assertEqual(engine.backend, 'haar+lbph')
            good = texture('left')
            blurred = cv2.GaussianBlur(good, (31, 31), 10)
            tiny = cv2.resize(good, (35, 35))
            with patch.object(engine, '_detect_faces', side_effect=lambda bgr: [(0, 0, *bgr.shape[:2][::-1])]):
                samples = engine.enroll_jpegs('左转', [jpeg_of(blurred), jpeg_of(good), jpeg_of(tiny), jpeg_of(good)])
                self.assertEqual((samples['samples'], samples['accepted_samples']), (2, 2))
                engine.delete_user()
                soft = cv2.GaussianBlur(texture('top'), (31, 31), 10)
                rescued = engine.enroll_jpegs('模糊帧', [jpeg_of(np.full((100, 100), 120, np.uint8)), jpeg_of(soft)])
                self.assertEqual((rescued['samples'], rescued['accepted_samples']), (1, 1))
                self.assertEqual(engine.detect_and_track(jpeg_of(soft))['user_id'], rescued['user_id'])

    def test_sface_uses_multiple_views_and_rejects_ambiguous_match(self):
        engine = FullFrameEngine()
        a, b, side = np.eye(128, dtype=np.float32)[:3]
        first = engine._add_user('甲', [texture('left')], embeddings=[a])
        second = engine._add_user('乙', [texture('top')], embeddings=[b])
        self.assertEqual(engine._deep_match(a, .363)[0], first['user_id'])
        self.assertEqual(engine._deep_match(b, .363)[0], second['user_id'])
        self.assertEqual(engine._deep_match((a + b) / np.sqrt(2), .363)[0], '')
        engine._add_user('甲', [texture('left')], embeddings=[side])
        self.assertEqual(engine._deep_match(side, .363)[0], first['user_id'])

    @unittest.skipUnless(YU_NET.is_file() and S_FACE.is_file(), 'optional OpenCV Zoo models not installed')
    def test_real_models_load_align_and_persist_both_templates(self):
        row = np.array([15, 10, 110, 110, 45, 48, 91, 48, 67, 65, 49, 86, 87, 85, .99], dtype=np.float32)
        frame = jpeg_of(cv2.resize(texture('left'), (144, 144)))
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'profiles.sqlite'
            models = YU_NET.parent
            engine = FaceIdentityEngine(models_dir=models, db_path=db)
            self.assertEqual(engine.backend, 'yunet+sface')
            self.assertEqual(engine._detect_faces(np.zeros((270, 480, 3), np.uint8)), [])
            with patch.object(engine, '_detect_faces', return_value=[row]):
                enrolled = engine.enroll_jpegs('深度档案', [frame, frame])
                renamed = engine.enroll_jpegs('新称呼', [frame])
                self.assertEqual((renamed['user_id'], renamed['embedding_count'], renamed['matched_by']),
                                 (enrolled['user_id'], 3, 'biometric'))
                self.assertTrue(renamed['updated'])
                seen = engine.detect_and_track(frame)
                self.assertEqual((seen['user_id'], seen['match_metric']), (renamed['user_id'], 'cosine'))
            engine.close()
            with sqlite3.connect(db) as conn:
                size, crop_size = conn.execute('SELECT length(embeddings_blob), length(samples_blob) FROM enrolled_faces').fetchone()
                self.assertEqual((size, crop_size), (3 * 128 * 4, 3 * 100 * 100))
            reopened = FaceIdentityEngine(models_dir=models, db_path=db)
            self.addCleanup(reopened.close)
            with patch.object(reopened, '_detect_faces', return_value=[row]):
                self.assertEqual(reopened.detect_and_track(frame)['user_id'], renamed['user_id'])
                self.assertAlmostEqual(float(np.linalg.norm(reopened._users[renamed['user_id']]['embeddings'][0])), 1)
            fallback = FaceIdentityEngine(models_dir=Path(tmp) / 'no-models', db_path=db)
            self.addCleanup(fallback.close)
            with patch.object(fallback, '_detect_faces', return_value=[row[:4]]):
                seen = fallback.detect_and_track(frame)
                self.assertEqual((seen['backend'], seen['match_metric'], seen['user_id']),
                                 ('haar+lbph', 'lbph', renamed['user_id']))
            yunet_only = Path(tmp) / 'yunet'
            yunet_only.mkdir()
            (yunet_only / YU_NET.name).symlink_to(YU_NET)
            self.assertEqual(FaceIdentityEngine(models_dir=yunet_only).backend, 'yunet+lbph')


if __name__ == '__main__':
    unittest.main()
