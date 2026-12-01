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

    def test_default_config_needs_key_and_hides_secrets(self):
        missing = self.load('')
        self.assertFalse(missing.ready)
        self.assertIn('API_KEY', missing.reason)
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
        self.assertEqual(settings.public()['mode'], 'server_vad')
        self.assertEqual(settings.public()['input_sample_rate'], 16000)
        self.assertEqual(settings.public()['output_sample_rate'], 24000)

    def test_shell_overrides_file_and_empty_shell_clears_key(self):
        settings = self.load(
            f'DASHSCOPE_API_KEY=sk-file-value\nDASHSCOPE_WORKSPACE_ID=fromfile\nCLASSROOM_REALTIME_VOICE=Tina\n',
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
            'CLASSROOM_REALTIME_MODEL': 'qwen3.5-omni-plus-realtime',
            'QWEN_REALTIME_WS_URL': 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime',
            'CLASSROOM_REALTIME_ASR': 'gummy-realtime-v1',
            'CLASSROOM_REALTIME_VOICE': 'Sunnybobi',
            'QWEN_REALTIME_READY_TIMEOUT': '4',
        })
        self.assertTrue(settings.ready)
        self.assertTrue(settings.legacy)
        self.assertFalse(settings.workspace_bound)
        self.assertEqual(settings.voice, 'Sunnybobi')
        self.assertEqual(settings.ready_timeout, 4)
        session = qwen.DuplexBridge.configure(settings)['session']
        self.assertEqual(session['turn_detection']['type'], 'server_vad')
        self.assertNotIn('sample_format', session['audio']['input']['format'])
        self.assertEqual(session['audio']['input']['format']['sample_rate'], 16000)
        self.assertEqual(session['audio']['output']['format'], {'type': 'pcm', 'sample_rate': 24000})
        self.assertEqual(session['input_audio_transcription']['model'], 'gummy-realtime-v1')
        self.assertEqual(session['voice'], 'Sunnybobi')

    def test_classroom_uses_38_and_tina_on_both_beijing_gateways(self):
        for workspace in ('', WORKSPACE):
            with self.subTest(workspace=bool(workspace)), tempfile.TemporaryDirectory() as directory:
                cfg = qwen.load_settings({
                    'DASHSCOPE_API_KEY': SECRET, 'DASHSCOPE_WORKSPACE_ID': workspace,
                    'QWEN_REALTIME_MODEL': 'qwen3.5-omni-plus-realtime',
                    'QWEN_REALTIME_WS_URL': 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime',
                    'QWEN_REALTIME_VOICE': 'Ethan',
                }, Path(directory) / '.env')
                self.assertTrue(cfg.ready)
                self.assertFalse(cfg.legacy)
                self.assertEqual(cfg.workspace_bound, bool(workspace))
                host = workspace + qwen.BEIJING_SUFFIX if workspace else 'dashscope.aliyuncs.com'
                self.assertEqual(cfg.url, 'wss://' + host + qwen.REALTIME_PATH)
                self.assertEqual(cfg.model, 'qwen3.8-omni-flash-realtime')
                self.assertEqual(qwen.DuplexBridge.configure(cfg)['session']['audio']['output']['voice'], 'Tina')

    def test_38_rejects_international_gateway_and_uses_mono_pcm(self):
        rejected = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'CLASSROOM_REALTIME_MODEL': 'qwen3.8-omni-flash-realtime',
            'QWEN_REALTIME_WS_URL': 'wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime',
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
        session = qwen.DuplexBridge.configure(settings)['session']
        self.assertEqual(session['turn_detection']['type'], 'server_vad')
        self.assertEqual(session['audio']['input']['format']['sample_format'], 's16le')
        self.assertEqual(session['audio']['input']['format']['channels'], 1)
        self.assertEqual(session['audio']['output']['voice'], 'Tina')
        self.assertEqual(session['input_audio_transcription']['model'], 'qwen3-asr-flash-realtime')
        self.assertIn('讲解员', session['instructions'])

    def test_35_supports_public_or_workspace_gateway(self):
        missing = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'CLASSROOM_REALTIME_MODEL': 'qwen3.5-omni-plus-realtime',
        })
        self.assertTrue(missing.ready and missing.legacy)
        settings = self.load('', {
            'DASHSCOPE_API_KEY': SECRET,
            'DASHSCOPE_WORKSPACE_ID': 'space-1',
            'CLASSROOM_REALTIME_MODEL': 'qwen3.5-omni-flash-realtime',
        })
        self.assertTrue(settings.ready)
        self.assertFalse(settings.legacy)
        self.assertTrue(settings.workspace_bound)
        self.assertEqual(settings.model, 'qwen3.5-omni-flash-realtime')
        self.assertNotIn('sample_format', qwen.DuplexBridge.configure(settings)['session']['audio']['input']['format'])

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
                elif kind == 'session.update':
                    await socket.send_json({'type': 'error', 'error': {
                        'code': 'response_cancel_not_active', 'message': 'No active response to cancel'}})
                    await socket.send_json({'type': 'session.updated', 'session': event['session']})
                elif kind == 'input_image_buffer.append' and not self.audio_ready:
                    self.violations.append('image-before-audio')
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

    async def open_session(self, *, video=False):
        socket = await self.client.ws_connect('/ws/video-chat' if video else '/ws/classroom/duplex')
        status = await self.recv(socket)
        self.assertEqual(status['type'], 'status')
        self.assertNotIn(SECRET, json.dumps(status))
        self.assertNotIn(WORKSPACE, json.dumps(status))
        await socket.send_json({'type': 'session.start', 'confirm_self': True, 'share_camera': video})
        ready = await self.recv(socket)
        self.assertEqual(ready['type'], 'session.ready')
        self.assertEqual(ready['input_sample_rate'], 16000)
        self.assertEqual(ready['output_sample_rate'], 24000)
        return socket

    async def test_status_does_not_need_a_live_model(self):
        status = await self.client.get('/api/classroom/realtime/status')
        body = await status.json()
        self.assertTrue(body['ready'])
        self.assertEqual(body['mode'], 'server_vad')
        self.assertNotIn(SECRET, json.dumps(body))

    async def test_spoken_reply_filters_streamed_and_final_captions(self):
        ws = await self.open_session(video=True)
        self.assertIn('不要写或念波浪号', self.fake.events[0]['session']['instructions'])
        for kind, field, value, expected in (
            ('response.audio_transcript.delta', 'delta', '喵～数三', '喵数三'),
            ('response.audio_transcript.delta', 'delta', '〜', ''),
            ('response.audio_transcript.delta', 'delta', '五只~！', '到五只！'),
            ('response.audio_transcript.done', 'transcript', '喵～数三〜五只~！', '喵数三到五只！'),
            ('response.text.delta', 'delta', '你好～', '你好'),
            ('response.text.done', 'text', '你好～', '你好'),
            ('conversation.item.input_audio_transcription.completed', 'transcript', '原话～', '原话～'),
        ):
            await self.fake.socket.send_json({'type': kind, 'response_id': 'r1', field: value})
            packet = await self.recv(ws)
            self.assertEqual(packet[field], expected)
        await ws.close()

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

    async def test_video_call_sends_latest_frame_after_audio_in_the_active_speech_turn(self):
        ws = await self.client.ws_connect('/ws/video-chat')
        self.assertEqual((await self.recv(ws))['mode'], 'server_vad')
        await ws.send_json({'type': 'session.start', 'confirm_self': True})
        self.assertEqual((await self.recv(ws))['type'], 'error')
        self.assertEqual(self.fake.connections, 0)
        await ws.send_json({'type': 'session.start', 'confirm_self': True, 'share_camera': True})
        self.assertEqual((await self.recv(ws))['type'], 'session.ready')
        self.assertEqual(self.fake.models, ['qwen3.8-omni-flash-realtime'])
        self.assertEqual(self.fake.authorizations, [f'Bearer {SECRET}'])
        self.assertEqual(self.fake.workspaces, [WORKSPACE])
        self.assertIn('摄像头画面', self.fake.events[0]['session']['instructions'])
        await ws.send_json({'type': 'microphone.set', 'enabled': True})
        frame = {'type': 'image.append', 'jpeg_b64': jpeg_b64()}
        audio = {'type': 'audio.append', 'pcm16_b64': pcm(b'ab')}
        await ws.send_json(frame)
        await ws.send_json(audio)
        async def wait_audio(count):
            while sum(e['type'] == 'input_audio_buffer.append' for e in self.fake.events) < count:
                await asyncio.sleep(.01)
        await asyncio.wait_for(wait_audio(1), 3)
        self.assertFalse(any(e['type'] == 'input_image_buffer.append' for e in self.fake.events))
        await self.fake.socket.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'video_1'})
        self.assertEqual((await self.recv(ws))['item_id'], 'video_1')
        await ws.send_json(audio)
        await ws.send_json(frame)
        await ws.send_json(audio)
        await asyncio.wait_for(wait_audio(3), 3)
        kinds = [e['type'] for e in self.fake.events]
        self.assertEqual(kinds.count('input_image_buffer.append'), 1)
        self.assertGreater(kinds.index('input_image_buffer.append'), kinds.index('input_audio_buffer.append'))
        self.assertEqual(self.fake.violations, [])
        await ws.close()

    async def test_bad_media_is_rejected_locally(self):
        socket = await self.open_session(video=True)
        await socket.send_json({'type': 'microphone.set', 'enabled': True})
        await socket.send_json({'type': 'audio.append', 'pcm16_b64': base64.b64encode(b'\x00\x01\x02').decode()})
        bad_pcm = await self.recv(socket)
        self.assertEqual(bad_pcm['type'], 'error')
        await socket.send_json({'type': 'image.append', 'jpeg_b64': base64.b64encode(b'not-a-jpeg').decode()})
        bad_image = await self.recv(socket)
        self.assertIn('JPEG', bad_image['message'])
        self.assertNotIn('input_audio_buffer.append', [event['type'] for event in self.fake.events])
        await socket.close()

    async def test_muting_blocks_media_and_finishes_speech_with_silence(self):
        ws = await self.open_session(video=True)
        async def audio(marker):
            await ws.send_json({'type': 'audio.append', 'pcm16_b64': pcm(marker)})

        await audio(b'aa')
        await ws.send_json({'type': 'microphone.set', 'enabled': True})
        await audio(b'bb')
        await ws.send_json({'type': 'microphone.set', 'enabled': False})
        await audio(b'cc')
        await ws.send_json({'type': 'image.append', 'jpeg_b64': jpeg_b64()})
        await ws.send_json({'type': 'microphone.set', 'enabled': False})
        await self.fake.socket.send_json({'type': 'response.audio.delta', 'response_id': 'r', 'delta': pcm(b'xx')})
        self.assertEqual((await self.recv(ws))['type'], 'response.audio.delta')
        await ws.send_json({'type': 'microphone.set', 'enabled': True})
        await audio(b'dd')
        await ws.send_json({'type': 'session.end'})
        self.assertEqual((await self.recv(ws))['type'], 'session.closed')
        await asyncio.wait_for(self.fake.closed.wait(), 3)
        chunks = [base64.b64decode(e['audio']) for e in self.fake.events if 'audio' in e]
        self.assertEqual(chunks, [b'bb' * 80, bytes(32000), b'dd' * 80])
        self.assertFalse(any(e['type'] == 'input_image_buffer.append' for e in self.fake.events))
        await ws.close()

    async def test_voice_selection_before_and_during_one_video_session(self):
        status = await (await self.client.get('/api/classroom/realtime/status')).json()
        self.assertIn('Cici', status['video_voices'])
        self.assertNotIn('Sunnybobi', status['video_voices'])
        legacy = self.settings(model='qwen3.5-omni-plus-realtime', voice='MyVoice')
        self.assertIn('MyVoice', qwen.video_voices(legacy))
        self.assertNotIn('Cici', qwen.video_voices(legacy))
        ws = await self.client.ws_connect('/ws/video-chat')
        await self.recv(ws)
        await ws.send_json({'type': 'session.start', 'confirm_self': True, 'share_camera': True, 'voice': 'Cici'})
        self.assertEqual((await self.recv(ws))['voice'], 'Cici')
        await ws.send_json({'type': 'session.voice', 'voice': 'Momo'})
        self.assertEqual(await self.recv(ws), {'type': 'voice.changed', 'voice': 'Momo'})
        await ws.send_json({'type': 'session.voice', 'voice': 'unknown'})
        rejected = await self.recv(ws)
        self.assertEqual((rejected['type'], rejected['voice']), ('voice.rejected', 'Momo'))
        self.assertEqual(self.fake.connections, 1)
        self.assertEqual([e['session']['audio']['output']['voice'] for e in self.fake.events], ['Cici', 'Momo'])
        self.assertEqual(self.current.voice, 'Tina')
        await ws.close()

    async def test_child_voice_speaks_the_caption_and_stops_on_interruption(self):
        self.current = self.settings(voice='longling_v3.1', tts_url='https://example.invalid/tts')
        ws = await self.open_session(video=True)
        self.assertEqual(self.fake.events[0]['session']['modalities'], ['text'])
        began, cancelled = asyncio.Event(), asyncio.Event()
        calls = []

        async def synth(_http, _settings, voice, text):
            calls.append((voice, text))
            if len(calls) == 2:
                began.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return b'\x01\x00' * 300

        async def reply(rid):
            for event in [
                {'type': 'response.created', 'response': {'id': rid}},
                {'type': 'response.text.done', 'response_id': rid, 'text': '你好～'},
                {'type': 'response.done', 'response': {'id': rid, 'status': 'completed'}},
            ]:
                await self.fake.socket.send_json(event)
            self.assertEqual((await self.recv(ws))['type'], 'response.created')
            self.assertEqual((await self.recv(ws))['text'], '你好')

        with patch.object(qwen, 'child_audio', synth):
            await reply('first')
            audio = await self.recv(ws)
            self.assertEqual((audio['type'], audio['response_id']), ('response.audio.delta', 'first'))
            self.assertEqual((await self.recv(ws))['type'], 'response.done')
            await reply('second')
            await asyncio.wait_for(began.wait(), 2)
            await self.fake.socket.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'next'})
            self.assertEqual((await self.recv(ws))['type'], 'input_audio_buffer.speech_started')
            self.assertTrue(cancelled.is_set())
            self.assertEqual(calls, [('longling_v3.1', '你好')] * 2)
        await ws.close()

    async def test_upstream_error_redacts_secret(self):
        self.current = self.settings()
        self.fake.fail_message = f'Invalid API Key {SECRET}'
        socket = await self.client.ws_connect('/ws/classroom/duplex')
        await self.recv(socket)
        with self.assertLogs('desktopcat.qwen', level='WARNING') as captured:
            await socket.send_json({'type': 'session.start', 'confirm_self': True})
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
