import hashlib
import json
import struct
import unittest
from unittest.mock import patch
from aiohttp.test_utils import TestClient, TestServer
import usb_test_server as server


class HTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = TestClient(TestServer(server.create_app()), headers={'Host': '127.0.0.1:8081'})
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_hardware_status_is_read_only_and_tab_scoped(self):
        response = await self.client.get('/api/hardware/status')
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'connected': False, 'owned_by_tab': False, 'port': None})

        class OpenPort:
            is_open = True
            port = '/dev/cu.usbmodem'

        previous = server.device.port
        service = self.client.server.app[server.SERVICE]
        server.device.port = OpenPort()
        try:
            service.debug_tab = 'tab-a'
            other = await self.client.get('/api/hardware/status?tab_id=tab-b')
            self.assertEqual(await other.json(), {
                'connected': True, 'owned_by_tab': False, 'port': '/dev/cu.usbmodem'})
            mine = await self.client.get('/api/hardware/status?tab_id=tab-a')
            self.assertTrue((await mine.json())['owned_by_tab'])
            service.debug_tab = None
            service.debug_owner_tab_id = 'tab-a'
            fallback = await self.client.get('/api/hardware/status?tab_id=tab-a')
            self.assertTrue((await fallback.json())['owned_by_tab'])
        finally:
            server.device.port = previous
            service.debug_tab = None
            if hasattr(service, 'debug_owner_tab_id'):
                del service.debug_owner_tab_id

    async def test_hardware_page_available_without_connecting_a_device(self):
        with patch.object(server.device, 'connect') as connect:
            response = await self.client.get('/hardware')
            self.assertEqual(response.status, 200)
            self.assertEqual(response.url.query['tab'], 'hardware')
            self.assertIn('id="view-hardware"', await response.text())
            connect.assert_not_called()

    async def test_workbench_serves_the_original_print_source_and_assembled_parts(self):
        source = await self.client.get('/hardware/3Dprint.3mf')
        original = (server.ROOT / '3Dprint.3mf').read_bytes()
        self.assertEqual(hashlib.sha256(await source.read()).digest(), hashlib.sha256(original).digest())
        asset = await self.client.get('/static/twin/printed.glb')
        glb = await asset.read()
        self.assertEqual(struct.unpack_from('<4sII', glb), (b'glTF', 2, len(glb)))
        gltf = json.loads(glb[20:20 + struct.unpack_from('<I', glb, 12)[0]])
        parts = {n['name']: n['extras'] for n in gltf['nodes'] if 'mesh' in n}
        self.assertEqual(len(parts), 10)
        self.assertEqual(parts['bodyFront']['sourceObject'], 'b.obj')
        self.assertEqual(parts['headFront']['sourceObject'], '1.obj')
        self.assertEqual(parts['leftEar']['parentJoint'], 'left')
        self.assertEqual(parts['rightEar']['parentJoint'], 'right')
        self.assertEqual(len(gltf['scenes'][0]['nodes']), 1)

    async def test_workbench_serves_the_flashing_frames_without_a_device(self):
        for animation in range(1, 9):
            directory = server.ROOT / f'upload_facial_expression/data/anim{animation}'
            self.assertEqual(sorted(p.name for p in directory.glob('*.jpg')),
                             [f'{i:04}.jpg' for i in range(1, 41)])
            name = '0040.jpg'
            response = await self.client.get(f'/hardware/frames/anim{animation}/{name}')
            self.assertEqual(response.content_type, 'image/jpeg')
            self.assertEqual(await response.read(), (directory / name).read_bytes())

    async def test_disconnected_request_returns_explicit_error(self):
        response = await self.client.post('/api/command', json={'action': 'CENTER'})
        self.assertEqual(response.status, 400)
        self.assertIn('连接', (await response.json())['error'])

    async def test_late_tab_cleanup_does_not_disconnect_the_new_workbench(self):
        with patch.object(server.device, 'connect', return_value={}), patch.object(server.device, 'close') as close:
            await self.client.post('/api/connect', json={'port': 'fixture', 'tab_id': 'second'})
            await self.client.post('/api/disconnect', json={'tab_id': 'first'})
            close.assert_not_called()
            await self.client.post('/api/disconnect', json={'tab_id': 'second'})
            close.assert_called_once()

    async def test_limits_checked_before_transmission(self):
        with patch.object(server.device, 'exchange') as exchange:
            response = await self.client.post('/api/command', json={'action': 'SERVO', 'channel': 3, 'angle': 180})
            self.assertEqual(response.status, 400)
            exchange.assert_not_called()

    async def test_firmware_ack_required(self):
        with patch.object(server.device, 'exchange', side_effect=TimeoutError('no ACK')):
            response = await self.client.post('/api/command', json={'action': 'CENTER'})
            self.assertEqual(response.status, 400)
            self.assertEqual((await response.json())['error'], 'no ACK')

    async def test_binary_camera_response(self):
        with patch.object(server.device, 'exchange', return_value=('JPEG', b'\xff\xd8binary\xff\xd9')):
            response = await self.client.post('/api/command', json={'action': 'CAMERA'})
            self.assertEqual(response.content_type, 'image/jpeg')
            self.assertEqual(await response.read(), b'\xff\xd8binary\xff\xd9')

    async def test_cross_origin_command_rejected(self):
        response = await self.client.post('/api/command', json={'action': 'CENTER'}, headers={'Origin': 'https://example.com'})
        self.assertEqual(response.status, 403)

    async def test_play_rejects_bad_chunk(self):
        response = await self.client.post('/api/play', data=b'odd')
        self.assertEqual(response.status, 400)

    async def test_unknown_command_rejected(self):
        response = await self.client.post('/api/command', json={'action': 'UNKNOWN'})
        self.assertEqual(response.status, 400)

    async def test_confirmed_servo_target(self):
        with patch.object(server.device, 'exchange', return_value=('OK', b'{"angles":[90,90,90,80]}')) as exchange:
            response = await self.client.post('/api/command', json={'action': 'SERVO', 'channel': 3, 'angle': 80})
            data = await response.json()
            self.assertTrue(data['confirmed'])
            self.assertEqual(data['result']['angles'][3], 80)
            exchange.assert_called_once_with('SERVO 3 80', None)
