import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from dotenv import dotenv_values

import usb_test_server
from desktopcat import ai_settings, qwen
from scripts.render_classroom_voice import synthesis_settings


class AISettingsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / '.env'
        self.file.write_text("# existing\nASR_DEBUG_RAW=0\nDASHSCOPE_API_KEY='fixture-general'\n")
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(TestServer(usb_test_server.create_app(settings_file=self.file, memory_db=':memory:')),
                                 headers={'Host': '127.0.0.1:8081'})
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def get(self):
        res = await self.client.get('/api/ai-settings')
        self.assertEqual(res.headers['Cache-Control'], 'no-store')
        return await res.json()

    async def change(self, changes, revision=None, **kwargs):
        version = revision or (await self.get())['revision']
        return await self.client.patch('/api/ai-settings', json={'revision': version, 'changes': changes}, **kwargs)

    async def test_secrets_write_only_and_scoped_clients_use_their_keys(self):
        self.assertNotIn('fixture-general', str(await self.get()))
        result = await self.change({
            'CLASSROOM_REALTIME_API_KEY': 'fixture-classroom', 'CLASSROOM_REALTIME_MODEL': 'qwen3.5-omni-plus-realtime',
            'CLASSROOM_REALTIME_VOICE': 'Ethan', 'CLASSROOM_REALTIME_ASR': 'gummy-realtime-v1',
            'QWEN_REALTIME_API_KEY': 'fixture-robot', 'DASHSCOPE_WORKSPACE_ID': 'fixture-space',
            'QWEN_TTS_API_KEY': 'fixture-voice', 'QWEN_TTS_MODEL': 'qwen-audio-3.1-tts-flash',
            'QWEN_TTS_URL': 'https://dashscope.aliyuncs.com' + ai_settings.TTS_PATH,
            'QWEN_TTS_VOICE': 'anotherVoice',
        })
        self.assertEqual(result.status, 200)
        snapshot = await result.text()
        for key in ('fixture-general', 'fixture-classroom', 'fixture-robot', 'fixture-voice'):
            self.assertNotIn(key, snapshot)
        status = await self.client.get('/api/classroom/realtime/status')
        self.assertEqual((await status.json())['voice'], 'Ethan')
        cfg = qwen.load_settings(env_path=self.file)
        self.assertEqual((cfg.key, cfg.model, cfg.transcription_model),
                         ('fixture-classroom', 'qwen3.5-omni-plus-realtime', 'gummy-realtime-v1'))
        self.assertEqual(dotenv_values(self.file)['QWEN_REALTIME_API_KEY'], 'fixture-robot')
        self.assertEqual(synthesis_settings(self.file)[1:], ('fixture-voice', 'qwen-audio-3.1-tts-flash', 'anotherVoice'))
        if os.name != 'nt':
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertIn('# existing\nASR_DEBUG_RAW=0', self.file.read_text())
        self.assertEqual((await self.change({'CLASSROOM_REALTIME_API_KEY': None})).status, 200)
        self.assertEqual(qwen.load_settings(env_path=self.file).key, 'fixture-general')

    async def test_conflicts_validation_and_locked_environment_are_atomic(self):
        old = (await self.get())['revision']
        await self.change({'DASHSCOPE_WORKSPACE_ID': 'new-space'}, old)
        expected = self.file.read_bytes()
        self.assertEqual((await self.change({'DASHSCOPE_API_KEY': None}, old)).status, 409)
        for changes in ({'OTHER': 'bad'}, {'QWEN_TTS_URL': 'https://example.org/'},
                        {'CLASSROOM_REALTIME_MODEL': 'bad\nVAR=x'}, {'DASHSCOPE_API_KEY': ''},
                        {'QWEN_TEXT_MODEL': '${DASHSCOPE_API_KEY}'}, {'QWEN_OMNI_VOICE': None}):
            self.assertEqual((await self.change(changes)).status, 400)
        with patch.dict(os.environ, {'DASHSCOPE_API_KEY': 'fixture-env'}):
            secret = (await self.get())['groups'][0]['fields'][0]
            self.assertTrue(secret['managed'] and secret['configured'])
            self.assertNotIn('value', secret)
            self.assertEqual((await self.change({'DASHSCOPE_API_KEY': 'fixture-new'})).status, 400)
        self.assertEqual(self.file.read_bytes(), expected)

    async def test_next_duplex_session_reads_saved_config_without_interrupting_first(self):
        opened = []

        async def open_upstream(bridge):
            session = bridge.configure(bridge.settings)['session']
            opened.append((bridge.settings.key, session['audio']['output']['voice']))

        with patch.object(qwen.DuplexBridge, '_open_upstream', open_upstream):
            first = await self.client.ws_connect('/ws/classroom/duplex')
            await first.receive_json()
            await first.send_json({'type': 'session.start', 'confirm_self': True})
            self.assertEqual((await first.receive_json())['type'], 'session.ready')
            await self.change({'CLASSROOM_REALTIME_API_KEY': 'fixture-new', 'CLASSROOM_REALTIME_VOICE': 'NewVoice'})
            second = await self.client.ws_connect('/ws/classroom/duplex')
            await second.receive_json()
            await second.send_json({'type': 'session.start', 'confirm_self': True})
            self.assertEqual((await second.receive_json())['type'], 'session.ready')
            self.assertEqual(opened, [('fixture-general', 'Tina'), ('fixture-new', 'NewVoice')])
            self.assertFalse(first.closed)
            await first.close()
            await second.close()

    async def test_custom_compat_gateway_needs_a_new_key_for_its_origin(self):
        first = 'https://one.example/v1'
        second = 'https://two.example/v1'
        self.assertEqual((await self.change({'DASHSCOPE_COMPAT_BASE': first})).status, 400)
        self.assertEqual((await self.change({'DASHSCOPE_COMPAT_BASE': first, 'QWEN_COMPAT_API_KEY': 'fixture-one'})).status, 200)
        self.assertEqual((await self.change({'DASHSCOPE_COMPAT_BASE': second})).status, 400)
        self.assertEqual((await self.change({'DASHSCOPE_COMPAT_BASE': second, 'QWEN_COMPAT_API_KEY': 'fixture-two'})).status, 200)
        self.assertEqual(dotenv_values(self.file)['DASHSCOPE_COMPAT_BASE'], second)
        self.assertEqual((await self.change({'QWEN_COMPAT_API_KEY': None})).status, 200)
        self.assertEqual(dotenv_values(self.file)['QWEN_COMPAT_API_KEY'], '')
        self.assertEqual((await self.change({'DASHSCOPE_COMPAT_BASE': '', 'QWEN_COMPAT_API_KEY': None})).status, 200)

    async def test_page_entry_points_and_cross_site_write_protection(self):
        for route in ('/', '/embodied'):
            response = await self.client.get(route, allow_redirects=False)
            self.assertEqual(response.status, 200, route)
            entry = await response.text()
            for item in ('<title>知途慧伴</title>', 'id="embodiedTwin"', 'id="settingsDialog"',
                         'id="callMic"', 'id="callVoice"', 'id="voicePreview"'):
                self.assertIn(item, entry)
            for material in ('book', 'stroke'):
                self.assertIn(f'href="/api/embodied/learning/material-print/{material}" '
                              'target="_blank" rel="noopener"', entry)
            self.assertEqual(entry.count('target="_blank"'), 2)
        for route, target in (('/hardware', '/?tab=hardware'), ('/settings', '/?modal=settings'),
                              ('/video-chat', '/?tab=chat&mode=video')):
            redirect = await self.client.get(route, allow_redirects=False)
            self.assertEqual(redirect.status, 302)
            self.assertEqual(redirect.headers['Location'], target)
            self.assertEqual(await (await self.client.get(target)).text(), entry)
        self.assertNotIn('千问演示', entry)
        self.assertNotIn('data-activity="cloud"', entry)
        voices = await (await self.client.get('/api/classroom/realtime/status')).json()
        self.assertEqual(voices['voice'], 'longjielidou_v3.1')
        self.assertIn('longling_v3.1', voices['video_voices'])
        for path in voices['voice_samples'].values():
            sample = await self.client.get(path)
            self.assertEqual(sample.status, 200)
            self.assertEqual((await sample.read())[:4], b'RIFF')
        for route in ('/teacher-realtime', '/ws/teacher/realtime', '/api/teacher/realtime/status',
                      '/static/teacher-realtime.html', '/static/teacher-realtime.js',
                      '/static/teacher-realtime.css', '/static/teacher-pcm-worklet.js'):
            self.assertEqual((await self.client.get(route)).status, 404, route)
        origin = {'Origin': 'https://other.example'}
        self.assertEqual((await self.change({'DASHSCOPE_API_KEY': None}, headers=origin)).status, 403)
        self.assertEqual((await self.client.patch('/api/ai-settings', data='invalid')).status, 415)
