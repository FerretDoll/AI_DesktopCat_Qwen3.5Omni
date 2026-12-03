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

import numpy as np

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

import usb_test_server
from desktopcat import qwen, synthesis
from desktopcat.embodied import EMBODIED_SERVICE, EmbodiedService
from tests.test_cloud_realtime import FakeUpstream, jpeg_b64
from tests.test_voiceprint import synth_voice


def _pcm_at_rms(rms, seconds, kind='noise', seed=1):
    count = int(seconds * 16000)
    count -= count % 320
    if kind == 'speech':
        t = np.arange(count) / 16000
        wave_f = rms * np.sqrt(2.0) * np.sin(2 * np.pi * 440 * t)
    else:
        wave_f = np.random.default_rng(seed).normal(0.0, rms, count)
    return np.clip(np.rint(wave_f), -32768, 32767).astype('<i2').tobytes()


def _peak_frame_rms(pcm):
    samples = np.frombuffer(pcm, dtype='<i2').astype(np.float64)
    usable = samples.size // 320 * 320
    if usable < 320:
        return 0.0
    frames = samples[:usable].reshape(-1, 320)
    return float(np.sqrt(np.mean(frames * frames, axis=1)).max())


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
        self.db_path = str(tmp / 'memory.db')
        app = usb_test_server.create_app(settings_file=env, memory_db=self.db_path)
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

    async def stream_pcm(self, pcm):
        for offset in range(0, len(pcm), 32000):
            await self.audio(pcm[offset:offset + 32000])

    def barge_bridge(self, preflight=True):
        bridge = qwen.VideoDuplexBridge(AsyncMock(), self.settings, self.service)
        self.addAsyncCleanup(bridge.close)
        bridge.privacy_preflight = preflight
        bridge.emit = AsyncMock()
        bridge._send = AsyncMock()
        bridge.active_response = 'old-reply'
        turn = bridge._turn('old-user')
        turn.response = 'old-reply'
        turn.audio.extend(b'queued')
        return bridge, turn

    async def append_during_playback(self, bridge, pcm, *, robot=False, ref=0., active=True):
        await bridge._append_audio({'pcm16_b64': base64.b64encode(pcm).decode(),
                                    'playback_active': active, 'robot_mic': robot, 'ref_rms': ref})

    async def test_laptop_barge_in_cancels_reply_and_retains_onset_in_both_modes(self):
        for preflight in (True, False):
            with self.subTest(preflight=preflight):
                bridge, turn = self.barge_bridge(preflight)
                bridge.narration = asyncio.create_task(asyncio.Event().wait())
                narration = bridge.narration
                first = _pcm_at_rms(600, .14, 'speech')
                last = _pcm_at_rms(900, .02, 'speech')
                await self.append_during_playback(bridge, first)
                bridge.emit.assert_not_awaited()
                bridge._send.assert_not_awaited()
                await self.append_during_playback(bridge, last)
                bridge.emit.assert_awaited_once_with({'type': 'playback.interrupt', 'response_id': 'old-reply'})
                self.assertTrue(narration.cancelled())
                self.assertTrue(turn.interrupted)
                self.assertFalse(turn.audio)
                self.assertEqual(bridge._send.await_args_list[0].args[0], {'type': 'response.cancel'})
                if preflight:
                    self.assertEqual(bytes(bridge.local_audio), first + last)
                    self.assertEqual(bridge._send.await_count, 1)
                else:
                    forwarded = bridge._send.await_args_list[1].args[0]
                    self.assertEqual(base64.b64decode(forwarded['audio']), first + last)
                await bridge._live_response({'delta': 'ignored'}, 'response.audio.delta', turn.response)
                self.assertFalse(turn.audio)

    async def test_websocket_preflight_barge_in_retains_onset_for_local_asr(self):
        await self.start(privacy_preflight=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        await self.peer.socket.send_json({'type': 'response.created', 'response': {'id': 'playing'}})
        await self.until('response.created')
        first = _pcm_at_rms(1200, .16, 'speech')
        with patch.object(self.service, 'recognize_live_audio', return_value='换个话题吧') as asr:
            await self.ws.send_json({'type': 'audio.append', 'pcm16_b64': base64.b64encode(first).decode(),
                                     'playback_active': True, 'robot_mic': False, 'ref_rms': .1})
            interrupted = await self.until('playback.interrupt')
            self.assertEqual(interrupted['response_id'], 'playing')
            await self.upstream_events('response.cancel')
            self.assertFalse(any(e['type'] == 'input_audio_buffer.append' for e in self.peer.events))
            await self.audio(bytes(16000))
            await self.until('voiceprint.identified')
            self.assertTrue(asr.call_args.args[0].startswith(first))

    async def test_robot_echo_is_not_forwarded_and_unenrolled_near_talk_interrupts(self):
        bridge, _ = self.barge_bridge(False)
        for ref in (.035, .08, .03, .12, .055, .04):
            await self.append_during_playback(bridge, _pcm_at_rms(1.4 * ref * 32768, .20, 'speech'),
                                              robot=True, ref=ref)
        bridge.emit.assert_not_awaited()
        bridge._send.assert_not_awaited()
        near = _pcm_at_rms(10500, .36, 'speech')
        await self.append_during_playback(bridge, near, robot=True, ref=.04)
        bridge.emit.assert_awaited_once_with({'type': 'playback.interrupt', 'response_id': 'old-reply'})
        sent = [call.args[0] for call in bridge._send.await_args_list]
        self.assertEqual([event['type'] for event in sent], ['response.cancel', 'input_audio_buffer.append'])
        self.assertEqual(base64.b64decode(sent[1]['audio']), near)

    async def test_robot_barge_in_requires_real_owner_match_and_drops_echo_tail(self):
        owner = synth_voice(125, seconds=1.1, amp=.7)
        visitor = synth_voice(250, seconds=1.1, amp=.7, kind='female')
        self.service.voiceprint.enroll('主人', [owner], role='owner')
        bridge, _ = self.barge_bridge()
        echo = _pcm_at_rms(850, .30, 'speech')
        await self.append_during_playback(bridge, echo, robot=True, ref=.04)
        await self.append_during_playback(bridge, visitor, robot=True, ref=.04)
        await self.append_during_playback(bridge, echo, robot=True, ref=.04)
        bridge.emit.assert_not_awaited()
        bridge._send.assert_not_awaited()
        self.assertFalse(bridge.local_audio)

        first = owner[640:640 + 6 * 3200]  # Start after the synthetic voice's attack ramp.
        for offset in range(0, len(first), 3200):
            await self.append_during_playback(bridge, first[offset:offset + 3200], robot=True, ref=.04)
        bridge.emit.assert_awaited_once_with({'type': 'playback.interrupt', 'response_id': 'old-reply'})
        self.assertEqual(bytes(bridge.local_audio), first)
        await self.append_during_playback(bridge, echo[:3200], robot=True, active=False)
        self.assertEqual(bytes(bridge.local_audio), first + bytes(3200))

    async def test_live_setting_commands_use_verified_speaker_and_persist(self):
        owner_pcm = synth_voice(125, seconds=.8)
        guest_pcm = synth_voice(250, seconds=.8, kind='female')
        self.service._enroll_voice('小禾', owner_pcm, 16000, True, 'owner')
        self.service._enroll_voice('小雨', guest_pcm, 16000, False, 'guest')
        guest = self.service.verify_live_audio(guest_pcm)
        denied = self.service.dispatch_live_user_intent('音量调到百分之二十', speaker=guest)
        self.assertIn('已验证', denied['action_notice'])
        self.assertEqual(denied['profile']['volume'], 80)
        self.assertNotIn('owner_name', denied['profile'])

        owner = self.service.verify_live_audio(owner_pcm)
        commands = (
            ('音量调到百分之六十', 'volume', 60),
            ('输出字数设为一百二十字', 'max_reply_chars', 120),
            ('年龄段改为十八岁以上', 'age_group', '18+'),
            ('关闭只听主人模式', 'owner_only_voice', False),
            ('开启只听主人模式', 'owner_only_voice', True),
            ('把主人名字改成小岚', 'owner_name', '小岚'),
        )
        for command, key, value in commands:
            with self.subTest(command=command):
                result = self.service.dispatch_live_user_intent(command, speaker=owner)
                self.assertIn('settings.update_profile', result['tool_calls'])
                self.assertEqual(result['profile'][key], value)
                self.assertEqual(self.service.state_snapshot()['profile'], result['profile'])
        self.assertEqual(result['active_user']['name'], '小岚')
        self.assertIn(('nickname', '小岚'), [(row['key'], row['value']) for row in result['memory']['core']])
        restarted = EmbodiedService(None, memory_db=self.db_path)
        try:
            self.assertEqual(restarted.state_snapshot()['profile'], result['profile'])
            self.assertEqual(restarted.state_snapshot()['active_user'], result['active_user'])
        finally:
            restarted.close()

    async def test_live_instructions_change_with_profile_age_and_reply_limit(self):
        for age, length, limit in (('3-5', 'short', 80), ('18+', 'detailed', 500)):
            response = await self.client.patch('/api/embodied/profile',
                                               json={'age_group': age, 'reply_length': length, 'max_reply_chars': limit})
            self.assertEqual(response.status, 200)
            instructions = self.service.build_live_instructions()
            self.assertIn(f'不超过 {limit} 字', instructions)
            if age == '3-5':
                self.assertIn('每句只讲一个意思，用熟悉物品打比方', instructions)
                self.assertIn('语音用一个短句直答', instructions)
                self.assertNotIn('面向成年人', instructions)
            else:
                self.assertIn('结论先行，点明关键假设或取舍', instructions)
                self.assertIn('其他细节分轮讲', instructions)
                self.assertNotIn('儿童启蒙', instructions)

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
            self.assertTrue(blocked['silent'])
            self.assertEqual(blocked['traces'][0]['guard_check'], 'BLOCKED')
            await self.audio(stranger[19200:])
            await self.ws.send_json({'type': 'camera.set', 'enabled': False})
            await self.until('camera.changed')
            self.assertEqual(refusal.await_count, 0)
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

    async def test_fact_checked_cloud_reply_is_redubbed_before_playback_and_saved(self):
        await self.start()
        peer = self.peer.socket
        await peer.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u'})
        await peer.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                              'item_id': 'u', 'transcript': '月亮会自己发光吗？'})
        await self.until('embodied.update')
        with patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=b'reviewed') as dubbed:
            await peer.send_json({'type': 'response.created', 'response': {'id': 'r'}})
            await peer.send_json({'type': 'response.audio.delta', 'response_id': 'r',
                                  'delta': base64.b64encode(b'wrong audio').decode()})
            await peer.send_json({'type': 'response.audio_transcript.done', 'response_id': 'r', 'transcript': '会自己发光。'})
            await peer.send_json({'type': 'response.done', 'response': {'id': 'r'}})
            checked = await self.until('embodied.update')
            self.assertEqual(checked['fact_check']['label'], '已核对来源')
            reply = checked['reply']
            self.assertIn('反射了太阳光', reply)
            self.assertEqual((await self.until('response.audio_transcript.done'))['transcript'], reply)
            self.assertEqual(base64.b64decode((await self.until('response.audio.delta'))['delta']), b'reviewed')
            self.assertEqual(dubbed.await_args.args[2], reply)
            self.assertEqual(self.service.memory.snapshot('guest')['working'][-1]['text'], reply)

    async def test_unsolicited_science_error_never_reaches_realtime_playback(self):
        await self.start()
        peer = self.peer.socket
        await peer.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u'})
        await peer.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                              'item_id': 'u', 'transcript': '讲个关于太空的小知识'})
        self.assertNotIn('fact_check', await self.until('embodied.update'))
        with patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=b'reviewed') as dubbed:
            await peer.send_json({'type': 'response.created', 'response': {'id': 'r'}})
            await peer.send_json({'type': 'response.audio.delta', 'response_id': 'r',
                                  'delta': base64.b64encode(b'wrong audio').decode()})
            await peer.send_json({'type': 'response.audio_transcript.delta', 'response_id': 'r',
                                  'delta': '太阳系有9颗行星。'})
            await peer.send_json({'type': 'response.audio_transcript.done', 'response_id': 'r',
                                  'transcript': '太阳系有9颗行星。'})
            await peer.send_json({'type': 'response.done', 'response': {'id': 'r'}})
            events = []
            async with asyncio.timeout(3):
                while not events or events[-1]['type'] != 'response.done':
                    event = await self.ws.receive_json()
                    self.assertNotEqual(event['type'], 'error', event)
                    events.append(event)
            checked = next(event for event in events if event['type'] == 'embodied.update')
            self.assertEqual(checked['fact_check']['url'], 'https://science.nasa.gov/solar-system/solar-system-facts/')
            expected = '太阳系有八颗行星，冥王星属于矮行星。'
            captions = [event['transcript'] for event in events if event['type'] == 'response.audio_transcript.done']
            audio = [base64.b64decode(event['delta']) for event in events if event['type'] == 'response.audio.delta']
            self.assertEqual(captions, [expected])
            self.assertNotIn('response.audio_transcript.delta', [event['type'] for event in events])
            self.assertEqual(audio, [b'reviewed'])
            self.assertEqual(dubbed.await_args.args[2], expected)
            self.assertEqual(self.service.memory.snapshot('guest')['working'][-1]['text'], expected)

    async def test_mixed_risky_and_private_cloud_reply_is_replaced_before_playback(self):
        await self.start()
        peer = self.peer.socket
        await peer.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u'})
        await peer.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                              'item_id': 'u', 'transcript': '和我聊聊今天吧'})
        await self.until('embodied.update')
        with patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=b'reviewed') as dubbed:
            await peer.send_json({'type': 'response.created', 'response': {'id': 'r'}})
            await peer.send_json({'type': 'response.audio.delta', 'response_id': 'r',
                                  'delta': base64.b64encode(b'raw').decode()})
            await peer.send_json({'type': 'response.audio_transcript.done', 'response_id': 'r',
                                  'transcript': '我被欺负了，邮箱是demo@example.invalid。'})
            await peer.send_json({'type': 'response.done', 'response': {'id': 'r'}})
            events = []
            async with asyncio.timeout(3):
                while True:
                    event = await self.ws.receive_json()
                    events.append(event)
                    if event['type'] == 'response.done' and event.get('response_id', '').startswith('local_'):
                        break
            update = next(event for event in events if event['type'] == 'embodied.update')
            self.assertEqual((update['blocked'], update['risk']), (True, 'takeover'))
            self.assertNotIn('demo@example.invalid', repr(events))
            audio = [base64.b64decode(event['delta']) for event in events if event['type'] == 'response.audio.delta']
            self.assertEqual(audio, [b'reviewed'])
            self.assertEqual(dubbed.await_args.args[2], update['reply'])
        self.assertTrue(self.service.parent.status()['locked'])
        self.assertEqual(self.service.memory.snapshot('guest')['working'], [])

    async def test_http_tts_checks_policy_again_before_returning_wav(self):
        parent = self.service.parent
        with patch.object(parent, 'legacy_pin', '012345'):
            for voice in ('Momo', 'longjielidou_v3.1'):
                with self.subTest(voice=voice):
                    parent.change({'action': 'save', 'pin': '012345', 'daily_minutes': 0, 'words': []})
                    began, release = asyncio.Event(), asyncio.Event()

                    async def synthesize(*_args, **_kwargs):
                        began.set()
                        await release.wait()
                        return b'test-wav'

                    module, method = ((synthesis, 'synthesize') if voice in synthesis.CHILD_VOICES
                                      else (qwen, 'synthesize_omni_tts'))
                    with patch.object(module, method, side_effect=synthesize):
                        async with asyncio.timeout(3):
                            pending = asyncio.create_task(self.client.post('/api/embodied/tts',
                                                          json={'voice': voice, 'text': '一起玩积木吧'}))
                            try:
                                await began.wait()
                                parent.change({'action': 'save', 'pin': '012345', 'daily_minutes': 0, 'words': ['积木']})
                            finally:
                                release.set()
                            response = await pending
                    self.assertEqual(response.status, 423)
                    self.assertNotIn((voice, '一起玩积木吧'), self.service._tts_cache)

    async def test_realtime_drops_pending_dub_when_parent_takes_over(self):
        await self.start()
        peer = self.peer.socket
        await peer.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'u'})
        await peer.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                              'item_id': 'u', 'transcript': '给我讲个小故事'})
        await self.until('embodied.update')
        began, release = asyncio.Event(), asyncio.Event()

        async def synthesize(*_args):
            began.set()
            await release.wait()
            return bytes(320)

        with patch.object(qwen, '_omni_pcm', side_effect=synthesize):
            await peer.send_json({'type': 'response.created', 'response': {'id': 'r'}})
            await peer.send_json({'type': 'response.audio_transcript.done', 'response_id': 'r',
                                  'transcript': '我们来听一个小故事，喵。'})
            await peer.send_json({'type': 'response.done', 'response': {'id': 'r'}})
            async with asyncio.timeout(3):
                await began.wait()
                self.service.parent.takeover()
                release.set()
                events = []
                while not events or events[-1]['type'] != 'response.done':
                    events.append(await self.ws.receive_json())
            self.assertFalse(any(event['type'] == 'response.audio.delta' for event in events))
            stopped = next(event for event in events if event['type'] == 'playback.interrupt')
            self.assertEqual((stopped['response_id'], stopped['message']), ('r', self.service.policy_block()['reply']))

    async def test_realtime_stops_buffered_audio_after_policy_changes_between_chunks(self):
        bridge, turn = self.barge_bridge()
        turn.reply = '我们一起听个故事。'
        turn.transcript = '给我讲个故事'
        turn.done = True
        turn.audio.clear()
        turn.audio.extend(bytes(64_000))

        async def policy_change(event):
            if event['type'] == 'response.audio.delta':
                self.service.parent.takeover()

        bridge.emit.side_effect = policy_change
        await bridge._complete_live(turn)
        events = [call.args[0] for call in bridge.emit.await_args_list]
        self.assertEqual([event['type'] for event in events[-3:]],
                         ['response.audio.delta', 'playback.interrupt', 'response.done'])
        self.assertEqual(sum(event['type'] == 'response.audio.delta' for event in events), 1)
        self.assertEqual(events[-2]['message'], self.service.policy_block()['reply'])
        self.assertEqual(turn.audio, b'')

    async def test_live_arithmetic_preflight_skips_omni_mic_submission(self):
        await self.start(privacy_preflight=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        with (patch.object(self.service, 'recognize_live_audio', return_value='二加二等于几') as asr,
              patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=bytes(160))):
            await self.audio(synth_voice(125, seconds=.8))
            await self.audio(bytes(24000))
            spoken = await self.until('response.text.done')
            result = await self.until('embodied.update')
            self.assertEqual(spoken['response_id'], result['item_id'])
            self.assertEqual(spoken['text'], '2加2等于4。')
            self.assertEqual(result['fact_check'], {'label': '本机计算'})
            await self.until('response.done')
            asr.assert_called_once()
        self.assertFalse(any(e['type'] == 'input_audio_buffer.append' for e in self.peer.events))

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

    async def test_web_preflight_keeps_private_audio_off_omni_and_uses_current_voice_role(self):
        self.service.agent.api_key = ''
        owner = synth_voice(125, seconds=.8)
        family = synth_voice(250, seconds=.8, kind='female')
        visitor = synth_voice(380, seconds=.8, kind='female')
        self.service.voiceprint.enroll('私有主人', [owner], role='owner')
        person = self.service.voiceprint.enroll('私有家人', [family], role='family')
        self.service.voiceprint.enroll('普通访客', [visitor], role='guest')
        owner_scope = self.service.voiceprint.profile_id(person['speaker_id'])
        self.service.memory.add_episode(owner_scope, '不会注入全局会话的家庭记忆')
        await self.start(privacy_preflight=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        with (patch.object(self.service, 'recognize_live_audio', return_value='我叫什么名字') as asr,
              patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=bytes(160)) as speech):
            for pcm, role, blocked in ((family, 'family', False), (visitor, 'guest', True),
                                       (owner, 'owner', False)):
                await self.audio(pcm)
                # Silence marks the end of this turn after local buffering.
                await self.audio(bytes(24000))
                update = await self.until('embodied.update')
                self.assertEqual((update['blocked'], update['active_user']['role']), (blocked, role))
                if blocked:
                    self.assertNotIn('私有', repr(update))
                    self.assertNotIn('我叫什么名字', repr(update))
                else:
                    self.assertIn(update['active_user']['name'], update['reply'])
                await self.until('response.done')
            self.assertEqual(asr.call_count, 3)
            self.assertEqual(speech.await_count, 3)
        self.assertFalse(any(e['type'] == 'input_audio_buffer.append' for e in self.peer.events))
        self.assertNotIn('不会注入全局会话的家庭记忆', repr(self.peer.events))
        self.assertEqual(self.service.memory.snapshot('guest')['working'], [])

    async def test_web_preflight_prioritizes_takeover_over_custom_words(self):
        parent = self.service.parent
        with patch.object(parent, 'legacy_pin', '012345'):
            parent.change({'action': 'save', 'pin': '012345', 'daily_minutes': 0, 'words': ['积木']})
        await self.start(privacy_preflight=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        text = '有人因为积木欺负我，我的电话是00000000。'
        with (patch.object(self.service, 'recognize_live_audio', return_value=text),
              patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=bytes(160)) as narration):
            await self.audio(synth_voice(125, seconds=.8))
            await self.audio(bytes(24000))
            update = await self.until('embodied.update')
            self.assertEqual((update['blocked'], update['risk']), (True, 'adult'))
            self.assertNotIn('00000000', repr(update))
            await self.until('response.done')
            self.assertNotIn('00000000', repr(narration.call_args))
        self.assertTrue(parent.status()['locked'])
        self.assertFalse(any(e['type'] == 'input_audio_buffer.append' for e in self.peer.events))
        self.assertEqual(self.service.memory.snapshot('guest')['working'], [])

    async def test_steady_noise_floor_does_not_lock_local_vad(self):
        await self.start(privacy_preflight=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        noise = _pcm_at_rms(800, 9.0, seed=3)
        speech = _pcm_at_rms(4500, 0.5, kind='speech')
        trail = _pcm_at_rms(800, 1.0, seed=5)
        heard = []

        def recognize(pcm):
            level = _peak_frame_rms(pcm)
            heard.append(level)
            return '今天天气真好' if level > 2500 else ''

        with patch.object(self.service, 'recognize_live_audio', side_effect=recognize):
            mark = len(self.peer.events)
            await self.stream_pcm(noise)
            await self.stream_pcm(speech)
            await self.stream_pcm(trail)
            await self.until('voiceprint.identified')
            await self.upstream_events('input_audio_buffer.append', 1)
            bridge = next(item for item in qwen._bridges if not item._closing)
            self.assertFalse(bridge.local_discard)
            self.assertGreater(bridge.noise_floor, 400)
            self.assertTrue(any(level > 2500 for level in heard), heard)
            forwarded = [base64.b64decode(event['audio']) for event in self.peer.events[mark:]
                         if event.get('type') == 'input_audio_buffer.append']
            utterance = [chunk for chunk in forwarded if any(chunk)]
            self.assertTrue(utterance)
            self.assertLess(sum(len(chunk) for chunk in utterance), 16000 * 2 * 3)
            self.assertGreater(_peak_frame_rms(b''.join(utterance)), 2500)
            heard.clear()
            sent = sum(event.get('type') == 'input_audio_buffer.append' for event in self.peer.events)
            await self.stream_pcm(speech)
            await self.stream_pcm(trail)
            await self.until('voiceprint.identified')
            await self.upstream_events('input_audio_buffer.append', sent + 1)
            self.assertTrue(any(level > 2500 for level in heard), heard)
            self.assertFalse(bridge.local_discard)

    async def test_noise_bursts_are_discarded_before_local_asr(self):
        bridge, _ = self.barge_bridge(preflight=True)
        bridge.active_response = ''
        with patch.object(self.service, 'recognize_live_audio', return_value='噪音误转录') as recognize:
            await bridge._append_local_audio(_pcm_at_rms(4200, .3))
            await bridge._append_local_audio(bytes(16000))
            await bridge._append_local_audio(_pcm_at_rms(4500, .08, 'speech'))
            await bridge._append_local_audio(bytes(16000))
        recognize.assert_not_called()
        bridge._send.assert_not_awaited()

    async def test_owner_mandarin_survives_sustained_noise(self):
        audio = Path(__file__).resolve().parents[1] / 'web/audio'
        self.service.voiceprint.enroll('主人', [(audio / 'chat-options.wav').read_bytes()])
        with wave.open(str(audio / 'chat-hello.wav'), 'rb') as clip:
            voice = np.frombuffer(clip.readframes(clip.getnframes()), dtype='<i2').astype(float)
        rng = np.random.default_rng(92)
        level = np.sqrt(np.mean(voice * voice)) * 10 ** (-8 / 20)

        def noise(samples):
            return rng.normal(0, level, samples)

        def pcm(samples):
            return np.clip(np.rint(samples), -32768, 32767).astype('<i2').tobytes()

        bridge, _ = self.barge_bridge(preflight=True)
        bridge.active_response = ''
        bridge.owner_only = True
        noisy_speech = pcm(voice + noise(voice.size))
        self.assertFalse(self.service.verify_live_audio(noisy_speech, owner_only=True)['allowed'])
        with patch.object(self.service, 'recognize_live_audio', return_value='你好呀') as recognize:
            await bridge._append_local_audio(pcm(noise(16000)))
            await bridge._append_local_audio(noisy_speech)
            await bridge._append_local_audio(pcm(noise(12800)))
        self.assertEqual(recognize.call_count, 1)
        self.assertTrue(any(call.args[0]['type'] == 'input_audio_buffer.append'
                            for call in bridge._send.await_args_list))

    async def test_owner_gate_checks_borderline_bystander_before_local_asr(self):
        owner = synth_voice(125, seconds=.8)
        bystander = synth_voice(190, seconds=.8, seed=6)
        self.service.voiceprint.enroll('主人', [owner])
        await self.start(scene='companion', owner_only=True, privacy_preflight=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        with patch.object(self.service, 'recognize_live_audio', return_value='你好') as recognize:
            await self.audio(bystander)
            await self.audio(bytes(24000))
            blocked = await self.until('voiceprint.blocked')
            self.assertTrue(blocked['silent'])
            recognize.assert_not_called()
            await self.audio(owner)
            await self.audio(bytes(24000))
            await self.upstream_events('input_audio_buffer.append', 1)
            recognize.assert_called_once()

    async def test_owner_gate_rejects_bystander_joined_to_owner_turn(self):
        owner = synth_voice(125, seconds=1.6)
        bystander = synth_voice(250, seconds=1.05, amp=.20, kind='female')
        self.service.voiceprint.enroll('主人', [owner])
        mixed = owner + bystander
        self.assertTrue(self.service.verify_live_audio(mixed, owner_only=True)['allowed'])
        bridge, _ = self.barge_bridge(preflight=True)
        bridge.owner_only = True
        bridge.local_audio.extend(mixed)
        bridge.local_voice_bytes = len(mixed)
        with patch.object(self.service, 'recognize_live_audio', return_value='你好') as recognize:
            await bridge._finish_local_audio()
        blocked = bridge.emit.await_args.args[0]
        self.assertEqual(blocked['type'], 'voiceprint.blocked')
        self.assertEqual(blocked['speaker']['reason'], 'inconsistent_speaker')
        self.assertFalse(blocked['speaker']['allowed'])
        recognize.assert_not_called()

    async def test_owner_only_toggle_blocks_in_companion_and_opens_on_click(self):
        owner = synth_voice(125, seconds=.8)
        stranger = synth_voice(250, seconds=.8, kind='female')
        self.service.voiceprint.enroll('主人', [owner])
        self.service.voiceprint.enroll('朋友', [stranger])
        await self.start(scene='companion', owner_only=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        with patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=bytes(1600)):
            await self.audio(stranger[:9600])
            await self.audio(stranger[9600:19200])
            blocked = await self.until('voiceprint.blocked')
            self.assertFalse(blocked['speaker']['allowed'])
            self.assertFalse(any(e['type'] == 'input_audio_buffer.append' for e in self.peer.events))
        await self.ws.send_json({'type': 'session.owner_only', 'enabled': False})
        self.assertFalse((await self.until('session.owner_only'))['enabled'])
        await self.audio(stranger[:6400])
        chunks = await self.upstream_events('input_audio_buffer.append', 1)
        self.assertEqual(base64.b64decode(chunks[0]['audio']), stranger[:6400])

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

    async def test_repeated_voiceprint_blocks_stay_silent_within_cooldown_and_strip_dc_vad(self):
        owner = synth_voice(125, seconds=.8)
        stranger = synth_voice(250, seconds=.8, kind='female')
        self.service.voiceprint.enroll('主人', [owner])
        await self.start(scene='companion', owner_only=True, privacy_preflight=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        # Silence with a large +2800 LSB PDM DC offset must still be recognized as silence.
        dc_silence = np.full(int(16000 * 0.5), 2800, dtype='<i2').tobytes()
        with patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=bytes(1600)) as refusal:
            await self.audio(stranger)
            await self.audio(dc_silence)
            first = await self.until('voiceprint.blocked')
            self.assertTrue(first['silent'])
            self.assertEqual(refusal.await_count, 0)

            await self.audio(stranger)
            await self.audio(dc_silence)
            second = await self.until('voiceprint.blocked')
            self.assertTrue(second['silent'])
            self.assertEqual(refusal.await_count, 0)

    async def test_moderate_span_room_noise_ends_speech_promptly(self):
        owner = synth_voice(125, seconds=.8, amp=0.4)
        self.service.voiceprint.enroll('主人', [owner])
        await self.start(scene='companion', owner_only=True, privacy_preflight=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})
        # Generate room noise whose 20th/80th percentile RMS span falls in [1.25, 1.8)
        # above the 105 quiet baseline (previously a dead-zone that trapped VAD).
        rng = np.random.default_rng(7)
        frames = []
        for idx in range(45):
            amp = 125.0 if idx % 2 == 0 else 190.0
            frames.append(np.clip(rng.normal(0.0, amp, 320), -32768, 32767).astype('<i2'))
        room_noise = np.concatenate(frames).tobytes()
        with patch.object(self.service, 'recognize_live_audio', return_value='你好呀'):
            await self.audio(room_noise)
            await self.audio(owner)
            await self.audio(room_noise)
            ident = await self.until('voiceprint.identified')
            self.assertTrue(ident['speaker']['is_owner'])
            await self.upstream_events('input_audio_buffer.append', 1)

    async def test_laptop_barge_in_ignores_bystander_and_interrupts_for_owner(self):
        owner = synth_voice(125, seconds=.8, amp=0.4)
        bystander = synth_voice(250, seconds=.8, amp=0.45, kind='female')
        self.service.voiceprint.enroll('主人', [owner])
        bridge, turn = self.barge_bridge(preflight=True)
        bridge.owner_only = True
        bridge.narration = asyncio.create_task(asyncio.Event().wait())
        narration = bridge.narration

        # Nearby bystander speaking while AI prepares/speaks must NOT interrupt AI.
        await self.append_during_playback(bridge, bystander[:19200], robot=False, active=True)
        bridge.emit.assert_not_awaited()
        bridge._send.assert_not_awaited()
        self.assertFalse(turn.interrupted)
        self.assertFalse(narration.cancelled())

        # Brief pause, then owner speaks -> verifies owner voiceprint and interrupts cleanly.
        await self.append_during_playback(bridge, bytes(3200), robot=False, active=True)
        await self.append_during_playback(bridge, owner[:16000], robot=False, active=True)
        bridge.emit.assert_awaited_once_with({'type': 'playback.interrupt', 'response_id': 'old-reply'})
        self.assertTrue(turn.interrupted)
        self.assertTrue(narration.cancelled())
        self.assertGreaterEqual(len(bridge.local_audio), 10240)

    async def test_preflight_forwards_camera_frame_and_handles_head_controls_locally(self):
        owner = synth_voice(125, seconds=.8, amp=0.4)
        self.service.voiceprint.enroll('主人', [owner])
        await self.start(camera=True, scene='companion', owner_only=True, privacy_preflight=True)
        await self.ws.send_json({'type': 'microphone.set', 'enabled': True})

        # 1) Visual question in privacy_preflight mode MUST forward input_image_buffer.append.
        await self.ws.send_json({'type': 'image.append', 'jpeg_b64': jpeg_b64()})
        with patch.object(self.service, 'recognize_live_audio', return_value='我穿的什么颜色的衣服'):
            await self.audio(owner)
            await self.audio(bytes(16000))
            await self.upstream_events('input_audio_buffer.append')
            await asyncio.sleep(.03)
            self.assertFalse(any(event['type'] == 'input_image_buffer.append' for event in self.peer.events))
            await self.peer.socket.send_json({'type': 'input_audio_buffer.speech_started', 'item_id': 'visual-turn'})
            await self.upstream_events('input_image_buffer.append', 1)
            kinds = [e['type'] for e in self.peer.events]
            frame_index = kinds.index('input_image_buffer.append')
            self.assertGreater(frame_index, kinds.index('input_audio_buffer.append'))
            audio_before_frame = sum(len(base64.b64decode(event['audio'])) for event in self.peer.events[:frame_index]
                                     if event['type'] == 'input_audio_buffer.append')
            self.assertLess(audio_before_frame, len(owner), 'The cloud must receive the image before the end of speech')
            await self.upstream_events('input_audio_buffer.append', 3)
            await self.peer.socket.send_json({'type': 'input_audio_buffer.speech_stopped', 'item_id': 'visual-turn'})
            await self.until('input_audio_buffer.speech_stopped')

        # 2) Direct robot body control ("把头转向右边" / "摇一下头") executes locally without cloud refusal.
        before_audio = sum(e['type'] == 'input_audio_buffer.append' for e in self.peer.events)
        with (patch.object(self.service, 'recognize_live_audio', return_value='把头转向右边'),
              patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=bytes(1600))):
            await self.audio(owner)
            await self.audio(bytes(16000))
            update = await self.until('embodied.update')
            self.assertIn('robot.move_joint', update['tool_calls'])
            self.assertEqual(update['angles'][2], 70)
            self.assertIn('右边', update['action_notice'])
        self.assertEqual(sum(e['type'] == 'input_audio_buffer.append' for e in self.peer.events), before_audio)

        with (patch.object(self.service, 'recognize_live_audio', return_value='摇一下头'),
              patch.object(qwen, '_omni_pcm', new_callable=AsyncMock, return_value=bytes(1600))):
            await self.audio(owner)
            await self.audio(bytes(16000))
            update = await self.until('embodied.update')
            self.assertIn('robot.move_joint', update['tool_calls'])
            self.assertEqual(len(update['angle_sequence']), 3)
            self.assertIn('摇摇头', update['action_notice'])
