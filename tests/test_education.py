import base64
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

import usb_test_server
from desktopcat import learning_materials, qwen
from desktopcat.education import make_card
from desktopcat.embodied import EMBODIED
from desktopcat.memory_store import LocalMemoryStore
from desktopcat.parent_controls import ParentControls
from desktopcat.progress import update_mastery


class EducationTests(unittest.TestCase):
    def test_difficulty_uses_two_recent_first_tries_for_manual_and_recommended_paths(self):
        store = LocalMemoryStore()
        self.addCleanup(store.close)
        education = store.education
        for use_recommendation in (False, True):
            uid = f'learner-{use_recommendation}'
            previous = None
            for attempt in range(10):
                card = education.start(uid, 'color', previous, age_group='6-8',
                                       recommended=use_recommendation and attempt >= 7)
                if attempt in (7, 8):
                    self.assertEqual(card['difficulty'], '基础')
                if attempt == 9:
                    self.assertEqual(card['difficulty'], '迁移')
                answer = dict(zip(('🟥', '🟦', '🟨', '🟩'), ('红色', '蓝色', '黄色', '绿色')))[card['visual']]
                if attempt == 6:
                    wrong = next(choice for choice in card['choices'] if choice != answer)
                    card = education.answer(uid, card['id'], card['revision'], wrong)
                if attempt == 7:
                    card = education.answer(uid, card['id'], card['revision'], '没有听清', speech=True)
                complete = education.answer(uid, card['id'], card['revision'], answer)
                plan = education.session(uid, '6-8')['recommendation']
                if attempt in (6, 7):
                    self.assertEqual(plan['difficulty'], '基础')
                    self.assertTrue(complete['reason'].startswith('基础巩固'))
                if attempt == 8:
                    self.assertEqual(plan['difficulty'], '迁移')
                previous = complete['id']

    def test_number_transfer_has_a_real_step_up_and_respects_age_limits(self):
        addition_totals = set()
        for index in range(40):
            for skill, symbols in [('十以内数数', ('🍓',)), ('数量比较', ('🍓', '🫐')), ('十以内加法', ('🍓',))]:
                for transfer in (False, True):
                    card = make_card('number', index, transfer, practice=skill)
                    counts = [card['visual'].count(symbol) for symbol in symbols]
                    with self.subTest(index=index, skill=skill, transfer=transfer):
                        self.assertTrue(all(6 <= n <= 10 if transfer else 1 <= n <= 5 for n in counts), counts)
                    if transfer and skill == '十以内加法':
                        addition_totals.add(counts[0])
                    young = make_card('number', index, transfer, practice=skill, young=True)
                    self.assertNotEqual(young['skill'], '十以内加法')
                    self.assertLessEqual(max(young['visual'].count('🍓'), young['visual'].count('🫐')), 5)
                    if transfer and young['skill'] == '数量比较':
                        self.assertLessEqual(abs(young['visual'].count('🍓') - young['visual'].count('🫐')), 1)
        self.assertEqual(addition_totals, {6, 7, 8, 9, 10})

    def test_recommendations_cover_age_appropriate_skills_and_recover_from_misses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'recommendation.db'
            first, second = LocalMemoryStore(path), LocalMemoryStore(path)
            self.addCleanup(first.close)
            self.addCleanup(second.close)
            education = first.education

            def complete(uid, card, wrong=False):
                raw = first._db.execute('SELECT card FROM education_tasks WHERE id=?', (card['id'],)).fetchone()
                answer = json.loads(raw[0])['answer']
                if wrong:
                    opposite = next(choice for choice in card['choices'] if choice != answer)
                    card = education.answer(uid, card['id'], card['revision'], opposite)
                    self.assertIsNone(education.session(uid)['recommendation'])
                return education.answer(uid, card['id'], card['revision'], answer)

            for uid, age, length in [('young', '3-5', 21), ('older', '6-8', 24)]:
                seen = set()
                previous = None
                for _ in range(length):
                    earlier = education.session(uid, age)['recommendation']
                    card = education.start(uid, None, previous, age_group=age, recommended=True)
                    self.assertEqual((card['skill'], card['difficulty']), (earlier['skill'], earlier['difficulty']))
                    seen.add(card['skill'])
                    previous = complete(uid, card)['id']
                self.assertEqual(len(seen), length // 3)
                self.assertEqual('十以内加法' in seen, age == '6-8')

            uid = 'practice'
            first_card = education.start(uid, None, None, recommended=True)
            first_try = complete(uid, first_card, wrong=True)
            self.assertEqual(education.session(uid)['recommendation']['kind'], '基础巩固')
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda store: store.education.start(
                    uid, None, first_try['id'], recommended=True), (first, second)))
            self.assertEqual(results[0], results[1])
            self.assertNotEqual(first_card['visual'], results[0]['visual'])
            complete(uid, results[0], wrong=True)
            plan = education.session(uid)
            self.assertEqual(plan, second.education.session(uid))
            self.assertEqual(plan['recommendation']['skill'], '十以内数数')
            self.assertIn('先换个知识点', plan['recommendation']['reason'])
            self.assertEqual(len(education.history(uid)), 2)

    def test_concurrent_retries_restart_and_delete_one_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'memory.db'
            first, second = LocalMemoryStore(db), LocalMemoryStore(db)
            self.addCleanup(first.close)
            self.addCleanup(second.close)
            card = first.education.start('a', 'color', None)
            self.assertEqual(second.education.current('a'), card)
            second.education.answer('a', card['id'], 0, '不是红色', speech=True)
            first.education.answer('a', card['id'], 1, '蓝色')
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda store: store.education.answer('a', card['id'], 2, '红色'),
                                        (first, second)))
            self.assertEqual(results[0], results[1])
            event, = first.education.history('a')
            self.assertEqual((event['first_correct'], event['unclear'], event['hints']), (False, 1, 1))
            self.assertAlmostEqual(event['probability'], update_mastery(.4, False))
            evidence, recaps = second.education.review('a')
            self.assertEqual(evidence, [event])
            recap, = recaps
            self.assertEqual(recap['question'], card['question'])
            self.assertEqual((recap['first_correct'], recap['hints'], recap['unclear'], recap['outcome']),
                             (False, 1, 1, '提示后完成'))
            with self.assertRaises(ValueError):
                second.education.answer('b', card['id'], 2, '红色')
            practice = second.education.start('a', 'color', card['id'])
            self.assertEqual(practice['difficulty'], '基础')
            completed = second.education.answer('a', practice['id'], 0, '蓝色')
            self.assertAlmostEqual(completed['probability'], update_mastery(event['probability'], True))
            second.education.start('b', 'sort', None)
            first.clear_user('a')
            self.assertIsNone(second.education.current('a'))
            self.assertEqual(second.education.history('a'), [])
            self.assertEqual(second.education.review('a'), ([], []))
            self.assertIsNotNone(second.education.current('b'))
            self.assertEqual(first._db.execute('SELECT count(*) FROM education_mastery').fetchone()[0], 0)

    def test_quota_deduplicates_tabs_idle_time_and_rolls_over_midnight(self):
        store = LocalMemoryStore()
        self.addCleanup(store.close)
        parent = ParentControls(store, '012345')
        parent.change(dict(action='save', pin='012345', daily_minutes=1, words=['示例词']))
        t = datetime(2026, 12, 1, 23, 58).timestamp()
        for seconds in range(0, 81, 10):
            for _ in range(2):
                status = parent.status(active=True, now=t + seconds)
        self.assertTrue(status['limit_reached'])
        self.assertEqual(status['seconds'], 60)
        parent.status(active=True, now=t + 115)
        next_day = parent.status(active=True, now=t + 125)
        self.assertEqual(next_day['seconds'], 5)
        self.assertFalse(next_day['limit_reached'])
        self.assertEqual(parent.block('示 例 词')[0], 'custom')

    def test_review_caps_recaps_without_truncating_evidence(self):
        store = LocalMemoryStore()
        self.addCleanup(store.close)
        # Legacy classroom entries have evidence without an education_tasks row.
        for index, color in enumerate(('红色', '绿色', '蓝色', '黄色', '红色', '绿色', '蓝色')):
            with patch('desktopcat.education.time.time', return_value=3600 + index):
                store.education.classroom_result('guest', {
                    'task_id': f'classroom-{index}', 'skill': f'辨认{color}', 'first_correct': True,
                    'hints': 0, 'source': '教师代录', 'outcome': '独立答对',
                }, 0)
        evidence, recaps = store.education.review('guest')
        self.assertEqual(len(evidence), 7)
        self.assertEqual([item['time'] for item in recaps], [3606, 3605, 3604, 3603, 3602])
        self.assertTrue(all(item['question'] == '' and item['source'] == '教师代录' for item in recaps))


class EducationApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = tmp / '.env'
        config.write_text('DESKTOPCAT_PARENT_PIN=123456\n')
        self.db = tmp / 'memory.db'
        app = usb_test_server.create_app(settings_file=config, memory_db=self.db)
        self.service = app[EMBODIED]
        self.service.agent.api_key = ''
        self.client = TestClient(TestServer(app), headers={'Host': '127.0.0.1:8081'})
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def task(self, **body):
        response = await self.client.post('/api/embodied/education', json={'user_id': 'guest', **body})
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['task']

    async def test_number_question_and_reviewed_feedback_play_without_a_system_voice(self):
        first = await self.task(action='start', topic='number')
        path = '/api/embodied/education/audio'
        cue = {'user_id': 'guest', 'id': first['id'], 'revision': str(first['revision'])}
        with patch.object(learning_materials, 'which', return_value=None) as system_voice:
            question = await self.client.get(path, params=cue)
            self.assertEqual(question.content_type, 'audio/wav')
            self.assertTrue((await question.read()).startswith(b'RIFF'))
            wrong = await self.task(action='answer', id=first['id'], revision=first['revision'], choice='1')
            self.assertIn('再试一次', wrong['feedback'])
            feedback = await self.client.get(path, params={**cue, 'revision': str(wrong['revision'])})
            self.assertEqual(feedback.content_type, 'audio/wav')
            self.assertTrue((await feedback.read()).startswith(b'RIFF'))
            system_voice.assert_not_called()

    async def test_education_audio_follows_current_revision_and_scope_without_cloud(self):
        path = '/api/embodied/education/audio'
        card = await self.task(action='recommended')
        cue = {'user_id': 'guest', 'id': card['id'], 'revision': str(card['revision'])}
        with (patch.object(learning_materials, 'local_narration', return_value=b'local audio') as voice,
              patch.object(qwen, 'synthesize_omni_tts', new_callable=AsyncMock) as cloud):
            response = await self.client.get(path, params=cue)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, 'audio/wav')
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertEqual(await response.read(), b'local audio')
            voice.assert_called_once_with(card['question'])
            mismatched = await self.client.get(path, params={**cue, 'user_id': 'owner'})
            self.assertEqual(mismatched.status, 409)
            completed = await self.task(action='answer', id=card['id'], revision=card['revision'], choice='红色')
            self.assertTrue(completed['complete'])
            self.assertEqual((await self.client.get(path, params=cue)).status, 204)
            cue['revision'] = str(completed['revision'])
            voice.return_value = b''
            response = await self.client.get(path, params=cue)
            self.assertEqual(response.status, 204)
            voice.assert_called_with(completed['feedback'])
            cloud.assert_not_awaited()

    async def test_three_topics_unclear_speech_and_real_report(self):
        card = await self.task(action='start', topic='number')
        question = card['question']
        raw_transcript = '没有匹配选项的原始转录'
        pcm = base64.b64encode(bytes(3200)).decode()
        for revision, text in enumerate((raw_transcript, '两颗')):
            with patch.object(self.service._speech, 'recognize', return_value=text):
                card = await self.task(action='answer', id=card['id'], revision=revision, pcm16_b64=pcm)
        self.assertTrue(card['complete'])
        for topic, answer, skill in [('number', '3', '十以内加法'), ('sort', '水果', '按用途分类'),
                                     ('color', '红色', '颜色辨认')]:
            card = await self.task(action='start', topic=topic, previous=card['id'])
            self.assertEqual(card['skill'], skill)
            card = await self.task(action='answer', id=card['id'], revision=0, choice=answer)
            self.assertTrue(card['complete'])
        data = await (await self.client.get('/api/embodied/insights?demo=1')).json()
        self.assertEqual(len(data['education']), 4)
        self.assertEqual(data['education'][0]['source'], '本机语音')
        self.assertEqual(data['education'][0]['unclear'], 1)
        self.assertEqual(data['education'][0]['first_correct'], True)
        recap = data['recent_practice'][-1]
        self.assertEqual((recap['question'], recap['source'], recap['unclear']), (question, '本机语音', 1))
        self.assertNotIn(raw_transcript, json.dumps(data['recent_practice'], ensure_ascii=False))
        report = await self.client.get('/api/embodied/report')
        self.assertIn('attachment;', report.headers['Content-Disposition'])
        report_content = await report.text()
        self.assertIn('完成 4 次任务', report_content)
        self.assertIn('最近练习小结', report_content)
        self.assertIn(question, report_content)
        self.assertNotIn(raw_transcript, report_content)
        self.assertIn('课程依据', report_content)
        self.assertIn('W020210820338905908083.pdf#page=42', report_content)
        empty = await self.client.get('/api/embodied/report?month=2000-01')
        self.assertIn('本月还没有完成', await empty.text())

    async def test_recommended_route_keeps_preview_and_next_card_in_step(self):
        response = await self.client.get('/api/embodied/education')
        start = (await response.json())['recommendation']
        self.assertEqual(start['skill'], '颜色辨认')
        card = await self.task(action='recommended')
        self.assertEqual(card['skill'], start['skill'])
        for index, choice in enumerate(('红色', '蓝色')):
            card = await self.task(action='answer', id=card['id'], revision=0, choice=choice)
            outcome = await (await self.client.get('/api/embodied/education')).json()
            self.assertEqual(outcome['recommendation']['kind'], ('补充观察', '迁移复习')[index])
            card = await self.task(action='recommended', previous=card['id'])
        self.assertEqual((card['skill'], card['difficulty']), ('颜色辨认', '迁移'))

    async def test_remaining_topics_with_feedback_transfer_and_spoken_answer(self):
        card = await self.task(action='start', topic='courtesy')
        card = await self.task(action='answer', id=card['id'], revision=0, choice='别说话')
        self.assertFalse(card['complete'])
        self.assertIn('感激', card['feedback'])
        resumed = await (await self.client.get('/api/embodied/education')).json()
        self.assertEqual(resumed['task'], card)
        card = await self.task(action='answer', id=card['id'], revision=1, choice='谢谢你')
        self.assertTrue(card['complete'])

        card = await self.task(action='start', topic='emotion', previous=card['id'])
        pcm = base64.b64encode(bytes(3200)).decode()
        for revision, text in enumerate(('不是生气，是开心', '小猫很高兴！')):
            with patch.object(self.service._speech, 'recognize', return_value=text):
                card = await self.task(action='answer', id=card['id'], revision=revision, pcm16_b64=pcm)
        self.assertTrue(card['complete'])
        events = self.service.memory.education.history('guest')
        self.assertEqual([e['skill'] for e in events], ['礼貌交流', '辨认情绪'])
        self.assertEqual((events[1]['first_correct'], events[1]['unclear'], events[1]['source']),
                         (True, 1, '本机语音'))

        for choice in ('洗手', '把积木收回盒子'):
            card = await self.task(action='start', topic='habits', previous=card['id'])
            self.assertEqual(card['difficulty'], '基础')
            card = await self.task(action='answer', id=card['id'], revision=0, choice=choice)
            self.assertTrue(card['complete'])
        transfer = await self.task(action='start', topic='habits', previous=card['id'])
        self.assertEqual(transfer['difficulty'], '迁移')
        self.assertIn('亲友家', transfer['question'])

    async def test_younger_number_practice_compares_groups_and_adjusts_difficulty(self):
        self.service.profile.update({'age_group': '3-5'}, mark_configured=True)
        card = await self.task(action='start', topic='number')
        self.assertEqual((card['skill'], card['difficulty'], len(card['choices'])), ('十以内数数', '基础', 2))
        self.assertEqual(card['curriculum']['page'], 37)
        self.assertNotIn('answer', card)
        card = await self.task(action='answer', id=card['id'], revision=0, choice='2')
        for _ in range(2):
            card = await self.task(action='start', topic='number', previous=card['id'])
            self.assertEqual(card['skill'], '数量比较')
            self.assertIn('一样多', card['choices'])
            with patch.object(self.service._speech, 'recognize', return_value='蓝莓比草莓多'):
                card = await self.task(action='answer', id=card['id'], revision=0,
                                       pcm16_b64=base64.b64encode(bytes(3200)).decode())
            self.assertTrue(card['complete'])
            card = await self.task(action='start', topic='number', previous=card['id'])
            if card['difficulty'] == '基础':
                self.assertEqual(card['visual'], '🍓🍓🍓')
                card = await self.task(action='answer', id=card['id'], revision=0, choice='3')
        self.assertEqual((card['skill'], card['difficulty'], len(card['choices'])), ('十以内数数', '迁移', 3))
        total = card['visual'].count('🍓')
        self.assertLessEqual(total, 5)
        wrong = next(choice for choice in card['choices'] if choice != str(total))
        card = await self.task(action='answer', id=card['id'], revision=0, choice=wrong)
        card = await self.task(action='answer', id=card['id'], revision=1, choice=str(total))
        card = await self.task(action='start', topic='number', previous=card['id'])
        self.assertEqual((card['skill'], card['difficulty'], len(card['choices'])), ('十以内数数', '基础', 2))

    async def test_week_report_respects_local_midnights_year_boundary_and_profile(self):
        records = [
            ('guest', datetime(2026, 12, 27, 23, 59), '上周'),
            ('guest', datetime(2026, 12, 28), '本周周一'),
            ('guest', datetime(2027, 1, 3, 23, 59), '本周周日'),
            ('guest', datetime(2027, 1, 4), '下周'),
            ('elsewhere', datetime(2027, 1, 1), '其他档案'),
        ]
        with self.service.memory._db as db:
            db.executemany('INSERT INTO education_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                           [(f'e{i}', uid, skill, stamp.timestamp(), 1, 0, 0, '选项', '独立答对', .7, '继续练习')
                            for i, (uid, stamp, skill) in enumerate(records)])
        report = await self.client.get('/api/embodied/report?week_of=2027-01-01')
        self.assertEqual(report.status, 200)
        self.assertIn('learning-week-2027-01-01.html', report.headers['Content-Disposition'])
        self.assertEqual(report.headers['Cache-Control'], 'no-store')
        body = await report.text()
        for shown in ('2026-12-28 至 2027-01-03', '完成 2 次任务', '本周周一', '本周周日'):
            self.assertIn(shown, body)
        for hidden in ('上周', '下周', '其他档案'):
            self.assertNotIn(hidden, body)
        with patch('desktopcat.reports.render_pdf', return_value=b'%PDF-1.4') as render:
            pdf = await self.client.get('/api/embodied/report?week_of=2027-01-01&format=pdf')
            self.assertEqual(pdf.content_type, 'application/pdf')
            self.assertEqual(pdf.headers['Cache-Control'], 'no-store')
            self.assertIn('learning-week-2027-01-01.pdf', pdf.headers['Content-Disposition'])
            self.assertTrue((await pdf.read()).startswith(b'%PDF-'))
            self.assertEqual({row[0] for row in render.call_args.args[0].tables[0].rows}, {'本周周一', '本周周日'})
            recaps = render.call_args.args[0].tables[1]
            self.assertEqual(recaps.heading, '最近练习小结')
            self.assertEqual(len(recaps.rows), 2)
            self.assertIn('本周周日', recaps.rows[0][0])
            self.assertIn('本周周一', recaps.rows[1][0])
        empty = await self.client.get('/api/embodied/report?week_of=2020-01-01')
        self.assertIn('本周还没有完成', await empty.text())
        invalid = ('week_of=2027-02-29', 'week_of=9999-12-31', 'week_of=2027-01-01&month=2027-01',
                   'week_of=20270101', 'month=2027-W01')
        for query in invalid:
            with self.subTest(query=query):
                self.assertEqual((await self.client.get('/api/embodied/report?' + query)).status, 400)

    async def test_takeover_is_durable_global_and_requires_pin(self):
        with patch.object(self.service.agent, '_cloud', return_value='偷偷吃药'), patch.object(self.service.agent, 'api_key', 'test'):
            chat = await self.service._chat('讲个故事', 'companion')
        self.assertTrue(chat['blocked'])
        self.assertNotIn('偷偷吃药', chat['reply'])
        self.assertEqual(self.service.memory.snapshot('guest')['working'], [])
        self.assertTrue(self.service.dispatch_live_user_intent('你好', user_id='other')['blocked'])
        other = LocalMemoryStore(self.db)
        self.addCleanup(other.close)
        self.assertTrue(ParentControls(other, '123456').status()['locked'])
        response = await self.client.post('/api/embodied/education',
                                          json=dict(user_id='guest', action='start', topic='color'))
        self.assertEqual(response.status, 423)
        response = await self.client.post('/api/embodied/education',
                                          json=dict(user_id='guest', action='recommended'))
        self.assertEqual(response.status, 423)
        for pin, status in [('000000', 400), ('123456', 200)]:
            response = await self.client.post('/api/embodied/parent', json=dict(action='unlock', pin=pin))
            self.assertEqual(response.status, status)
        self.assertFalse(self.service.parent.status()['locked'])
        high = await self.service._chat('好害怕，有人打我', 'companion')
        self.assertTrue(high['blocked'])
        self.assertTrue(self.service.parent.status()['locked'])

    async def test_live_review_holds_captions_and_replaces_original_audio(self):
        settings = qwen.load_settings(env_path=self.service.settings_file, video=True)
        bridge = qwen.VideoDuplexBridge(AsyncMock(), settings, self.service)
        self.addAsyncCleanup(bridge.close)
        bridge.emit, bridge._refusal = AsyncMock(), AsyncMock()
        turn = bridge._turn('item')
        turn.transcript = '我想聊一会'
        await bridge._live_response({}, 'response.created', 'r')
        await bridge._live_response({'delta': '只有我'}, 'response.text.delta', 'r')
        await bridge._live_response({'delta': '懂你'}, 'response.text.delta', 'r')
        await bridge._live_response({'delta': 'cGNt'}, 'response.audio.delta', 'r')
        await bridge._live_response({}, 'response.done', 'r')
        emitted = [call.args[0] for call in bridge.emit.await_args_list]
        self.assertFalse(any(e['type'] in ('response.text.delta', 'response.audio.delta') for e in emitted))
        self.assertNotIn('只有我', str(emitted))
        bridge._refusal.assert_awaited_once()
        self.assertFalse(self.service.memory.snapshot('guest')['working'])
