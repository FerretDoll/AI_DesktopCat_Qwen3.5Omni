import math
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase

import cv2
import numpy as np
from aiohttp.test_utils import TestClient, TestServer

from desktopcat.aruco_persona import DICTIONARY_ID
from desktopcat.mapping import Calibration, MIN_VIEWS, PlaneMap
from desktopcat.visual_map import VisualMap
from usb_test_server import create_app


SIZE = (640, 480)
INTRINSICS = np.array([[550., 0., 324.], [0., 551., 236.], [0., 0., 1.]])
CALIBRATION = dict(source='laptop', size=list(SIZE), matrix=INTRINSICS.tolist(), distortion=[0.] * 5, error_px=0.)
DICTIONARY = cv2.aruco.getPredefinedDictionary(DICTIONARY_ID)


def camera_image(tiles, center, angle=(.13, -.19, .09)):
    """Rasterize measured planar targets through a known virtual camera."""
    w, h = SIZE
    image = np.full((h, w), 225, dtype=np.uint8)
    vector = np.array(angle, dtype=np.float64).reshape(3, 1)
    matrix, _ = cv2.Rodrigues(vector)
    translation = -matrix @ np.asarray(center).reshape(3, 1)
    for texture, corners in tiles:
        region, _ = cv2.projectPoints(np.column_stack([corners, np.zeros(4)]), vector, translation, INTRINSICS, None)
        a, b = texture.shape[::-1]
        source = np.float32([[0, 0], [a - 1, 0], [a - 1, b - 1], [0, b - 1]])
        warp = cv2.getPerspectiveTransform(source, region.reshape(4, 2).astype(np.float32))
        cv2.warpPerspective(texture, warp, (w, h), dst=image, flags=cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_TRANSPARENT)
    return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)


def marker_tile(identifier, x, y, angle=0):
    unit = np.array([[-.03, -.03], [.03, -.03], [.03, .03], [-.03, .03]], dtype=np.float64)
    transform = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
    return cv2.aruco.generateImageMarker(DICTIONARY, identifier, 180), unit @ transform.T + [x, y]


def board_images():
    base = (255 * (np.indices((7, 9)).sum(axis=0) % 2)).astype(np.uint8)
    texture = np.repeat(np.repeat(base, 80, axis=0), 80, axis=1)
    corners = np.array([[-.09, -.07], [.09, -.07], [.09, .07], [-.09, .07]], dtype=np.float64)
    rng = np.random.default_rng(420)
    for _ in range(28):
        x, y = rng.uniform(-.045, .045, size=2)
        z = rng.uniform(-.46, -.32)
        angle = tuple(rng.uniform(-.26, .26, size=3))
        yield camera_image([(texture, corners)], (x, y, z), angle)


