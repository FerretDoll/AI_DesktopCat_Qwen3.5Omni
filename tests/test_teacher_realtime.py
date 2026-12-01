import asyncio
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from desktopcat import qwen

ROOT = Path(__file__).resolve().parents[1]
SECRET = 'sk-test-secret-value'
WORKSPACE = 'wsTest123'
JPEG = bytes.fromhex(
    'ffd8ffdb0043000302020202020302020203030303040604040404080606050609080a0a090809090a'
    '0c0f0c0a0b0e0b09090d110d0e0f101011100a0c12131210130f101010ffc9000b0800010001010111'
    '00ffcc000600101005ffda0008010100003f00d2cf20ffd9'
)


def pcm(marker):
    return base64.b64encode(marker * 80).decode('ascii')


def jpeg_b64():
    return base64.b64encode(JPEG).decode('ascii')


class ConfigTests(unittest.TestCase):
    def load(self, text='', environ=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            if text:
                path.write_text(text)
            return qwen.load_settings(environ={} if environ is None else environ, env_path=path)

    def test_default_38_requires_workspace_and_hides_secrets(self):
        missing = self.load('')
        self.assertFalse(missing.ready)
        self.assertIn('业务空间', missing.reason)
        self.assertEqual(missing.model, 'qwen3.8-omni-flash-realtime')
        self.assertNotIn('dashscope.aliyuncs.com', missing.url)

        settings = self.load('', {'DASHSCOPE_API_KEY': SECRET, 'DASHSCOPE_WORKSPACE_ID': WORKSPACE})
        self.assertTrue(settings.ready)
        self.assertFalse(settings.legacy)
        self.assertTrue(settings.workspace_bound)
        self.assertEqual(settings.model, 'qwen3.8-omni-flash-realtime')
        self.assertEqual(settings.voice, 'Tina')
        self.assertEqual(settings.url, f'wss://{WORKSPACE}.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime')
        public = json.dumps(settings.public())
        self.assertNotIn(SECRET, public)
        self.assertNotIn(WORKSPACE, public)
        self.assertNotIn(SECRET, repr(settings))
        self.assertEqual(settings.public()['mode'], 'manual')
        self.assertEqual(settings.public()['input_sample_rate'], 16000)
        self.assertEqual(settings.public()['output_sample_rate'], 24000)

    def test_shell_overrides_file_and_empty_shell_clears_key(self):
        settings = self.load(
            f'DASHSCOPE_API_KEY=sk-file-value\nDASHSCOPE_WORKSPACE_ID=fromfile\nQWEN_REALTIME_VOICE=Tina\n',
            {'DASHSCOPE_API_KEY': 'sk-shell-value'},
        )
        self.assertEqual(settings.key, 'sk-shell-value')
        self.assertEqual(settings.workspace_id, 'fromfile')
        cleared = self.load(
            'DASHSCOPE_API_KEY=sk-file-value\nDASHSCOPE_WORKSPACE_ID=fromfile\n',
            {'DASHSCOPE_API_KEY': ''},
        )
        self.assertFalse(cleared.ready)
        self.assertFalse(cleared.key)
        self.assertIn('DASHSCOPE_API_KEY', cleared.reason)
        self.assertTrue(cleared.workspace_bound)

    def test_explicit_35_legacy_domain(self):
        settings = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'QWEN_REALTIME_MODEL': 'qwen3.5-omni-plus-realtime',
            'QWEN_REALTIME_WS_URL': 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime',
            'QWEN_REALTIME_TRANSCRIPTION_MODEL': 'gummy-realtime-v1',
            'QWEN_REALTIME_VOICE': 'Sunnybobi',
            'QWEN_REALTIME_READY_TIMEOUT': '4',
        })
        self.assertTrue(settings.ready)
        self.assertTrue(settings.legacy)
        self.assertFalse(settings.workspace_bound)
        self.assertEqual(settings.voice, 'Sunnybobi')
        self.assertEqual(settings.ready_timeout, 4)
        session = qwen.session_update(settings)['session']
        self.assertIsNone(session['turn_detection'])
        self.assertNotIn('sample_format', session['audio']['input']['format'])
        self.assertEqual(session['audio']['input']['format']['sample_rate'], 16000)
        self.assertEqual(session['audio']['output']['format'], {'type': 'pcm', 'sample_rate': 24000})
        self.assertEqual(session['input_audio_transcription']['model'], 'gummy-realtime-v1')
        self.assertEqual(session['voice'], 'Sunnybobi')

    def test_teacher_can_choose_legacy_for_one_request(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        with patch.object(qwen, 'os_environ', return_value={'DASHSCOPE_API_KEY': SECRET,
                                                            'DASHSCOPE_WORKSPACE_ID': ''}):
            chosen = qwen.request_settings(SimpleNamespace(path='/api/teacher/realtime/status', query={'profile': 'legacy'}))
            self.assertTrue(chosen.ready and chosen.legacy)
            self.assertEqual(chosen.voice, 'Ethan')
            self.assertEqual(chosen.model, 'qwen3.5-omni-plus-realtime')
            self.assertNotIn(SECRET, json.dumps(chosen.public()))
            self.assertFalse(qwen.request_settings(SimpleNamespace(path='/api/teacher/realtime/status', query={})).ready)

    def test_classroom_uses_38_and_tina_on_both_beijing_gateways(self):
        for workspace in ('', WORKSPACE):
            with self.subTest(workspace=bool(workspace)), tempfile.TemporaryDirectory() as directory:
                cfg = qwen.load_settings({
                    'DASHSCOPE_API_KEY': SECRET, 'DASHSCOPE_WORKSPACE_ID': workspace,
                    'QWEN_REALTIME_MODEL': 'qwen3.5-omni-plus-realtime',
                    'QWEN_REALTIME_WS_URL': 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime',
                    'QWEN_REALTIME_VOICE': 'Ethan',
                }, Path(directory) / '.env', classroom=True)
                self.assertTrue(cfg.ready)
                self.assertFalse(cfg.legacy)
                self.assertEqual(cfg.workspace_bound, bool(workspace))
                host = workspace + qwen.BEIJING_SUFFIX if workspace else 'dashscope.aliyuncs.com'
                self.assertEqual(cfg.url, 'wss://' + host + qwen.REALTIME_PATH)
                self.assertEqual(cfg.model, 'qwen3.8-omni-flash-realtime')
                self.assertEqual(qwen.DuplexBridge.configure(cfg)['session']['audio']['output']['voice'], 'Tina')

    def test_38_rejects_old_domain_and_keeps_manual_audio_profile(self):
        rejected = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'QWEN_REALTIME_MODEL': 'qwen3.8-omni-flash-realtime',
            'QWEN_REALTIME_WS_URL': 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime',
        })
        self.assertFalse(rejected.ready)
        self.assertEqual(rejected.url, '')
        self.assertIn('旧域名', rejected.reason)

        settings = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'DASHSCOPE_WORKSPACE_ID': WORKSPACE,
            'QWEN_REALTIME_TRANSCRIPTION_MODEL': 'gummy-realtime-v1',
            'QWEN_REALTIME_READY_TIMEOUT': 'nope',
        })
        self.assertEqual(settings.ready_timeout, 10)
        session = qwen.session_update(settings)['session']
        self.assertIsNone(session['turn_detection'])
        self.assertEqual(session['audio']['input']['format']['sample_format'], 's16le')
        self.assertEqual(session['audio']['input']['format']['channels'], 1)
        self.assertEqual(session['audio']['output']['voice'], 'Tina')
        self.assertEqual(session['input_audio_transcription']['model'], 'qwen3-asr-flash-realtime')
        self.assertIn('讲解员', session['instructions'])

    def test_35_without_pair_needs_workspace_or_explicit_old_url(self):
        missing = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'QWEN_REALTIME_MODEL': 'qwen3.5-omni-plus-realtime',
        })
        self.assertFalse(missing.ready)
        self.assertIn('旧域名', missing.reason)
        settings = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'DASHSCOPE_WORKSPACE_ID': 'space-1',
            'QWEN_REALTIME_MODEL': 'qwen3.5-omni-flash-realtime',
        })
        self.assertTrue(settings.ready)
        self.assertFalse(settings.legacy)
        self.assertTrue(settings.workspace_bound)
        self.assertEqual(settings.model, 'qwen3.5-omni-flash-realtime')
        self.assertNotIn('sample_format', qwen.session_update(settings)['session']['audio']['input']['format'])

    def test_workspace_can_come_from_url_or_placeholder(self):
        direct = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'QWEN_REALTIME_WS_URL': 'wss://space-9.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime',
        })
        self.assertTrue(direct.ready)
        self.assertEqual(direct.workspace_id, 'space-9')
        self.assertEqual(direct.model, 'qwen3.8-omni-flash-realtime')
        replaced = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'DASHSCOPE_WORKSPACE_ID': 'space-9',
            'QWEN_REALTIME_WS_URL': 'wss://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime',
        })
        self.assertEqual(replaced.url, 'wss://space-9.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime')
        invalid = self.load('', {'DASHSCOPE_API_KEY': SECRET, 'DASHSCOPE_WORKSPACE_ID': 'bad id'})
        self.assertFalse(invalid.ready)
        self.assertNotIn(SECRET, json.dumps(invalid.public()))
        insecure = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'QWEN_REALTIME_WS_URL': 'http://space-9.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime',
        })
        self.assertFalse(insecure.ready)

    def test_page_requires_confirmation_before_capture(self):
        html = (ROOT / 'web/teacher-realtime.html').read_text()
        js = (ROOT / 'web/teacher-realtime.js').read_text()
        css = (ROOT / 'web/teacher-realtime.css').read_text()
        worklet = (ROOT / 'web/teacher-pcm-worklet.js').read_text()
        self.assertIn('讲解员本人', html)
        self.assertIn('只有道具', html)
        self.assertIn('id="talk" disabled', html)
        self.assertIn('/static/teacher-realtime.js', html)
        capture = js.split('async function enableCapture')[1].split('async function')[0]
        self.assertLess(capture.index('confirmed()'), capture.index('getUserMedia'))
        self.assertIn('/static/teacher-pcm-worklet.js', js)
        self.assertIn("registerProcessor('teacher-pcm-16k'", worklet)
        self.assertIn('16000', worklet)
        self.assertIn('min-height: 56px', css)
        self.assertIn('font-size: 32px', css)
        self.assertTrue(str(qwen.ENV_PATH).endswith('upload_facial_expression/integrated/server/.env'))


