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

    async def test_disconnected_request_returns_explicit_error(self):
        response = await self.client.post('/api/command', json={'action': 'CENTER'})
        self.assertEqual(response.status, 400)
        self.assertIn('连接', (await response.json())['error'])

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
