from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase

import cv2
import numpy as np
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from desktopcat.depth_map import CELLS, FLOOR, OBSTACLE, UNKNOWN, route
from tests.test_mapping import CALIBRATION, INTRINSICS, SIZE, camera_image, marker_tile
from usb_test_server import create_app


def registered_obstacle_frame(*, obstacle=True):
    center = np.array([.04, 0., -.64])
    angle = (.11, -.14, .04)
    w, h = SIZE
    y, x = np.mgrid[:h, :w]
    pixels = np.column_stack((x.ravel(), y.ravel(), np.ones(w * h)))
    rotation, _ = cv2.Rodrigues(np.array(angle))
    ray = pixels @ np.linalg.inv(INTRINSICS).T @ rotation
    ground_depth = -center[2] / ray[:, 2]
    box_depth = (-.12 - center[2]) / ray[:, 2]
    hit = center + box_depth[:, None] * ray
    box = (.12 <= hit[:, 0]) & (hit[:, 0] <= .24) & (np.abs(hit[:, 1]) <= .08)
    if not obstacle:
        box[:] = False
    depth = np.where(box, box_depth, ground_depth).reshape(h, w)
    depth[:22] = 0
    color = camera_image([marker_tile(30, 0, 0)], center, angle)
    color[box.reshape(h, w)] = (60, 80, 180)
    return color, np.round(depth * 1000).astype(np.uint16)


class DepthTests(TestCase):
    def test_routes_avoid_obstacles_unknown_and_narrow_gaps(self):
        grid = np.full((CELLS, CELLS), UNKNOWN, dtype=np.uint8)
        grid[6:35, 6:40] = FLOOR
        grid[6:35, 22] = OBSTACLE
        grid[19:22, 22] = FLOOR
        path = route(grid, [14, 16], [32, 16], 0)
        self.assertTrue(path)
        self.assertTrue(all(grid[y, x] == FLOOR for x, y in path))
        self.assertEqual(route(grid, [14, 16], [32, 16], 10), [])
        grid[19:22, 22] = UNKNOWN
        self.assertEqual(route(grid, [14, 16], [32, 16], 0), [])


class DepthApiTests(IsolatedAsyncioTestCase):
    async def test_registered_depth_projects_floor_and_obstacles_before_routing(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        client = TestClient(TestServer(create_app(settings_file=root / '.env', memory_db=':memory:')),
                            headers={'Host': '127.0.0.1:8081'})
        await client.start_server()
        self.addAsyncCleanup(client.close)
        prefix = '/api/desktop-map'
        session = await (await client.post(prefix + '/session')).json()
        headers = {'X-Desktopcat-Map': session['session']}

        async def action(**fields):
            return await client.post(prefix + '/action', headers=headers, json=fields)

        restored = await action(action='restore', map={'version': 1, 'calibration': CALIBRATION, 'landmarks': {}})
        self.assertEqual(restored.status, 200)
        color, depth = registered_obstacle_frame()

        async def observe(depth, scale):
            form = FormData()
            for field, array, ext in [('color', color, '.jpg'), ('depth', depth, '.png')]:
                form.add_field(field, cv2.imencode(ext, array)[1].tobytes(), filename=field + ext)
            return await client.post(prefix + '/depth', params={'units_per_m': scale}, headers=headers, data=form)

        half_depth = depth.copy()
        half_depth[:, 420:] = 0
        partial = await observe(half_depth, 1000)
        self.assertEqual(partial.status, 200, await partial.text())
        before = np.asarray((await partial.json())['cells'])
        good = await observe(depth, 1000)
        self.assertEqual(good.status, 200, await good.text())
        self.assertEqual(good.headers['Cache-Control'], 'no-store')
        result = await good.json()
        grid = np.asarray(result['cells'])
        self.assertGreater(np.count_nonzero(grid), np.count_nonzero(before))
        self.assertTrue(np.all(grid >= before))
        self.assertEqual(result['cell_m'], .05)
        self.assertGreater(np.count_nonzero(grid == FLOOR), 60)
        self.assertEqual(grid[24, 27], OBSTACLE)
        self.assertEqual(grid[0, 0], UNKNOWN)
        self.assertEqual((await observe(depth.astype(np.uint8), 1000)).status, 400)
        self.assertEqual((await observe(depth, 5000)).status, 400)
        _, without_obstacle = registered_obstacle_frame(obstacle=False)
        combined = await observe(without_obstacle, 1000)
        self.assertEqual((await combined.json())['cells'][24][27], OBSTACLE)
        planned = await action(action='depth_route', start=[24, 24], goal=[30, 24], clearance_cm=0)
        self.assertEqual(planned.status, 200)
        path = (await planned.json())['path']
        self.assertGreater(len(path), 7)
        self.assertTrue(all(grid[y, x] == FLOOR for x, y in path))
        await action(action='clear_depth')
        cleared = await action(action='depth_route', start=[24, 24], goal=[30, 24], clearance_cm=0)
        self.assertEqual(cleared.status, 400)