def natural_frames(*, marker=False):
    rng = np.random.default_rng(807)
    baseline_pixels = np.array([(x, y) for x in range(45, 625, 42) for y in range(40, 470, 43)])
    depth = rng.uniform(1.2, 3.5, size=len(baseline_pixels))
    world = np.column_stack(((baseline_pixels - INTRINSICS[:2, 2]) * depth[:, None] / np.diag(INTRINSICS)[:2], depth))
    patches = rng.integers(24, 232, size=(len(world), 17, 17), dtype=np.uint8)
    for center in ((0., 0., 0.), (.15, .01, 0.), (.24, .04, .01), (.34, .04, .02)):
        image = np.full(SIZE[::-1], 128, dtype=np.uint8)
        projected, _ = cv2.projectPoints(world, np.zeros(3), -np.array(center), INTRINSICS, None)
        for (x, y), patch in zip(np.round(projected.reshape(-1, 2)).astype(int), patches):
            if 8 <= x < SIZE[0] - 8 and 8 <= y < SIZE[1] - 8:
                image[y - 8:y + 9, x - 8:x + 9] = patch
        if marker:
            tag = cv2.aruco.generateImageMarker(DICTIONARY, 30, 180)
            tile = cv2.copyMakeBorder(tag, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
            half_tile = .030 * 220 / 180
            corners = np.column_stack((np.float64([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * half_tile + [.12, -.1],
                                       np.full(4, .68)))
            projected, _ = cv2.projectPoints(corners, np.zeros(3), -np.array(center), INTRINSICS, None)
            warp = cv2.getPerspectiveTransform(np.float32([[0, 0], [219, 0], [219, 219], [0, 219]]),
                                               projected.reshape(4, 2).astype(np.float32))
            cv2.warpPerspective(tile, warp, SIZE, dst=image, borderMode=cv2.BORDER_TRANSPARENT)
        yield cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)


class MappingTests(TestCase):
    def test_visual_tracks_textured_scene_and_relocalizes_after_occlusion(self):
        mapping = VisualMap()
        calibration = Calibration.from_dict(CALIBRATION)
        anchor, second, third, fourth = natural_frames()
        self.assertEqual(mapping.track(anchor, calibration)['status'], 'visual_baseline')
        self.assertEqual(mapping.track(anchor, calibration)['status'], 'visual_baseline')
        turn, _ = cv2.Rodrigues(np.array([0., .10, .02]))
        rotating = cv2.warpPerspective(anchor, INTRINSICS @ turn @ np.linalg.inv(INTRINSICS), SIZE)
        self.assertEqual(mapping.track(rotating, calibration)['status'], 'visual_baseline')
        self.assertEqual(mapping.track(second, calibration)['status'], 'visual_baseline')
        initial = mapping.track(third, calibration)
        self.assertEqual(initial['status'], 'visual_tracking')
        self.assertGreater(initial['pose']['x'], .7)
        self.assertGreater(len(initial['points']), 20)
        advance = mapping.track(fourth, calibration)
        self.assertGreater(advance['pose']['x'], initial['pose']['x'])
        lost = mapping.track(np.full_like(fourth, 128), calibration)
        self.assertEqual(lost['status'], 'visual_lost')
        self.assertIsNone(lost['pose'])
        recovered = mapping.track(anchor, calibration)
        self.assertEqual(recovered['status'], 'visual_tracking')
        self.assertAlmostEqual(recovered['pose']['x'], 0., delta=.18)
        self.assertTrue(recovered['trail'][-1]['start'])

    def test_calibrates_from_distinct_chessboard_frames(self):
        calibration = PlaneMap()
        first = None
        for image in board_images():
            result = calibration.sample(image, 'laptop')
            if result['status'] != 'sampled':
                continue
            if first is None:
                first = image
                self.assertEqual(calibration.sample(first, 'laptop')['status'], 'duplicate_view')
                self.assertEqual(calibration.sample(first, 'robot')['status'], 'different_camera')
            if result['samples'] == MIN_VIEWS:
                break
        result = calibration.calibrate()
        self.assertLess(result['calibration']['error_px'], .5)
        self.assertTrue(np.allclose(np.diag(calibration.calibration.matrix)[:2], [550, 551], rtol=.12))

    def test_learns_stationary_landmark_and_relocalizes_after_occlusion(self):
        mapping = PlaneMap()
        mapping.restore({'version': 1, 'calibration': CALIBRATION, 'landmarks': {}})
        origin, other = marker_tile(30, 0, 0), marker_tile(31, .135, .020, .32)
        camera = (.063, -.022, -.38)
        only_other = camera_image([other], camera)
        self.assertEqual(mapping.track(only_other, 'laptop')['status'], 'need_origin')
        both = camera_image([origin, other], camera)
        for step in range(3):
            state = mapping.track(both, 'laptop')
            self.assertEqual(state['status'], 'tracking')
            self.assertEqual(len(state['landmarks']), 1 if step < 2 else 2)
        self.assertAlmostEqual(state['landmarks'][1]['x'], .135, delta=.015)
        calibration_only = np.full_like(both, 220)
        lost = mapping.track(calibration_only, 'laptop')
        self.assertEqual(lost['status'], 'lost')
        self.assertIsNone(lost['pose'])
        later = (.142, .007, -.32)
        relocalized = mapping.track(camera_image([other], later), 'laptop')
        self.assertEqual(relocalized['status'], 'tracking')
        self.assertAlmostEqual(relocalized['pose']['x'], later[0], delta=.025)
        self.assertAlmostEqual(relocalized['pose']['y'], later[1], delta=.025)
        self.assertTrue(relocalized['trail'][-1]['start'])
        self.assertIsNone(mapping.track(both, 'robot')['pose'])
        moved = marker_tile(31, .20, .020, .32)
        self.assertEqual(mapping.track(camera_image([origin, moved], camera), 'laptop')['status'], 'inconsistent')
        state = mapping.track(camera_image([origin, marker_tile(30, .14, .02)], camera), 'laptop')
        self.assertEqual(state['status'], 'duplicate_markers')
        exported = mapping.export()
        restored = PlaneMap()
        restored.restore(exported)
        self.assertEqual(restored.export(), exported)
        with self.assertRaises(ValueError):
            restored.restore({**exported, 'landmarks': {'31': [.1, 0, 0]}})
        self.assertEqual(restored.export(), exported)


class MappingApiTests(IsolatedAsyncioTestCase):
    async def test_visual_metric_scale_uses_two_views_and_survives_tracking_loss(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        client = TestClient(TestServer(create_app(settings_file=root / '.env', memory_db=':memory:')),
                            headers={'Host': '127.0.0.1:8081'})
        await client.start_server()
        self.addAsyncCleanup(client.close)
        prefix = '/api/desktop-map'
        session = await (await client.post(prefix + '/session')).json()
        headers = {'X-Desktopcat-Map': session['session']}
        restored = await client.post(prefix + '/action', json={'action': 'restore', 'map': {
            'version': 1, 'calibration': CALIBRATION, 'landmarks': {}}}, headers=headers)
        self.assertEqual(restored.status, 200)

        async def observe(image, mode='visual'):
            _, jpeg = cv2.imencode('.jpg', image)
            response = await client.post(prefix + f'/frame?mode={mode}&source=laptop',
                                         data=jpeg.tobytes(), headers=headers)
            self.assertEqual(response.status, 200, await response.text())
            return (await response.json())['visual']

        first, second, third, fourth = natural_frames(marker=True)
        for image in (first, second, third):
            relative = await observe(image)
        self.assertEqual(relative['unit'], 'relative')
        self.assertEqual(relative['status'], 'visual_tracking')
        missing = await observe(next(natural_frames()), 'visual_scale')
        self.assertEqual((missing['status'], missing['scale_sampled']), ('visual_scale_marker', False))
        anchor = await observe(first, 'visual_scale')
        self.assertEqual((anchor['status'], anchor['scale_sampled']), ('visual_scale_anchor', True))
        small = await observe(first, 'visual_scale')
        self.assertEqual((small['status'], small['unit']), ('visual_scale_move', 'relative'))
        metric = await observe(fourth, 'visual_scale')
        self.assertEqual((metric['status'], metric['unit'], metric['scale_sampled']), ('visual_scale_ready', 'm', False))
        for axis, expected in zip('xyz', (.34, .04, .02)):
            self.assertAlmostEqual(metric['pose'][axis], expected, delta=.035)
        self.assertLess(max(max(abs(value) for value in point) for point in metric['points']), 6.)
        self.assertAlmostEqual(metric['trail'][-1]['x'], metric['pose']['x'], delta=.01)
        lost = await observe(np.full_like(fourth, 128))
        self.assertEqual((lost['status'], lost['unit'], lost['pose']), ('visual_lost', 'm', None))
        recovered = await observe(first)
        self.assertEqual(recovered['unit'], 'm')
        self.assertAlmostEqual(recovered['pose']['x'], 0., delta=.035)
        self.assertTrue(recovered['trail'][-1]['start'])

    async def test_sessions_export_only_coordinates_and_reject_malformed_frames(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        client = TestClient(TestServer(create_app(settings_file=root / '.env', memory_db=':memory:')),
                            headers={'Host': '127.0.0.1:8081'})
        await client.start_server()
        self.addAsyncCleanup(client.close)
        prefix = '/api/desktop-map'
        created = await client.post(prefix + '/session')
        self.assertEqual(created.headers['Cache-Control'], 'no-store')
        data = await created.json()
        headers = {'X-Desktopcat-Map': data['session']}
        endpoint = prefix + '/action'
        self.assertEqual((await client.post(endpoint, json={'action': 'export'})).status, 404)
        bundle = {'version': 1, 'calibration': CALIBRATION, 'landmarks': {}}
        restored = await client.post(endpoint, json={'action': 'restore', 'map': bundle}, headers=headers)
        self.assertEqual((await restored.json())['status'], 'calibrated')
        path = prefix + '/frame?mode=track&source=laptop'
        self.assertEqual((await client.post(path, data=b'synthetic garbage' * 4, headers=headers)).status, 400)
        image = camera_image([marker_tile(30, 0, 0)], (.015, -.01, -.30))
        _, jpeg = cv2.imencode('.jpg', image)
        response = await client.post(path, data=jpeg.tobytes(), headers=headers)
        self.assertEqual((await response.json())['status'], 'tracking')
        visual_path = prefix + '/frame?mode=visual&source=laptop'
        for image, expected in zip(natural_frames(), ['visual_baseline', 'visual_baseline', 'visual_tracking']):
            _, jpeg = cv2.imencode('.jpg', image)
            response = await client.post(visual_path, data=jpeg.tobytes(), headers=headers)
            result = await response.json()
            self.assertEqual(result['status'], expected)
            self.assertEqual(result['visual']['status'], expected)
        self.assertGreater(len(result['visual']['points']), 20)
        self.assertEqual(result['landmarks'][0]['id'], 30)
        self.assertIsNone(result['pose'])
        wrong = await client.post(visual_path.replace('laptop', 'robot'), data=jpeg.tobytes(), headers=headers)
        self.assertEqual((await wrong.json())['status'], 'different_camera')
        cleared = await client.post(endpoint, json={'action': 'clear_visual'}, headers=headers)
        self.assertEqual((await cleared.json())['status'], 'visual_idle')
        response = await client.post(visual_path, data=jpeg.tobytes(), headers=headers)
        self.assertIsNone((await response.json())['visual']['pose'])
        response = await client.post(endpoint, json={'action': 'export'}, headers=headers)
        self.assertEqual(await response.json(), {**bundle, 'landmarks': {'30': [0., 0., 0.]}})
        for name, dimension in [('calibrate', '180mm'), ('landmarks', '60mm')]:
            sheet = await client.get(prefix + f'/print/{name}')
            self.assertTrue(dimension in await sheet.text())
