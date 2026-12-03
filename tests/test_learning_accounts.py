from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp import CookieJar
from aiohttp.test_utils import TestClient, TestServer

from desktopcat.embodied import EMBODIED
from desktopcat.learning_accounts import ADULT_COOKIE, LEARNER_COOKIE
from desktopcat.memory_store import LocalMemoryStore
from desktopcat.parent_controls import ParentControls
from usb_test_server import create_app


PREFIX = '/api/embodied/'


class LearningAccountTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.config = self.root / '.env'
        self.config.write_text('DESKTOPCAT_PARENT_PIN=012345\n')
        self.db = self.root / 'learning.db'
        self.server, self.teacher = await self.start()

    async def start(self):
        app = create_app(settings_file=self.config, memory_db=self.db)
        app[EMBODIED].agent.api_key = ''
        server = TestServer(app)
        client = await self.browser(server)
        return server, client

    async def browser(self, server):
        client = TestClient(server, cookie_jar=CookieJar(unsafe=True), headers={'Host': '127.0.0.1:8081'})
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def send(self, client, route, data=None, status=200, **kwargs):
        if data is not None:
            response = await client.post(PREFIX + route, json=data, **kwargs)
        else:
            response = await client.get(PREFIX + route, **kwargs)
        self.assertEqual(response.status, status, await response.text())
        return response

    async def unlock(self, client):
        result = await self.send(client, 'learning/session', dict(action='unlock', pin='012345'))
        self.assertTrue(result.cookies[ADULT_COOKIE]['httponly'])
        self.assertEqual(result.cookies[ADULT_COOKIE]['samesite'], 'Strict')
        return result.cookies[ADULT_COOKIE].value

    async def accounts(self):
        await self.unlock(self.teacher)
        roster = await (await self.send(self.teacher, 'learning/roster',
                                        dict(action='save_class', name='星星班'))).json()
        class_id = roster['classes'][0]['id']
        for name, age in [('小鹿', '3-5'), ('小松', '6-8'), ('小芽', '6-8')]:
            roster = await (await self.send(self.teacher, 'learning/roster', dict(
                action='save_learner', name=name, age_group=age, class_id=class_id))).json()
        return class_id, {entry['name']: entry['user_id'] for entry in roster['profiles']}

    async def select(self, client, uid):
        token = await self.unlock(client)
        response = await self.send(client, 'learning/session', dict(action='select', user_id=uid))
        data = await response.json()
        self.assertEqual((data['manage'], data['learner']['user_id']), (False, uid))
        return token, response.cookies[LEARNER_COOKIE].value

    async def card(self, client, uid, topic='number'):
        result = await self.send(client, 'education', dict(action='start', user_id=uid, topic=topic))
        return (await result.json())['task']

    async def answer(self, client, uid, card, choice):
        result = await self.send(client, 'education',
                                 dict(action='answer', user_id=uid, id=card['id'], revision=card['revision'], choice=choice))
        return (await result.json())['task']

    async def test_full_memory_is_visible_only_after_management_verification(self):
        _, learners = await self.accounts()
        uid = learners['小鹿']
        marker = 'fictional private lantern record'
        with self.server.app[EMBODIED].memory._db as db:
            db.execute("INSERT INTO memory_episodes (user_id, category, summary, tags, importance, created_at)"
                       " VALUES (?, 'learning', ?, '[]', .6, 1)", (uid, marker))
        visitor, learner = await self.browser(self.server), await self.browser(self.server)
        await self.select(learner, learners['小松'])
        for client in (visitor, learner):
            state = await self.send(client, 'state')
            self.assertNotIn(marker, await state.text())
            self.assertNotIn('all_memory', await state.json())
            await self.send(client, 'memory?user_id=all', status=401)
        full = await self.send(self.teacher, 'memory?user_id=all')
        self.assertEqual(full.headers['Cache-Control'], 'no-store')
        self.assertIn(marker, await full.text())

    async def test_local_pin_rotation_rejects_old_sessions_and_preserves_an_open_takeover(self):
        _, learners = await self.accounts()
        learner = await self.browser(self.server)
        uid = learners['小鹿']
        await self.select(learner, uid)
        await self.send(self.teacher, 'parent', dict(action='save', pin='012345', daily_minutes=30, words=['示例词']))
        parent = self.server.app[EMBODIED].parent
        parent.takeover()
        incident = parent.incident()
        with closing(LocalMemoryStore(self.db)) as store:
            editor = ParentControls(store, '012345')
            with self.assertRaisesRegex(ValueError, '验证码不正确'):
                editor.configure_pin('111111', '023456')
            await self.send(self.teacher, 'learning/roster')
            editor.configure_pin('012345', '023456')
            revision, salt, digest, iterations = store._db.execute(
                'SELECT generation, salt, digest, iterations FROM guardian_pin').fetchone()
            self.assertEqual((revision, len(salt), len(digest), iterations), (1, 16, 32, 600_000))

        await self.send(self.teacher, 'learning/roster', status=401)
        learner_status = await (await self.send(learner, 'learning/session')).json()
        self.assertIsNone(learner_status['learner'])
        await self.send(learner, 'education', dict(action='start', user_id=uid, topic='number'), status=409)
        await self.send(self.teacher, 'learning/session', dict(action='unlock', pin='012345'), status=400)
        await self.send(self.teacher, 'learning/session', dict(action='unlock', pin='023456'))
        roster = await (await self.send(self.teacher, 'learning/roster')).json()
        self.assertIn(uid, {item['user_id'] for item in roster['profiles']})
        self.assertEqual(parent.incident(), incident)
        policy = await (await self.send(self.teacher, 'parent')).json()
        self.assertEqual((policy['locked'], policy['daily_minutes'], policy['words']), (True, 30, ['示例词']))
        await self.send(self.teacher, 'parent', dict(action='unlock', pin='012345'), status=400)
        resumed = await (await self.send(self.teacher, 'parent', dict(action='unlock', pin='023456'))).json()
        self.assertFalse(resumed['locked'])
        self.assertEqual(parent.incident()['id'], incident['id'])
        self.assertIsNotNone(parent.incident()['closed'])
        await self.server.close()
        _, restarted = await self.start()
        await self.send(restarted, 'learning/session', dict(action='unlock', pin='012345'), status=400)
        await self.send(restarted, 'learning/session', dict(action='unlock', pin='023456'))

    async def test_two_browsers_have_independent_age_tasks_reports_and_replay_protection(self):
        _, learners = await self.accounts()
        a, b = await self.browser(self.server), await self.browser(self.server)
        uid_a, uid_b = learners['小鹿'], learners['小松']
        old_admin, old_learner = await self.select(a, uid_a)
        await self.select(b, uid_b)
        await self.send(a, 'learning/roster', status=401)
        await self.send(a, 'learning/roster', status=401, cookies={ADULT_COOKIE: old_admin})
        card_a, card_b = await self.card(a, uid_a), await self.card(b, uid_b)
        self.assertEqual((len(card_a['choices']), len(card_b['choices'])), (2, 3))
        self.assertNotEqual(card_a['id'], card_b['id'])
        await self.send(b, 'education', dict(action='answer', user_id=uid_b, id=card_a['id'], revision=0, choice='2'),
                        status=400)
        await self.send(b, 'education', dict(action='answer', user_id=uid_a, id=card_a['id'], revision=0, choice='2'),
                        status=409)
        self.assertTrue((await self.answer(a, uid_a, card_a, '2'))['complete'])
        data = await (await self.send(a, 'insights?demo=1&user_id=' + uid_a)).json()
        self.assertFalse(data.get('is_demo_baseline', False))
        self.assertEqual(len(data['education']), 1)
        self.assertEqual([item['question'] for item in data['recent_practice']], [card_a['question']])
        second = await (await self.send(b, 'insights?user_id=' + uid_b)).json()
        self.assertEqual(second['recent_practice'], [])
        await self.send(b, 'insights?user_id=' + uid_a, status=409)
        await self.send(b, 'education?user_id=' + uid_a, status=409)
        await self.send(b, 'report?user_id=' + uid_a, status=409)
        await self.send(b, 'report?format=pdf&user_id=' + uid_a, status=409)
        report = await (await self.send(a, 'report?user_id=' + uid_a)).text()
        self.assertIn('小鹿的启蒙成长月报', report)
        self.assertIn('完成 1 次任务', report)
        self.assertIn('最近练习小结', report)
        report_b = await (await self.send(b, 'report?user_id=' + uid_b)).text()
        self.assertIn('完成 0 次任务', report_b)
        self.assertNotIn('最近练习小结', report_b)
        await self.send(a, 'learning/session', dict(action='exit'))
        replay = await self.browser(self.server)
        await self.send(replay, 'education?user_id=' + uid_a, status=409, cookies={LEARNER_COOKIE: old_learner})
        await self.send(b, 'education', dict(action='recommended', user_id=uid_a, previous=card_a['id']), status=409)
        recovered = await (await self.send(replay, 'education')).json()
        self.assertEqual(recovered['recommendation']['skill'], '颜色辨认')
        self.assertIsNone(recovered['task'])
        await self.send(replay, 'memory?user_id=' + uid_a, status=403)
        await self.send(replay, 'chat', dict(user_id=uid_a, text='你好'), status=403)
        blocked = await replay.delete(PREFIX + 'memory?user_id=all')
        self.assertEqual(blocked.status, 401)
        await self.select(a, uid_b)
        resumed = await (await self.send(a, 'education?user_id=' + uid_b)).json()
        self.assertEqual(resumed['task']['id'], card_b['id'])

    async def test_class_period_current_membership_archive_and_export_are_protected(self):
        class_id, learners = await self.accounts()
        today = date(2026, 12, 3)
        monday = today - timedelta(days=today.weekday())
        math = ('十以内数数', 1, 0, 0, .8)
        social = ('礼貌交流', 0, 1, 2, .4)
        events = [('小鹿', monday, math), ('小松', monday + timedelta(days=6), social),
                  ('小鹿', monday - timedelta(days=1), social), ('小鹿', monday + timedelta(days=7), social)]
        with self.server.app[EMBODIED].memory._db as db:
            for i, (name, day, (skill, correct, hints, unclear, mastery)) in enumerate(events):
                stamp = datetime.combine(day, datetime.min.time()).timestamp()
                db.execute('INSERT INTO education_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                           ('period-' + str(i), learners[name], skill, stamp, correct, hints, unclear,
                            '选项', '独立答对' if correct else '提示后完成', mastery, '下一题'))
            materials = [
                (learners['小鹿'], 'book', 10, monday),
                (learners['小松'], 'stroke', 20, monday + timedelta(days=6)),
                (learners['小芽'], 'stroke', 21, monday + timedelta(days=2)),
                (learners['小鹿'], 'book', 11, monday - timedelta(days=1)),
                (learners['小松'], 'stroke', 22, monday + timedelta(days=7)),
                ('guest', 'book', 12, monday),
            ]
            db.executemany('INSERT INTO material_progress VALUES(?,?,?,?)',
                           [(uid, kind, marker, datetime.combine(day, datetime.min.time()).timestamp())
                            for uid, kind, marker, day in materials])
        period = 'learning/class?class_id=' + class_id + '&week_of=' + today.isoformat()
        visitor = await self.browser(self.server)
        await self.send(visitor, period, status=401)
        await self.send(visitor, period + '&download=pdf', status=401)
        with patch('desktopcat.reports.render_pdf', return_value=b'%PDF-1.4') as render:
            pdf = await self.send(self.teacher, period + '&download=pdf')
            self.assertEqual(pdf.content_type, 'application/pdf')
            self.assertIn('class-week-', pdf.headers['Content-Disposition'])
            self.assertEqual({row[0] for row in render.call_args.args[0].tables[0].rows}, {'小鹿', '小松', '小芽'})
            self.assertEqual(render.call_args.args[0].tables[2].heading, '绘本与笔画')
        summary = await (await self.send(self.teacher, period)).json()
        self.assertEqual((len(summary['members']), summary['participating'], summary['completed']), (3, 2, 2))
        self.assertEqual([row['skill'] for row in summary['skills']], ['礼貌交流', '十以内数数'])
        self.assertIn(dict(name='小芽', completed=0, correct=0, hints=0, unclear=0), summary['members'])
        materials_summary = summary['materials']
        self.assertEqual((materials_summary['participating'], materials_summary['book'], materials_summary['stroke']),
                         (3, 1, 2))
        self.assertIn(dict(name='小芽', book=0, stroke=1), materials_summary['members'])
        monthly = await (await self.send(self.teacher, 'learning/class?class_id=' + class_id + '&month=2026-12')).json()
        self.assertEqual((monthly['materials']['book'], monthly['materials']['stroke']), (0, 3))
        response = await self.send(self.teacher, period + '&download=1')
        self.assertIn('class-week-', response.headers['Content-Disposition'])
        report = await response.text()
        self.assertIn('2/3 人参与 · 完成 2 次任务', report)
        self.assertIn('绘本与笔画 3/3 人参与 · 跟读 1 页 · 描写 2 字', report)
        self.assertNotIn(learners['小芽'], report)
        a = await self.browser(self.server)
        await self.select(a, learners['小鹿'])
        await self.send(a, period, status=401)
        await self.send(self.teacher, 'learning/roster', dict(action='save_learner', user_id=learners['小鹿'],
                        name='小鹿', age_group='3-5', class_id=class_id, archived=True))
        await self.send(a, 'education?user_id=' + learners['小鹿'], status=409)
        summary = await (await self.send(self.teacher, period)).json()
        self.assertEqual((len(summary['members']), summary['participating'], summary['completed']), (2, 1, 1))
        self.assertEqual((summary['materials']['participating'], summary['materials']['book']), (2, 0))
        self.assertEqual(len(self.server.app[EMBODIED].memory.education.history(learners['小鹿'])), 3)

    async def test_profiles_survive_restart_and_invalid_changes_are_rejected(self):
        class_id, learners = await self.accounts()
        await self.send(self.teacher, 'learning/roster', dict(action='save_class', name='星星班'), status=400)
        base = dict(action='save_learner', name='小鹿', age_group='3-5', class_id=class_id)
        for change in ({}, {'age_group': 'latest'}, {'class_id': 'missing'}, {'user_id': 'guest'}):
            await self.send(self.teacher, 'learning/roster', {**base, **change}, status=400)
        await self.teacher.close()
        _, new = await self.start()
        await self.send(new, 'learning/roster', status=401)
        await self.unlock(new)
        roster = await (await self.send(new, 'learning/roster')).json()
        self.assertEqual({item['name']: item['user_id'] for item in roster['profiles']}, learners)
        self.assertEqual(roster['classes'], [dict(id=class_id, name='星星班')])

    async def test_color_classroom_records_into_selected_learner_and_rejects_expired_session(self):
        _, learners = await self.accounts()
        client = await self.browser(self.server)
        uid = learners['小鹿']
        await self.select(client, uid)
        async with client.ws_connect('/ws/classroom?user_id=' + uid) as ws:
            state = {}

            async def send(kind, **data):
                await ws.send_json({**{key: state.get(key) for key in ('session_id', 'generation', 'task_id', 'turn_id')},
                                    'type': kind, **data})
                return await ws.receive_json(timeout=2)

            state = await send('session.start', activity='game')
            state = await send('object.observe', card='红色')
            state = await send('turn.submit', teacher_text='红色')
            self.assertEqual(state['phase'], 'complete')
            store = self.server.app[EMBODIED].memory.education
            self.assertEqual([event['skill'] for event in store.history(uid)], ['辨认红色'])
            self.assertEqual(store.history('guest'), [])
            await self.send(client, 'learning/session', dict(action='exit'))
            response = await send('task.next')
            self.assertEqual(response['type'], 'error')
            self.assertIn('学习档案已切换', response['message'])
