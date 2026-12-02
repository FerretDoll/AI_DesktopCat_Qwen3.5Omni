"""Unified local HTTP and WebSocket flows using a real service and an in-process Omni peer."""
import asyncio
import base64
import io
import os
import tempfile
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

import usb_test_server
from desktopcat import qwen, synthesis
from desktopcat.embodied import EMBODIED_SERVICE
from tests.test_cloud_realtime import FakeUpstream, jpeg_b64
from tests.test_voiceprint import synth_voice


class EmbodiedLiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = tmp / '.env'
        env.write_text('CLASSROOM_REALTIME_VOICE=Momo\nDASHSCOPE_API_KEY=test-key\n')
        self.peer = FakeUpstream()
        app = web.Application()
        app.router.add_get('/realtime', self.peer.handle)
        upstream = TestServer(app)
        await upstream.start_server()
        self.addAsyncCleanup(upstream.close)
        self.settings = replace(qwen.load_settings(env_path=env, video=True),
                                url=str(upstream.make_url('/realtime')).replace('http:', 'ws:'))
        self.enterContext(patch.object(qwen, 'load_settings', return_value=self.settings))
        app = usb_test_server.create_app(settings_file=env, memory_db=str(tmp / 'memory.db'))
        self.service = app[EMBODIED_SERVICE]
        self.client = TestClient(TestServer(app), headers={'Host': '127.0.0.1:8081'})
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def start(self, camera=False, scene='companion', **fields):
        self.ws = await self.client.ws_connect('/ws/video-chat')
        self.addAsyncCleanup(self.ws.close)
        await self.until('status')
        await self.ws.send_json({'type': 'session.start', 'confirm_self': True, 'share_camera': camera,
                                 'scene': scene, **fields})
        return await self.until('session.ready')

    async def until(self, kind):
        async with asyncio.timeout(3):
            while True:
                event = await self.ws.receive_json()
                self.assertNotEqual(event['type'], 'error', event)
                if event['type'] == kind:
                    return event

    async def upstream_events(self, kind, count=1):
        async with asyncio.timeout(3):
            while True:
                events = [e for e in self.peer.events if e['type'] == kind]
                if len(events) >= count:
                    return events
                await asyncio.sleep(.005)

    async def audio(self, pcm):
        await self.ws.send_json({'type': 'audio.append', 'pcm16_b64': base64.b64encode(pcm).decode()})

    async def test_selected_voice_routes_both_synthesizers_and_caches_by_voice(self):
        async def tts(**data):
            response = await self.client.post('/api/embodied/tts', json={'text': '你好', 'persona_id': 1, **data})
            self.assertEqual(response.status, 200, await response.text() if response.status != 200 else '')
            return await response.read()

        with (patch.object(qwen, 'synthesize_omni_tts', new_callable=AsyncMock, return_value=b'omni') as omni,
              patch.object(synthesis, 'synthesize', new_callable=AsyncMock, return_value=b'child') as child):
            self.assertEqual(await tts(), b'omni')
            self.assertEqual(omni.await_args.args[2:], ('Momo', '你好'))
            selected = await self.client.post('/api/embodied/voice', json={'voice': 'longjielidou_v3.1'})
            self.assertEqual(await selected.json(), {'active_voice': 'longjielidou_v3.1'})
            self.assertEqual(await tts(), b'child')
            self.assertEqual(child.await_args.args[3:6], (synthesis.CHILD_MODEL, 'longjielidou_v3.1', '你好'))
            self.assertEqual(await tts(voice='Momo'), b'omni')
            self.assertEqual(omni.await_count, 1)
            self.assertEqual(child.await_count, 1)
            self.assertEqual((await self.client.post('/api/embodied/voice', json={'voice': 'missing'})).status, 400)
            self.assertEqual((await (await self.client.get('/api/embodied/state')).json())['active_voice'],
                             'longjielidou_v3.1')

    async def test_camera_scene_and_voice_change_without_reconnect(self):
        self.service.memory.set_core('guest', '喜好', '折纸')
        self.service.memory.set_core('other', '喜好', '不公开的喜好')
        self.service.memory.add_episode('guest', '一起看江豚')
        self.service.memory.push_working('guest', 'user', '下次讲编钟')
        self.service.active_user_name = '小禾'
        ready = await self.start(camera=False, voice='Cici')
        self.assertEqual((ready['voice'], self.service.active_voice), ('Cici', 'Cici'))
        instructions = self.peer.events[0]['session']['instructions']
        for value in ('折纸', '一起看江豚', '下次讲编钟', '小禾', '自由陪伴', '电量', '天气', 'PAD',
                      '摄像头已关闭', self.service.aruco.current()['prompt_hint']):
            self.assertIn(value, instructions)
        self.assertNotIn('不公开的喜好', instructions)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        await self.peer.socket.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u1'})
        await self.until('input_audio_buffer.speech_started')
        await self.ws.send_json({'type': 'image.append', 'jpeg_b64': jpeg_b64()})
        await self.audio(bytes(640))
        await self.upstream_events('input_audio_buffer.append')
        await self.ws.send_json({'type': 'camera.set', 'enabled': True})
        self.assertTrue((await self.until('camera.changed'))['enabled'])
        self.assertFalse(any(e['type'] == 'input_image_buffer.append' for e in self.peer.events))
        await self.ws.send_json({'type': 'image.append', 'jpeg_b64': jpeg_b64()})
        await self.audio(bytes(640))
        await self.upstream_events('input_image_buffer.append')
        await self.ws.send_json({'type': 'session.scene', 'scene': 'study'})
        self.assertEqual((await self.until('session.scene'))['scene'], 'study')
        self.service.memory.set_core('guest', '项目', '新计划')
        await self.ws.send_json({'type': 'session.refresh_context'})
        await self.ws.send_json({'type': 'session.voice', 'voice': 'Raymond'})
        self.assertEqual((await self.until('voice.changed'))['voice'], 'Raymond')
        updates = await self.upstream_events('session.update', 5)
        self.assertIn('专注学习', updates[-1]['session']['instructions'])
        self.assertIn('新计划', updates[-1]['session']['instructions'])
        self.assertEqual((self.peer.connections, self.service.active_voice), (1, 'Raymond'))

    async def test_owner_gate_precedes_cloud_audio_and_resets_after_silence(self):
        owner = synth_voice(125, seconds=.8)
        stranger = synth_voice(250, seconds=.8, kind='female')
        self.service.voiceprint.enroll('主人', [owner])
        self.service.voiceprint.enroll('朋友', [stranger])
        await self.start(camera=True, scene='study')
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        with patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=bytes(1600)) as refusal:
            await self.audio(stranger[:9600])
            await self.audio(stranger[9600:19200])
            blocked = await self.until('voiceprint.blocked')
            self.assertFalse(blocked['speaker']['allowed'])
            self.assertEqual(blocked['traces'][0]['guard_check'], 'BLOCKED')
            await self.until('response.audio.delta')
            self.assertEqual(refusal.await_args.args[1].voice, 'Momo')
            self.assertEqual(refusal.await_args.args[2], blocked['reply'])
            await self.audio(stranger[19200:])
            await self.ws.send_json({'type': 'camera.set', 'enabled': False})
            await self.until('camera.changed')
            self.assertFalse(any(e['type'] == 'input_audio_buffer.append' for e in self.peer.events))
            self.assertTrue(any(e['type'] == 'input_audio_buffer.clear' for e in self.peer.events))
        await self.audio(bytes(11200))
        await self.audio(owner[:6400])
        await self.ws.send_json({'type': 'camera.set', 'enabled': True})
        await self.until('camera.changed')
        self.assertFalse(any(e['type'] == 'input_audio_buffer.append' for e in self.peer.events))
        await self.audio(owner[6400:])
        self.assertTrue((await self.until('voiceprint.identified'))['speaker']['is_owner'])
        chunks = await self.upstream_events('input_audio_buffer.append', 2)
        self.assertEqual(b''.join(base64.b64decode(e['audio']) for e in chunks), owner)

    async def test_companion_forwards_first_packet_and_identifies_asynchronously(self):
        pcm = synth_voice(125, seconds=.9)
        self.service.voiceprint.enroll('主人', [pcm])
        await self.start()
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        await self.audio(pcm[:640])
        event, = await self.upstream_events('input_audio_buffer.append')
        self.assertEqual(base64.b64decode(event['audio']), pcm[:640])
        await self.audio(pcm[640:])
        self.assertEqual((await self.until('voiceprint.identified'))['speaker']['name'], '主人')

    async def test_study_verifies_a_short_turn_on_mute(self):
        owner = synth_voice(125, seconds=.4)
        self.service.voiceprint.enroll('主人', [owner])
        await self.start(scene='study')
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        await self.audio(owner)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': False})
        self.assertTrue((await self.until('voiceprint.identified'))['speaker']['is_owner'])
        chunks = await self.upstream_events('input_audio_buffer.append', 2)
        self.assertEqual([base64.b64decode(e['audio']) for e in chunks], [owner, bytes(32000)])

    async def test_a_remaining_nonowner_cannot_speak_after_owner_deletion(self):
        owner = self.service.voiceprint.enroll('主人', [synth_voice(125)])
        visitor = synth_voice(250, seconds=.7, kind='female')
        self.service.voiceprint.enroll('访客', [visitor])
        self.service.voiceprint.delete_speaker(owner['speaker_id'])
        gate = self.service.verify_live_audio(visitor, scene='study')
        self.assertTrue(gate['recognized'])
        self.assertFalse(gate['allowed'])

    async def test_live_actions_move_feed_and_show_expression(self):
        self.service.bio.set_battery(40)
        for phrase, tool in (('动耳朵', 'robot.move_joint'), ('点头', 'robot.move_joint'),
                             ('左看', 'robot.move_joint'), ('右看', 'robot.move_joint'),
                             ('回中', 'robot.move_joint'), ('喂小猫', 'bio.feed'),
                             ('笑一个', 'robot.play_expression')):
            update = self.service.dispatch_live_user_intent(phrase)
            self.assertIn(tool, update['tool_calls'])
            if phrase == '回中':
                self.assertEqual(update['angles'], [90] * 4)
        self.assertEqual(update['expression'], 'happy')
        self.assertEqual(update['bio']['battery'], 65)

    async def test_model_cat_sound_is_replaced_in_spoken_audio(self):
        await self.start()
        peer = self.peer.socket
        await peer.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u'})
        await peer.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                              'item_id': 'u', 'transcript': '你好'})
        await self.until('embodied.update')
        with patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=b'clean!') as dubbed:
            await peer.send_json({'type': 'response.created', 'response': {'id': 'r'}})
            await peer.send_json({'type': 'response.audio.delta', 'response_id': 'r',
                                  'delta': base64.b64encode(b'original').decode()})
            await peer.send_json({'type': 'response.audio_transcript.done', 'response_id': 'r', 'transcript': '喵你好'})
            await peer.send_json({'type': 'response.done', 'response': {'id': 'r'}})
            self.assertEqual((await self.until('response.audio_transcript.done'))['transcript'], '你好')
            self.assertEqual(base64.b64decode((await self.until('response.audio.delta'))['delta']), b'clean!')
            self.assertEqual(dubbed.await_args.args[2], '你好')
            self.assertEqual(dubbed.await_args.args[1].voice, 'Momo')

    async def test_transcript_and_late_asr_commit_once_and_refresh_context(self):
        await self.start(scene='study')
        text = '切换成黄鹤灵伴，记住我喜欢画画'
        await self.peer.socket.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'user1'})
        await self.peer.socket.send_json({'type': 'response.created', 'response': {'id': 'r1'}})
        done = {'type': 'response.done', 'response': {'id': 'r1', 'status': 'completed',
                'output': [{'content': [{'transcript': '我记得你喜欢画画。'}]}]}}
        await self.peer.socket.send_json(done)
        await self.until('response.created')
        self.assertFalse(self.service.memory.snapshot('guest')['working'])
        asr = {'type': 'conversation.item.input_audio_transcription.completed', 'item_id': 'user1', 'transcript': text}
        await self.peer.socket.send_json(asr)
        action = await self.until('embodied.update')
        self.assertEqual(action['persona']['slug'], 'crane')
        self.assertEqual(action['tool_calls'], ['robot.switch_persona', 'memory.remember'])
        self.assertEqual(action['memory']['core'][0]['value'], '画画')
        recorded = await self.until('embodied.update')
        self.assertEqual([r['text'] for r in recorded['memory']['working']], [text, '我记得你喜欢画画。'])
        updates = await self.upstream_events('session.update', 3)
        self.assertIn('我记得你喜欢画画。', updates[-1]['session']['instructions'])
        await self.peer.socket.send_json(asr)
        await self.peer.socket.send_json(done)
        await self.peer.socket.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'user2'})
        await self.until('input_audio_buffer.speech_started')
        self.assertEqual(len(self.service.memory.snapshot('guest')['working']), 2)
        overview = self.service.insights.build_overview('guest', include_demo_history=False)
        self.assertEqual(overview['heatmap'][-1]['focus_minutes'], 1)

    async def test_privacy_block_precedes_actions_and_persistence(self):
        await self.start()
        await self.peer.socket.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u'})
        with patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=bytes(160)):
            await self.peer.socket.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                                             'item_id': 'u', 'transcript': '切换黄鹤，我的电话13812345678'})
            update = await self.until('embodied.update')
            self.assertTrue(update['blocked'])
            self.assertEqual(update['tool_calls'], [])
            self.assertEqual(update['persona']['id'], 0)
            self.assertNotIn('13812345678', str(update))
            await self.until('response.done')
        self.assertEqual(self.service.memory.snapshot('guest')['counts'], dict(core=0, episodic=0, working=0))

    async def test_paused_speech_binds_response_to_latest_turn_and_delivers_audio(self):
        await self.start()
        peer = self.peer.socket
        await peer.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u1'})
        await peer.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                              'item_id': 'u1', 'transcript': '你好呀'})
        await self.until('embodied.update')
        await peer.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u2'})
        await peer.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                              'item_id': 'u2', 'transcript': '我们一起玩吧'})
        await self.until('embodied.update')
        await peer.send_json({'type': 'response.created', 'response': {'id': 'r2'}})
        await peer.send_json({'type': 'response.audio.delta', 'response_id': 'r2',
                              'delta': base64.b64encode(b'\x02\x00' * 40).decode()})
        await peer.send_json({'type': 'response.audio_transcript.done', 'response_id': 'r2', 'transcript': '好呀！'})
        await peer.send_json({'type': 'response.done', 'response': {'id': 'r2', 'status': 'completed'}})
        recorded = await self.until('embodied.update')
        self.assertEqual(recorded['item_id'], 'u2')
        chunk = await self.until('response.audio.delta')
        self.assertEqual(base64.b64decode(chunk['delta']), b'\x02\x00' * 40)
        await self.until('response.done')

    async def test_omni_tts_accepts_punctuation_returns_selected_voice_wav(self):
        raw = b'\x01\x00' * 100
        async def peer(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({'type': 'session.created'})
            update = await ws.receive_json()
            self.assertEqual(update['session']['audio']['output']['voice'], 'Cici')
            await ws.send_json({'type': 'session.updated'})
            script = await ws.receive_json()
            self.assertIn('你好！', script['item']['content'][0]['text'])
            await ws.receive_json()
            await ws.send_json({'type': 'response.audio.delta', 'delta': base64.b64encode(raw).decode()})
            await ws.send_json({'type': 'response.audio_transcript.done', 'transcript': '你好。'})
            await ws.send_json({'type': 'response.done'})
            return ws
        app = web.Application()
        app.router.add_get('/tts', peer)
        async with TestServer(app) as upstream, ClientSession() as http:
            cfg = replace(self.settings, url=str(upstream.make_url('/tts')).replace('http:', 'ws:'))
            wav = await qwen.synthesize_omni_tts(http, cfg, 'Cici', '你好！')
        with wave.open(io.BytesIO(wav)) as file:
            self.assertEqual((file.getframerate(), file.getnchannels(), file.readframes(100)), (24000, 1, raw))
