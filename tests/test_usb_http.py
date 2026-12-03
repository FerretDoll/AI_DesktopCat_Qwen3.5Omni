import asyncio
import base64
import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from aiohttp.test_utils import TestClient, TestServer
import usb_test_server as server


class HTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = TestClient(TestServer(server.create_app(memory_db=':memory:')), headers={'Host': '127.0.0.1:8081'})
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

    async def test_local_wake_requires_usb_owner_and_respects_voice_and_parent_controls(self):
        service = self.client.server.app[server.SERVICE]
        service.debug_tab = 'tab-wake'
        pcm = bytes(3200)

        async def wake(tab='tab-wake', confirm=False):
            return await self.client.post('/api/voice/wake', headers={'X-USB-Tab': tab},
                                          json={'pcm16_b64': base64.b64encode(pcm).decode(), 'confirm': confirm})

        with patch.object(service.speech, 'recognize', return_value='你好知学侠') as recognize, \
             patch.object(service.embodied, 'policy_block', return_value=None) as policy, \
             patch.object(service.embodied.voiceprint, 'list_speakers', return_value=[{'is_owner': True}]), \
             patch.object(service.embodied, 'verify_live_audio', return_value={'allowed': False}) as verify:
            self.assertEqual((await wake('another-tab')).status, 409)
            recognize.assert_not_called()
            self.assertEqual(await (await wake()).json(), {'matched': False, 'needs_owner': True})
            verify.assert_called_once_with(pcm, owner_only=True)
            verify.return_value = {'allowed': False, 'recognized': True, 'is_owner': False}
            self.assertEqual(await (await wake()).json(), {'matched': False})
            recognize.reset_mock()
            self.assertEqual(await (await wake(confirm=True)).json(), {'matched': False})
            recognize.assert_not_called()
            verify.return_value = {'allowed': True, 'is_owner': True}
            self.assertEqual(await (await wake(confirm=True)).json(), {'matched': True})
            recognize.assert_not_called()
            self.assertEqual(await (await wake()).json(), {'matched': True})
            recognize.return_value = '你好小爱同学'
            self.assertEqual(await (await wake()).json(), {'matched': False})
            self.assertEqual(verify.call_count, 5)
            recognize.reset_mock()
            policy.return_value = {'reply': '暂时锁定'}
            self.assertEqual(await (await wake()).json(), {'matched': False})
            recognize.assert_not_called()

    async def test_unfinished_workspace_panels_are_hidden_or_removed(self):
        home = await self.client.get('/embodied?tab=education')
        html = await home.text()
        self.assertRegex(html, r'<button\b[^>]*data-view="education"[^>]*\bhidden>启蒙任务')
        self.assertRegex(html, r'<div\b[^>]*id="view-education"[^>]*\bhidden>')
        self.assertRegex(html, r'<section\b[^>]*aria-labelledby="officialResourcesHeading"[^>]*\bhidden>')
        for title in ('启蒙知识点掌握曲线', '本机家长管控'):
            self.assertIn(f'<section class="feature" hidden><h3>{title}</h3>', html)
        self.assertNotIn('学习档案与班级', html)
        self.assertIn('id="parentUnlockForm" class="call-row" hidden', html)
        self.assertIn('84 天陪伴热力图', html)

    async def test_color_classroom_is_linked_from_vision_and_has_its_own_page(self):
        home = await self.client.get('/embodied?tab=vision')
        vision = (await home.text()).split('id="view-vision"', 1)[1].split('id="view-growth"', 1)[0]
        self.assertIn('href="/classroom">观察物品</a>', vision)
        page = await self.client.get('/classroom')
        self.assertEqual(page.status, 200)
        self.assertEqual(page.headers['X-Frame-Options'], 'DENY')
        html = await page.text()
        self.assertIn('id="classCapture"', html)
        self.assertIn('href="/embodied?tab=vision">返回视觉感知', html)
        client = await self.client.get('/static/color-classroom.js')
        self.assertEqual(client.status, 200)
        self.assertIn('/ws/classroom', await client.text())

    @unittest.skipUnless(server.os.name == 'posix', 'USB device node is POSIX-specific')
    async def test_unplugged_serial_releases_ownership_on_the_next_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            node = Path(directory) / 'usb-device'
            node.touch()

            class OpenSerial:
                is_open = True
                port = str(node)

            service = self.client.server.app[server.SERVICE]
            service.debug_tab = 'previous'
            replacement = {'port': 'replacement', 'tab_id': 'next'}
            with patch.object(server.serial, 'Serial', OpenSerial), patch.object(server.device, 'port', OpenSerial()), \
                    patch.object(server.device, 'connect', return_value={'firmware': 'usb-test-1'}) as connect:
                connected = await self.client.get('/api/hardware/status')
                self.assertTrue((await connected.json())['connected'])
                conflict = await self.client.post('/api/connect', json=replacement)
                self.assertEqual(conflict.status, 409)
                connect.assert_not_called()
                node.unlink()
                unplugged = await self.client.get('/api/hardware/status')
                self.assertEqual(await unplugged.json(), {'connected': False, 'owned_by_tab': False, 'port': None})
                self.assertEqual(service.debug_tab, 'previous')

                reconnected = await self.client.post('/api/connect', json=replacement)
                self.assertEqual(reconnected.status, 200)
                self.assertEqual(service.debug_tab, 'next')
                connect.assert_called_once_with('replacement')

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

    async def test_stop_audio_is_tab_scoped_and_full_duplex_is_advertised(self):
        service = self.client.server.app[server.SERVICE]
        service.debug_tab = 'owner'
        port = type('OpenPort', (), {'is_open': True, 'port': 'test'})()
        with patch.multiple(server.device, port=port, buffered_media=True, full_duplex=True, _playback_epoch=0), \
                patch.object(server.device, 'exchange', return_value=('OK', b'stopped')) as exchange:
            status = await self.client.get('/api/hardware/status?tab_id=owner')
            self.assertIs((await status.json())['full_duplex'], True)
            denied = await self.client.post('/api/command', json={'action': 'STOPAUDIO', 'tab_id': 'other'})
            self.assertEqual(denied.status, 409)
            exchange.assert_not_called()
            stopped = await self.client.post('/api/command',
                                             json={'action': 'STOPAUDIO', 'tab_id': 'owner', 'playback_epoch': 1})
            self.assertEqual(await stopped.json(), {'confirmed': True, 'result': 'stopped'})
            exchange.assert_called_once_with('STOPAUDIO', None)
            late = await self.client.post('/api/play', data=b'ab',
                                          headers={'X-USB-Tab': 'owner', 'X-USB-Playback-Epoch': '0'})
            self.assertEqual(late.status, 400)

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

    async def test_slow_detection_does_not_lock_usb_or_allow_another_tab(self):
        started, release = Event(), Event()

        def detect(_):
            started.set()
            if not release.wait(2):
                raise AssertionError('detect fixture did not resume')
            return [[.1, .2]]

        service = self.client.app[server.SERVICE]
        service.debug_tab = 'owner'
        with patch.object(server.device, 'detect', side_effect=detect), \
             patch.object(server.device, 'exchange', return_value=('JPEG', b'picture')) as exchange:
            detection = asyncio.create_task(self.client.post('/api/detect?tab_id=owner', data=b'JPEG'))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                camera = await asyncio.wait_for(self.client.post(
                    '/api/command', json={'action': 'CAMERA', 'tab_id': 'owner'}), 1)
                self.assertEqual(await camera.read(), b'picture')
                denied = await self.client.post('/api/play', data=b'\x00\x00', headers={'X-USB-Tab': 'other'})
                self.assertEqual(denied.status, 409)
                exchange.assert_called_once_with('CAMERA', None)
            finally:
                release.set()
            self.assertEqual(await (await detection).json(), {'points': [[.1, .2]]})

    async def test_cross_origin_command_rejected(self):
        response = await self.client.post('/api/command', json={'action': 'CENTER'}, headers={'Origin': 'https://example.com'})
        self.assertEqual(response.status, 403)

    async def test_play_rejects_bad_chunk(self):
        with patch.object(server.device, '_exchange') as exchange:
            for pcm in (b'', b'odd', bytes(3202)):
                response = await self.client.post('/api/play', data=pcm)
                self.assertEqual(response.status, 400)
            exchange.assert_not_called()

    async def test_play_batched_pcm_is_split_under_the_device_lock(self):
        pcm = bytes(range(200)) * 16
        chunks = []

        def serial_play(command, chunk):
            self.assertTrue(server.device.lock.locked())
            self.assertEqual(command, f'PLAY {len(chunk)}')
            self.assertLessEqual(len(chunk) + len(f'123456789 {command}\n'), 256)
            chunks.append(chunk)
            return 'OK', b'played'

        with patch.object(server.device, '_exchange', side_effect=serial_play):
            response = await self.client.post('/api/play', data=pcm)
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'confirmed': True})
        self.assertEqual(len(chunks), 17)
        self.assertEqual(b''.join(chunks), pcm)

    async def test_binary_microphone_response_preserves_pcm_bytes(self):
        pcm = b'\x37\x05\x55\x05'
        with patch.object(server.device, 'exchange', return_value=('PCM', pcm)) as exchange:
            response = await self.client.post('/api/command', json={'action': 'MIC'})
        self.assertEqual(response.content_type, 'application/octet-stream')
        self.assertEqual(await response.read(), pcm)
        exchange.assert_called_once_with('MIC', None)

    async def test_expression_and_tagged_speech_commands(self):
        with patch.object(server.device, 'request', return_value=('OK', b'queued')) as request:
            response = await self.client.post('/api/command', json={'action': 'FACE', 'animation': 5})
            self.assertEqual(response.status, 200)
            self.assertEqual(request.call_args.args[0], 'FACE 5')
            for supported, command in ((False, 'PLAY 2'), (True, 'PLAY 2 VOICE')):
                with patch.object(server.device, 'emotion_display', supported):
                    response = await self.client.post('/api/play', data=b'ab', headers={'X-USB-Speech': '1'})
                self.assertEqual(response.status, 200)
                self.assertEqual(request.call_args.args, (command, b'ab'))

    async def test_unknown_command_rejected(self):
        response = await self.client.post('/api/command', json={'action': 'UNKNOWN'})
        self.assertEqual(response.status, 400)

    async def test_focus_timer_command_bounds_and_clear(self):
        with patch.object(server.device, 'request', return_value=('OK', b'focus display updated')) as request:
            for seconds in (1500, 0, -1):
                response = await self.client.post('/api/command', json={'action': 'FOCUSHUD', 'seconds': seconds})
                self.assertEqual(response.status, 200)
                self.assertEqual(request.call_args.args[0], f'FOCUSHUD {seconds}')
            response = await self.client.post('/api/command', json={'action': 'FOCUSHUD', 'seconds': 1501})
            self.assertEqual(response.status, 400)
            self.assertEqual(request.await_count, 3)

    async def test_confirmed_servo_target(self):
        with patch.object(server.device, 'exchange', return_value=('OK', b'{"angles":[90,90,90,80]}')) as exchange:
            response = await self.client.post('/api/command', json={'action': 'SERVO', 'channel': 3, 'angle': 80})
            data = await response.json()
            self.assertTrue(data['confirmed'])
            self.assertEqual(data['result']['angles'][3], 80)
            exchange.assert_called_once_with('SERVO 3 80', None)