class FakeUpstream:
    def __init__(self):
        self.events = []
        self.authorizations = []
        self.workspaces = []
        self.models = []
        self.connections = 0
        self.violations = []
        self.fail_message = ''
        self.audio_ready = False
        self.hold_done = asyncio.Event()
        self.hold_done.set()
        self.closed = asyncio.Event()

    async def handle(self, request):
        self.connections += 1
        self.authorizations.append(request.headers.get('Authorization'))
        self.workspaces.append(request.headers.get('X-DashScope-WorkSpace'))
        self.models.append(request.query.get('model'))
        self.closed.clear()
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        self.socket = socket
        try:
            await socket.send_json({'type': 'session.created'})
            incoming = await socket.receive()
            if incoming.type != WSMsgType.TEXT:
                return socket
            update = json.loads(incoming.data)
            self.events.append(update)
            if self.fail_message:
                await socket.send_json({'type': 'error', 'error': {'type': 'invalid_request_error', 'message': self.fail_message}})
                return socket
            await socket.send_json({'type': 'session.updated', 'session': {}})
            while True:
                incoming = await socket.receive()
                if incoming.type != WSMsgType.TEXT:
                    break
                event = json.loads(incoming.data)
                self.events.append(event)
                kind = event.get('type')
                if kind == 'input_audio_buffer.append':
                    self.audio_ready = True
                elif kind == 'input_image_buffer.append' and not self.audio_ready:
                    self.violations.append('image-before-audio')
                elif kind == 'input_audio_buffer.commit':
                    self.audio_ready = False
                    await socket.send_json({'type': 'input_audio_buffer.committed', 'item_id': 'item_1'})
                elif kind == 'input_audio_buffer.clear':
                    self.audio_ready = False
                    await socket.send_json({'type': 'input_audio_buffer.cleared'})
                elif kind == 'response.create':
                    await socket.send_json({'type': 'response.created', 'response': {'id': 'resp_1', 'status': 'in_progress'}})
                    await socket.send_json({'type': 'response.audio_transcript.delta', 'delta': '看到道具'})
                    await socket.send_json({'type': 'response.audio.delta', 'delta': base64.b64encode(b'\x01\x00\xff\x7f').decode('ascii')})
                    await socket.send_json({'type': 'conversation.item.input_audio_transcription.completed', 'transcript': '红色积木'})
                    await self.hold_done.wait()
                    await socket.send_json({'type': 'response.done', 'response': {'status': 'completed'}})
        finally:
            self.closed.set()
        return socket


class RealtimeFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeUpstream()
        upstream = web.Application()
        upstream.router.add_get('/api-ws/v1/realtime', self.fake.handle)
        self.upstream = TestServer(upstream)
        await self.upstream.start_server()
        self.upstream_url = 'ws://' + str(self.upstream.make_url('/api-ws/v1/realtime')).removeprefix('http://')
        self.current = self.settings()
        self.patcher = patch.object(qwen, 'load_settings', side_effect=lambda **kwargs: self.current)
        self.patcher.start()
        self.app = web.Application()
        qwen.register(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        self.fake.hold_done.set()
        self.patcher.stop()
        await self.client.close()
        await self.upstream.close()

    def settings(self, **changes):
        values = dict(
            ready=True, reason='', model='qwen3.8-omni-flash-realtime', url=self.upstream_url,
            key=SECRET, voice='Tina', workspace_id=WORKSPACE, workspace_bound=True, legacy=False,
            transcription_model='qwen3-asr-flash-realtime', ready_timeout=3,
        )
        values.update(changes)
        return qwen.RealtimeSettings(**values)

    async def recv(self, socket):
        return await asyncio.wait_for(socket.receive_json(), 4)

    async def open_session(self):
        socket = await self.client.ws_connect('/ws/teacher/realtime')
        status = await self.recv(socket)
        self.assertEqual(status['type'], 'status')
        self.assertNotIn(SECRET, json.dumps(status))
        self.assertNotIn(WORKSPACE, json.dumps(status))
        await socket.send_json({'type': 'session.start', 'confirm_self': True, 'confirm_props': True})
        ready = await self.recv(socket)
        self.assertEqual(ready['type'], 'session.ready')
        self.assertEqual(ready['input_sample_rate'], 16000)
        self.assertEqual(ready['output_sample_rate'], 24000)
        return socket

    async def finish_turn(self, socket, turn_id, marker):
        await socket.send_json({'type': 'turn.begin', 'turn_id': turn_id})
        opened = await self.recv(socket)
        self.assertEqual(opened['type'], 'turn.opened')
        await socket.send_json({'type': 'audio.append', 'turn_id': turn_id, 'pcm16_b64': pcm(marker)})
        await socket.send_json({'type': 'image.append', 'turn_id': turn_id, 'jpeg_b64': jpeg_b64()})
        await socket.send_json({'type': 'turn.commit', 'turn_id': turn_id})
        seen = []
        while not any(item['type'] == 'response.done' for item in seen):
            item = await self.recv(socket)
            self.assertNotIn(SECRET, json.dumps(item))
            seen.append(item)
        return seen

    async def test_page_and_status_do_not_need_a_live_model(self):
        page = await self.client.get('/teacher-realtime')
        self.assertEqual(page.status, 200)
        self.assertIn('成人云端联调', await page.text())
        status = await self.client.get('/api/teacher/realtime/status')
        body = await status.json()
        self.assertTrue(body['ready'])
        self.assertEqual(body['mode'], 'manual')
        self.assertNotIn(SECRET, json.dumps(body))

    async def test_duplex_bridge_continues_input_and_cancels_on_barge_in(self):
        ws = await self.client.ws_connect('/ws/classroom/duplex')
        self.assertEqual((await self.recv(ws))['mode'], 'server_vad')
        await ws.send_json({'type': 'session.start'})
        self.assertEqual((await self.recv(ws))['type'], 'error')
        self.assertEqual(self.fake.connections, 0)
        await ws.send_json({'type': 'session.start', 'confirm_self': True})
        self.assertEqual((await self.recv(ws))['type'], 'session.ready')
        self.assertEqual(self.fake.events[0]['session']['turn_detection']['type'], 'server_vad')
        await self.fake.socket.send_json({'type': 'response.created', 'response': {'id': 'r1'}})
        self.assertEqual((await self.recv(ws))['response_id'], 'r1')
        await ws.send_json({'type': 'audio.append', 'pcm16_b64': pcm(b'ab')})
        await self.fake.socket.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u2'})
        self.assertEqual((await self.recv(ws))['item_id'], 'u2')
        await self.fake.socket.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                                         'item_id': 'u1', 'transcript': '上一句话'})
        self.assertEqual((await self.recv(ws))['item_id'], 'u1')
        await ws.close()
        await asyncio.wait_for(self.fake.closed.wait(), 2)
        kinds = [event['type'] for event in self.fake.events]
        self.assertIn('input_audio_buffer.append', kinds)
        self.assertIn('response.cancel', kinds)
        self.assertNotIn('input_audio_buffer.commit', kinds)

    async def test_confirmation_required_before_upstream(self):
        socket = await self.client.ws_connect('/ws/teacher/realtime')
        await self.recv(socket)
        await socket.send_json({'type': 'session.start', 'confirm_self': True, 'confirm_props': False})
        message = await self.recv(socket)
        self.assertEqual(message['type'], 'error')
        self.assertIn('道具', message['message'])
        self.assertEqual(self.fake.connections, 0)
        await socket.close()

    async def test_two_manual_turns_keep_audio_before_image_and_one_connection(self):
        socket = await self.open_session()
        first = await self.finish_turn(socket, 'turn-1', b'\x11\x11')
        second = await self.finish_turn(socket, 'turn-2', b'\x22\x22')
        self.assertEqual(self.fake.connections, 1)
        self.assertEqual(self.fake.violations, [])
        self.assertEqual(self.fake.models, ['qwen3.8-omni-flash-realtime'])
        self.assertEqual(self.fake.authorizations, [f'Bearer {SECRET}'])
        self.assertEqual(self.fake.workspaces, [WORKSPACE])
        session = self.fake.events[0]['session']
        self.assertIsNone(session['turn_detection'])
        self.assertEqual(session['audio']['input']['format']['sample_rate'], 16000)
        self.assertEqual(session['audio']['output']['format']['sample_rate'], 24000)
        kinds = [event['type'] for event in self.fake.events]
        appends = [index for index, kind in enumerate(kinds) if kind == 'input_audio_buffer.append']
        images = [index for index, kind in enumerate(kinds) if kind == 'input_image_buffer.append']
        commits = [index for index, kind in enumerate(kinds) if kind == 'input_audio_buffer.commit']
        creates = [index for index, kind in enumerate(kinds) if kind == 'response.create']
        self.assertEqual(len(creates), 2)
        for index in range(2):
            self.assertLess(appends[index], images[index])
            self.assertLess(images[index], commits[index])
            self.assertLess(commits[index], creates[index])
        for seen in (first, second):
            self.assertTrue(any(item['type'] == 'response.text' and item['delta'] == '看到道具' for item in seen))
            self.assertTrue(any(item['type'] == 'response.audio' and item['pcm24_b64'] for item in seen))
            self.assertTrue(any(item['type'] == 'input.transcript' and item['text'] == '红色积木' for item in seen))
        await socket.send_json({'type': 'session.end'})
        closed = await self.recv(socket)
        self.assertEqual(closed['type'], 'session.closed')
        await socket.close()

    async def test_image_without_audio_and_stale_turn_never_reach_upstream(self):
        socket = await self.open_session()
        await socket.send_json({'type': 'turn.begin', 'turn_id': 'turn-1'})
        await self.recv(socket)
        await socket.send_json({'type': 'image.append', 'turn_id': 'turn-1', 'jpeg_b64': jpeg_b64()})
        await socket.send_json({'type': 'turn.commit', 'turn_id': 'turn-1'})
        rejected = await self.recv(socket)
        self.assertEqual(rejected['type'], 'error')
        self.assertNotIn('input_image_buffer.append', [event['type'] for event in self.fake.events])

        await self.finish_turn(socket, 'turn-2', b'\x33\x33')
        self.fake.hold_done.set()
        await socket.send_json({'type': 'turn.begin', 'turn_id': 'turn-3'})
        await self.recv(socket)
        stale = pcm(b'\x44\x44')
        await socket.send_json({'type': 'audio.append', 'turn_id': 'turn-2', 'pcm16_b64': stale})
        stale_error = await self.recv(socket)
        self.assertEqual(stale_error['type'], 'error')
        await socket.send_json({'type': 'audio.append', 'turn_id': 'turn-3', 'pcm16_b64': pcm(b'\x55\x55')})
        await socket.send_json({'type': 'image.append', 'turn_id': 'turn-3', 'jpeg_b64': jpeg_b64()})
        await socket.send_json({'type': 'turn.commit', 'turn_id': 'turn-3'})
        while True:
            item = await self.recv(socket)
            if item['type'] == 'response.done':
                break
        forwarded = [event.get('audio') for event in self.fake.events if event['type'] == 'input_audio_buffer.append']
        self.assertNotIn(stale, forwarded)
        self.assertEqual(self.fake.violations, [])
        await socket.close()

    async def test_overlapping_turn_is_rejected_until_response_finishes(self):
        self.fake.hold_done.clear()
        socket = await self.open_session()
        await socket.send_json({'type': 'turn.begin', 'turn_id': 'turn-1'})
        await self.recv(socket)
        await socket.send_json({'type': 'audio.append', 'turn_id': 'turn-1', 'pcm16_b64': pcm(b'\x66\x66')})
        await socket.send_json({'type': 'image.append', 'turn_id': 'turn-1', 'jpeg_b64': jpeg_b64()})
        await socket.send_json({'type': 'turn.commit', 'turn_id': 'turn-1'})
        await socket.send_json({'type': 'turn.begin', 'turn_id': 'turn-early'})
        seen = []
        while not any(item['type'] == 'error' and '上一轮' in item['message'] for item in seen):
            seen.append(await self.recv(socket))
        self.fake.hold_done.set()
        while not any(item['type'] == 'response.done' for item in seen):
            seen.append(await self.recv(socket))
        self.assertEqual(self.fake.connections, 1)
        await socket.close()

    async def test_bad_media_is_rejected_locally(self):
        socket = await self.open_session()
        await socket.send_json({'type': 'turn.begin', 'turn_id': 'turn-1'})
        await self.recv(socket)
        await socket.send_json({'type': 'audio.append', 'turn_id': 'turn-1', 'pcm16_b64': base64.b64encode(b'\x00\x01\x02').decode()})
        bad_pcm = await self.recv(socket)
        self.assertEqual(bad_pcm['type'], 'error')
        await socket.send_json({'type': 'image.append', 'turn_id': 'turn-1', 'jpeg_b64': base64.b64encode(b'not-a-jpeg').decode()})
        bad_image = await self.recv(socket)
        self.assertIn('JPEG', bad_image['message'])
        self.assertNotIn('input_audio_buffer.append', [event['type'] for event in self.fake.events])
        await socket.close()

    async def test_upstream_error_redacts_secret(self):
        self.current = self.settings()
        self.fake.fail_message = f'Invalid API Key {SECRET}'
        socket = await self.client.ws_connect('/ws/teacher/realtime')
        await self.recv(socket)
        with self.assertLogs('desktopcat.qwen', level='WARNING') as captured:
            await socket.send_json({'type': 'session.start', 'confirm_self': True, 'confirm_props': True})
            message = await self.recv(socket)
        self.assertEqual(message['type'], 'error')
        self.assertNotIn(SECRET, message['message'])
        self.assertNotIn(SECRET, '\n'.join(captured.output))
        self.assertIn('鉴权', message['message'])
        await socket.close()

    async def test_browser_disconnect_closes_upstream(self):
        socket = await self.open_session()
        self.fake.closed.clear()
        await socket.close()
        await asyncio.wait_for(self.fake.closed.wait(), 3)
        self.assertEqual(self.fake.connections, 1)

    async def test_app_cleanup_closes_upstream(self):
        socket = await self.open_session()
        self.fake.closed.clear()
        await qwen.close_bridges(self.app)
        await asyncio.wait_for(self.fake.closed.wait(), 3)
        await socket.close()
