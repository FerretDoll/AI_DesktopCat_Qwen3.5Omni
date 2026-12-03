import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase

import cv2
import numpy as np
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from desktopcat.spectral import align
from desktopcat.spectral_scene import SCENES, SceneHead, SceneRecognition
from usb_test_server import create_app


def picture(seed):
    rng = np.random.default_rng(seed)
    image = np.full((320, 480, 3), (58, 62, 68), np.uint8)
    for _ in range(50):
        center = int(rng.integers(18, 460)), int(rng.integers(18, 302))
        color = tuple(map(int, rng.integers(25, 235, size=3)))
        cv2.circle(image, center, int(rng.integers(8, 27)), color, -1, cv2.LINE_AA)
    return image


def displaced_pair():
    image = picture(42)
    near = np.uint16((255 - cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)).astype(np.uint16) * 200)
    movement = cv2.getRotationMatrix2D((240, 160), 6, 1.)
    movement[:, 2] += [19, -12]
    return image, cv2.warpAffine(near, movement, (480, 320)), movement


class SpectralTests(TestCase):
    def test_corrects_known_rotation_and_shift_after_spectral_contrast_inversion(self):
        rgb, nir, movement = displaced_pair()
        result = align(rgb, nir)
        self.assertEqual(result['status'], 'aligned')
        self.assertGreaterEqual(result['matching_zones'], 3)
        self.assertGreater(result['overlap'], .8)
        corners = np.array([[0, 0, 1], [480, 0, 1], [480, 320, 1], [0, 320, 1]])
        delta = corners @ (np.array(result['transform']) - cv2.invertAffineTransform(movement)).T
        self.assertLess(np.linalg.norm(delta, axis=1).max(), 2.)
        self.assertTrue(result['overlay'].startswith('data:image/jpeg;base64,'))

    def test_rejects_unrelated_and_flat_frames_without_overlay(self):
        rgb, nir = picture(42), picture(13)
        self.assertEqual(align(rgb, nir)['status'], 'unreliable')
        self.assertEqual(align(rgb, np.full((320, 480), 70, dtype=np.uint8)), {'status': 'low_texture'})
        with self.assertRaisesRegex(ValueError, '宽高比'):
            align(rgb, nir[:, :230])

    def test_scene_labels_require_agreement_and_a_valid_model(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        model_file = root / 'scene-head.npz'
        head = np.zeros((513, len(SCENES)), dtype=np.float32)
        head[0, 0], head[1, 1] = 1., 1.
        metadata = dict(version=1, classes=np.asarray(tuple(SCENES)), temperature=.08, threshold=.45)
        np.savez_compressed(model_file, head=head, **metadata)
        loaded = SceneHead.load(model_file)
        first, second, flat = np.eye(512, dtype=np.float32)[:3]
        self.assertEqual(loaded.classify(first, first), {'status': 'recognized', 'id': 'country', 'label': '乡村', 'score': 1.0})
        self.assertEqual(loaded.classify(first, second), {'status': 'uncertain'})
        self.assertEqual(loaded.classify(flat, flat), {'status': 'uncertain'})
        self.assertEqual(SceneRecognition(root).describe(picture(0), picture(1)), {'status': 'unavailable'})
        np.savez_compressed(model_file, head=np.full_like(head, np.nan), **metadata)
        with self.assertRaisesRegex(ValueError, '不兼容'):
            SceneHead.load(model_file)

    def test_spectral_rejections_never_receive_a_scene_label(self):
        class Check:
            def describe(self, rgb, nir):
                return {'status': 'recognized', 'id': 'country', 'label': '乡村'}

        model = Check()
        rgb, nir, _ = displaced_pair()
        self.assertEqual(align(rgb, nir, scene_model=model)['scene']['id'], 'country')
        self.assertNotIn('scene', align(rgb, picture(13), scene_model=model))


class SpectralApiTests(IsolatedAsyncioTestCase):
    async def test_local_multipart_accepts_16_bit_nir_and_validates_the_pair(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        client = TestClient(TestServer(create_app(settings_file=root / '.env', memory_db=':memory:')),
                            headers={'Host': '127.0.0.1:8081'})
        await client.start_server()
        self.addAsyncCleanup(client.close)
        path = '/api/desktop-spectral/compare'
        rgb, nir, _ = displaced_pair()

        def upload(near):
            data = FormData()
            data.add_field('rgb', cv2.imencode('.jpg', rgb)[1].tobytes(), filename='visible.jpg')
            data.add_field('nir', near, filename='near.tiff')
            return client.post(path, data=data)

        response = await upload(cv2.imencode('.tiff', nir)[1].tobytes())
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual((await response.json())['status'], 'aligned')
        invalid = await upload(b'not an image')
        self.assertEqual(invalid.status, 400)
