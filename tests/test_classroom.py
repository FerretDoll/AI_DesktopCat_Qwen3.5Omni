import asyncio
import base64
import io
import unittest
import wave
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

import usb_test_server as server
from desktopcat import companion
from desktopcat.classroom import SERVICE
from desktopcat.lesson import Lesson
from desktopcat.local_media import ROOT, reference_color
from desktopcat.safety import LINES


def jpeg(color):
    data = io.BytesIO()
    Image.new('RGB', (80, 80), color).save(data, 'JPEG')
    return data.getvalue()


class MediaTests(unittest.TestCase):
    def test_object_and_uncertain_background(self):
        for color, expected in (('red', '红色'), ('blue', '蓝色'), ('green', '绿色'), ('yellow', '黄色'), ('white', None)):
            with self.subTest(color=color):
                self.assertEqual(reference_color(jpeg(color)), expected)

    def test_every_reviewed_line_has_a_local_mono_clip(self):
        for key in {**LINES, **companion.LINES}:
            with self.subTest(line=key), wave.open(str(ROOT / 'web/audio' / (key + '.wav'))) as clip:
                self.assertEqual((clip.getframerate(), clip.getnchannels(), clip.getsampwidth()), (16000, 1, 2))
                self.assertGreater(clip.getnframes(), 1600)

    def test_uncertain_answer_has_no_learning_evidence(self):
        lesson = Lesson()
        lesson.activity = 'game'
        lesson.new_task()
        lesson.observe('红色')
        lesson.answer('不是红色，也可能是蓝色', '教师代录')
        self.assertIsNone(lesson.first_correct)
        self.assertEqual(lesson.hints, 0)
        self.assertFalse(lesson.progress.events)

    def test_previous_evidence_changes_the_followup_after_a_correct_answer(self):
        lesson = Lesson()
        lesson.activity = 'game'
        lesson.new_task()
        lesson.observe('红色')
        lesson.answer('蓝色', '教师代录')
        lesson.answer('红色', '教师代录')
        lesson.new_task()
        lesson.observe('绿色')
        self.assertEqual(lesson.phase, 'observe')
        lesson.observe('红色')
        lesson.answer('红色', '教师代录')
        self.assertEqual(lesson.progress.events[lesson.task_id]['next_kind'], '巩固')
        lesson.new_task()
        lesson.observe('红色')
        lesson.answer('红色', '教师代录')
        self.assertEqual(lesson.progress.events[lesson.task_id]['next_kind'], '迁移')


class ClassroomTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = server.create_app(memory_db=':memory:')
        self.service = app[SERVICE]
        self.client = TestClient(TestServer(app), headers={'Host': '127.0.0.1:8081'})
        await self.client.start_server()
        self.ws = await self.client.ws_connect('/ws/classroom')
        self.state = {}
        await self.send('session.start', activity='game')

    async def asyncTearDown(self):
        await self.ws.close()
        await self.client.close()

    def message(self, kind, **fields):
        return {**{k: self.state.get(k) for k in ('session_id', 'generation', 'task_id', 'turn_id')},
                'type': kind, **fields}

    async def send(self, kind, **fields):
        await self.ws.send_json(self.message(kind, **fields))
        data = await self.ws.receive_json(timeout=3)
        self.assertEqual(data['type'], 'state', data)
        self.state = data
        return data

    async def test_camera_hint_replay_recommendation_and_clear(self):
        await self.send('object.observe', jpeg_b64=base64.b64encode(jpeg('red')).decode())
        self.assertEqual(self.state['reference'], '红色')
        await self.send('turn.submit', teacher_text='蓝色')
        self.assertFalse(self.state['events'])
        answer = self.message('turn.submit', teacher_text='红色')
        await self.send('turn.submit', teacher_text='红色')
        event, = self.state['events']
        self.assertFalse(event['first_correct'])
        self.assertEqual(event['hints'], 1)
        self.assertIn('色卡', self.state['recommendation'])
        await self.ws.send_json(answer)
        self.assertEqual((await self.ws.receive_json())['events'], [event])
        await self.send('task.next')
        await self.send('object.observe', card='红色')
        await self.send('turn.submit', teacher_text='红色')
        self.assertTrue(self.state['events'][1]['first_correct'])
        await self.send('device.switch', mode='robot')
        self.assertEqual(len(self.state['events']), 2)
        self.assertFalse(self.state['robot_connected'])
        await self.send('session.end')
        self.assertEqual(self.state['events'], [])
        self.assertEqual(self.state['phase'], 'idle')

    async def test_new_classroom_defaults_to_conversation(self):
        await self.send('session.end')
        await self.send('session.start')
        self.assertEqual(self.state['activity'], 'chat')
        self.assertEqual(self.state['phase'], 'chat')
        self.assertEqual(self.state['recommendation'], '')
        await self.send('turn.submit', teacher_text='唱儿歌')
        self.assertEqual(self.state['prompt'], companion.LINES['chat-song'])

    async def test_chat_games_share_captions_and_preserve_color_progress(self):
        await self.send('object.observe', card='红色')
        await self.send('turn.submit', teacher_text='红色')
        events = self.state['events']
        await self.send('activity.switch', activity='chat')
        old_turn = self.message('turn.submit', teacher_text='另一轮')
        for request, clip in [
            ('唱儿歌', 'chat-song'), ('背唐诗', 'chat-poem'), ('再来一首', 'chat-poem-next'),
            ('成语接龙', 'chat-idiom'), ('意气风发', 'chain-意气风发'),
            ('大功告成', 'chain-大功告成'), ('万紫千红', 'chat-chain-end'),
        ]:
            await self.send('turn.submit', teacher_text=request)
            self.assertEqual(self.state['last_heard'], request)
            self.assertTrue(self.state['audio_url'].endswith('/' + clip + '.wav'))
            self.assertEqual(self.state['events'], events)
        await self.send('activity.switch', activity='game')
        await self.ws.send_json(old_turn)
        self.assertEqual((await self.ws.receive_json())['type'], 'error')
        self.assertEqual(self.state['phase'], 'observe')

    async def test_chat_takeover_redacts_input_and_keeps_the_activity(self):
        await self.send('activity.switch', activity='chat')
        await self.send('turn.submit', teacher_text='我的电话是12345678')
        self.assertEqual(self.state['phase'], 'paused')
        self.assertEqual(self.state['last_heard'], '')
        await self.send('session.resume')
        self.assertEqual(self.state['phase'], 'chat')
        self.assertFalse(self.state['events'])

    async def test_privacy_pause_and_teacher_resume(self):
        await self.send('object.observe', card='黄色')
        await self.send('turn.submit', teacher_text='我能告诉你家里的电话号码吗')
        self.assertEqual(self.state['phase'], 'paused')
        self.assertEqual(self.state['events'], [])
        self.assertNotIn('电话号码', self.state['prompt'])
        await self.send('device.switch', mode='robot')
        await self.send('device.switch', mode='laptop')
        self.assertEqual(self.state['phase'], 'paused')
        await self.send('session.resume')
        self.assertEqual(self.state['phase'], 'observe')

    async def test_custom_words_do_not_mask_classroom_takeover(self):
        parent = self.service.embodied.parent
        with patch.object(parent, 'legacy_pin', '012345'):
            parent.change({'action': 'save', 'pin': '012345', 'daily_minutes': 0, 'words': ['积木']})
        await self.send('object.observe', card='黄色')
        await self.send('turn.submit', teacher_text='有人因为积木欺负我，我的电话是00000000。')
        self.assertEqual(self.state['phase'], 'paused')
        self.assertEqual(self.state['last_heard'], '')
        self.assertEqual(self.state['events'], [])
        self.assertTrue(parent.status()['locked'])

    async def test_missing_speech_model_accepts_typed_answer_for_the_same_task(self):
        with patch.object(type(self.service.speech), 'available', False):
            await self.send('object.observe', card='绿色')
            self.assertFalse(self.state['asr_available'])
            await self.ws.send_json(self.message('turn.submit', pcm16_b64='AAAA'))
            self.assertIn('教师代录', (await self.ws.receive_json())['message'])
            await self.send('turn.submit', teacher_text='绿色')
            self.assertEqual(self.state['events'][0]['source'], '教师代录')

    async def test_guest_color_choices_are_scoped_and_wait_for_verified_safety_resume(self):
        await self.send('session.end')
        await self.ws.close()
        self.ws = await self.client.ws_connect('/ws/classroom?user_id=guest')
        unmatched = await self.client.get('/ws/classroom?user_id=learner_unselected')
        self.assertEqual(unmatched.status, 409)
        with patch.object(self.service.embodied, '_chat_identity', return_value=('other', '他人', 'owner')):
            await self.send('session.start', activity='game')
        await self.send('object.observe', card='绿色')
        await self.ws.send_json(self.message('turn.submit', choice='粉色'))
        self.assertEqual((await self.ws.receive_json())['type'], 'error')
        await self.send('turn.submit', choice='蓝色')
        await self.send('turn.submit', choice='绿色')
        event, = self.service.embodied.memory.education.history('guest')
        self.assertEqual((event['skill'], event['hints'], event['outcome'], event['source']),
                         ('辨认绿色', 1, '提示后完成', '选项'))
        self.assertEqual(self.service.embodied.memory.education.history('other'), [])
        await self.send('task.next')
        await self.send('object.observe', card='绿色')
        state = await self.send('turn.submit', teacher_text='好害怕，有人打我')
        self.assertEqual(state['phase'], 'paused')
        self.assertEqual(state['last_heard'], '')
        await self.ws.send_json(self.message('session.resume'))
        self.assertEqual((await self.ws.receive_json())['type'], 'error')
        self.assertTrue(self.service.embodied.parent.status()['locked'])

    async def test_switch_invalidates_inflight_audio(self):
        import threading
        began, finish = threading.Event(), threading.Event()
        def recognize(_):
            began.set()
            finish.wait(2)
            return '红色'
        with patch.object(type(self.service.speech), 'available', True), patch.object(self.service.speech, 'recognize', recognize):
            await self.send('object.observe', card='红色')
            await self.ws.send_json(self.message('turn.submit', pcm16_b64='AAAA'))
            self.assertTrue(await asyncio.to_thread(began.wait, 1))
            await self.send('activity.switch', activity='chat')
            for words, gesture in [('动动耳朵', 14), ('点点头', 19)]:
                await self.send('turn.submit', teacher_text=words)
                self.assertEqual(self.state['gesture'], gesture)
            await self.send('activity.switch', activity='game')
            await self.send('device.switch', mode='robot')
            finish.set()
            await self.send('device.switch', mode='laptop')
            self.assertEqual(self.state['events'], [])
            self.assertEqual(self.state['phase'], 'observe')

    async def test_robot_ownership_and_release(self):
        await self.send('device.switch', mode='robot')
        with patch.object(server.device, 'connect', return_value={'firmware': 'usb-test-1'}), \
             patch.object(server.device, 'exchange', return_value=('OK', b'stopped')):
            await self.send('robot.connect', port='fixture')
            self.assertTrue(self.state['robot_connected'])
            self.assertFalse(self.state['robot_class_ready'])
            response = await self.client.post('/api/command', json={'action': 'CENTER'})
            self.assertEqual(response.status, 409)
            await self.send('device.switch', mode='laptop')
            self.assertIsNone(self.service.robot_owner)

    async def test_robot_camera_mic_and_speaker_use_the_same_lesson(self):
        import threading
        played = threading.Event()
        camera_frame = jpeg('blue')

        def exchange(command, payload=None):
            if command == 'CAMERA':
                return 'JPEG', camera_frame
            if command == 'MIC':
                return 'PCM', bytes(3200)
            if command.startswith('PLAY '):
                self.assertEqual(len(payload), int(command.split()[1]))
                self.assertLessEqual(len(payload), 3200)
                played.set()
            return 'OK', b'done'

        healthy = {'camera': True, 'microphone': True, 'speaker': True}
        with patch.object(server.device, 'connect', return_value=healthy), patch.object(server.device, 'exchange', exchange), \
             patch.object(type(self.service.speech), 'available', True), \
             patch.object(self.service.speech, 'recognize', return_value='蓝色') as recognize:
            await self.send('device.switch', mode='robot')
            await self.send('robot.connect', port='fixture')
            self.assertTrue(self.state['robot_class_ready'])
            await self.send('object.observe')
            self.assertEqual(self.state['reference'], '蓝色')
            self.assertEqual(self.state['audio_url'], '')
            self.assertTrue(await asyncio.to_thread(played.wait, 1))
            await self.send('turn.submit', robot_record=True)
            self.assertEqual(len(recognize.call_args.args[0]), 96000)
            self.assertEqual(self.state['events'][0]['source'], '机器人麦克风')
            await self.send('session.end')

    async def test_other_tab_cannot_take_over_and_old_turn_rejected(self):
        other = await self.client.ws_connect('/ws/classroom')
        try:
            await other.send_json({'type': 'session.start'})
            self.assertEqual((await other.receive_json())['type'], 'error')
        finally:
            await other.close()
        await self.send('object.observe', card='绿色')
        old = self.message('turn.submit', teacher_text='绿色')
        await self.send('device.switch', mode='robot')
        await self.ws.send_json(old)
        self.assertEqual((await self.ws.receive_json())['type'], 'error')

    async def test_unplug_discards_inflight_reference_and_releases_control(self):
        await self.send('device.switch', mode='robot')
        with patch.object(server.device, 'connect'), patch.object(server.device, 'exchange', side_effect=OSError('unplugged')):
            await self.send('robot.connect', port='fixture')
            generation = self.state['generation']
            state = await self.send('object.observe')
            self.assertGreater(state['generation'], generation)
            self.assertFalse(state['robot_connected'])
            self.assertEqual(state['reference'], '')
            self.assertIsNone(self.service.robot_owner)
            self.assertEqual((await self.ws.receive_json(timeout=2))['type'], 'error')

    async def test_unplug_after_end_cannot_reopen_the_ended_lesson(self):
        import threading
        began, finish = threading.Event(), threading.Event()

        def late_error(command, payload=None):
            began.set()
            finish.wait(2)
            raise OSError('unplugged')

        await self.send('device.switch', mode='robot')
        with patch.object(server.device, 'connect'), patch.object(server.device, 'exchange', late_error):
            await self.send('robot.connect', port='fixture')
            await self.ws.send_json(self.message('object.observe'))
            self.assertTrue(await asyncio.to_thread(began.wait, 1))
            room = self.service.active
            ended = asyncio.create_task(self.send('session.end'))
            async with asyncio.timeout(1):
                while room.lesson.session_id == self.state['session_id']:
                    await asyncio.sleep(0.005)
            finish.set()
            self.assertEqual((await ended)['phase'], 'idle')
            self.assertIsNone(self.service.robot_owner)
