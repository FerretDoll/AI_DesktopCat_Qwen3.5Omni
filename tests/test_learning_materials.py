import base64
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
import wave
from zipfile import ZipFile

import cv2
import numpy as np
from aiohttp.test_utils import TestClient, TestServer

from desktopcat.aruco_persona import ArucoPersonaEngine, DICTIONARY_ID
from desktopcat.embodied import EMBODIED
from desktopcat.learning_materials import GLYPHS, NARRATION_PACK, grade_strokes, narration_key, visible_marker
from scripts.render_learning_audio import narration_lines
from usb_test_server import create_app


PATH = '/api/embodied/learning/'


def marker_image(*ids):
    frame = np.full((480, 640), 255, dtype=np.uint8)
    dictionary = cv2.aruco.getPredefinedDictionary(DICTIONARY_ID)
    for offset, marker in enumerate(ids):
        x = 65 + offset * 160
        frame[70:166, x:x+96] = cv2.aruco.generateImageMarker(dictionary, marker, 96)
    return frame


class MarkersAndStrokesTests(TestCase):
    def test_bundled_audio_covers_the_reviewed_curriculum(self):
        expected = {narration_key(text) for text in narration_lines()}
        with ZipFile(NARRATION_PACK) as archive:
            self.assertEqual(set(archive.namelist()), expected)
            for name in expected:
                with wave.open(BytesIO(archive.read(name))) as clip:
                    self.assertEqual((clip.getnchannels(), clip.getsampwidth(), clip.getframerate()), (1, 2, 16000))
                    self.assertTrue(any(clip.readframes(clip.getnframes())))

    def test_real_marker_projection_and_distinct_modes(self):
        detector = ArucoPersonaEngine()
        self.assertEqual(visible_marker(detector.find_markers(marker_image(11)), 'book'),
                         {'status': 'found', 'id': 11})
        self.assertEqual(visible_marker(detector.find_markers(marker_image(11, 12)), 'book')['status'], 'multiple')
        self.assertEqual(visible_marker(detector.find_markers(marker_image(2)), 'book')['status'], 'waiting')
        ar = visible_marker(detector.find_markers(marker_image(23)), 'stroke')
        self.assertEqual(ar['status'], 'found')
        self.assertEqual(len(ar['paths']), 2)
        self.assertAlmostEqual(ar['grid'][0][0], (65 + 1.5 * 95) / 640, places=3)
        self.assertAlmostEqual(ar['grid'][2][1], (70 + 2 * 95) / 480, places=3)
        flipped = cv2.rotate(marker_image(23), cv2.ROTATE_180)
        other = visible_marker(detector.find_markers(flipped), 'stroke')
        self.assertEqual(other['status'], 'found')
        self.assertLess(other['grid'][2][1], other['grid'][0][1])
        self.assertEqual(detector.current()['id'], 0)

    def test_stroke_validation_enforces_order_and_direction(self):
        _, guide = GLYPHS[23]
        horizontal, vertical = [path for _, path in guide]
        self.assertEqual(grade_strokes(23, [horizontal])[:2], (1, False))
        self.assertEqual(grade_strokes(23, [horizontal, vertical])[:2], (2, True))
        self.assertEqual(grade_strokes(23, [vertical, horizontal])[:2], (0, False))
        self.assertEqual(grade_strokes(23, [horizontal[::-1]])[:2], (0, False))
        with self.assertRaises(ValueError):
            grade_strokes(23, [[[.2, .3], [2, .4]]])


class MaterialsApiTests(IsolatedAsyncioTestCase):
    async def test_book_and_stroke_progress_only_saves_completed_items(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(settings_file=root / 'fixture.env', memory_db=root / 'materials.db')
            service = app[EMBODIED]
            transcript = '小猫带着蓝风筝'
            service._speech = SimpleNamespace(available=True, recognize=lambda raw: transcript)
            client = TestClient(TestServer(app), headers={'Host': '127.0.0.1:8081'})
            await client.start_server()
            try:
                endpoint = PATH + 'materials'
                data = await (await client.get(endpoint)).json()
                self.assertEqual((len(data['pages']), len(data['glyphs'])), (4, 6))
                self.assertFalse(data['progress']['book'])
                printed = await client.get(PATH + 'material-print/book')
                body = await printed.text()
                self.assertEqual(body.count('data:image/png;base64,'), 4)
                self.assertIn('kite-story.png', body)
                self.assertIn('/static/learning-print.js', body)
                self.assertIn('id="print-material"', body)
                font = await client.get(PATH + 'material-font', headers={'Range': 'bytes=0-3'})
                self.assertEqual((font.status, font.content_type), (206, 'font/ttf'))
                self.assertEqual(await font.read(), b'\x00\x01\x00\x00')
                stroke_cards = await (await client.get(PATH + 'material-print/stroke')).text()
                self.assertEqual(stroke_cards.count('data:image/png;base64,'), 6)
                jpeg = cv2.imencode('.jpg', marker_image(12))[1].tobytes()
                seen = await client.post(PATH + 'material-marker?kind=book&user_id=guest', data=jpeg)
                self.assertEqual(await seen.json(), {'status': 'found', 'id': 12})
                self.assertEqual(seen.headers['Cache-Control'], 'no-store')
                with patch('desktopcat.learning_materials.which', return_value=None) as system_voice:
                    listen = await client.post(endpoint, json=dict(action='listen', id=10, user_id='guest', audio=True))
                narration = await listen.json()
                self.assertEqual(narration['spoken'], '小猫带着蓝风筝。')
                self.assertTrue(base64.b64decode(narration['audio_b64']).startswith(b'RIFF'))
                system_voice.assert_not_called()
                pcm = base64.b64encode(bytes(3200)).decode()
                payload = dict(action='read', id=10, user_id='guest', pcm16_b64=pcm)
                transcript = '河边的白色大白鹅'
                retry = await (await client.post(endpoint, json=payload)).json()
                self.assertEqual(retry['status'], 'retry')
                self.assertFalse(retry['progress']['book'])
                transcript = '小猫带着蓝风筝'
                for _ in range(2):
                    result = await (await client.post(endpoint, json=payload)).json()
                    self.assertEqual(result['progress']['book'], [10])
                    self.assertNotIn(transcript, str(result))
                horizontal = GLYPHS[20][1][0][1]
                result = await (await client.post(endpoint, json=dict(action='write', id=20, user_id='guest',
                                                                     strokes=[horizontal]))).json()
                self.assertEqual(result['progress'], {'book': [10], 'stroke': [20]})
                self.assertEqual(len(service.insights._activities('guest')), 2)
                self.assertEqual(service.memory.materials_progress('unrelated'), {'book': [], 'stroke': []})
                week_of = date(2026, 12, 3)
                completed = datetime.combine(week_of, datetime.min.time()).timestamp() + 3600
                with service.memory._db as db:
                    db.execute('UPDATE material_progress SET completed_at=? WHERE user_id=?', (completed, 'guest'))
                    db.executemany('INSERT INTO material_progress VALUES(?,?,?,?)', [
                        ('guest', 'book', 11, datetime(2020, 1, 1, 12).timestamp()),
                        ('unrelated', 'stroke', 25, completed),
                    ])
                insights = await (await client.get('/api/embodied/insights?user_id=guest')).json()
                self.assertEqual({(row['activity'], row['title']) for row in insights['material_completions']},
                                 {('绘本跟读', '《小猫和蓝风筝》 · 起风了'), ('笔画练习', '一'),
                                  ('绘本跟读', '《小猫和蓝风筝》 · 风筝落下来')})
                self.assertFalse(insights['education'])
                week = await client.get('/api/embodied/report?user_id=guest&week_of=' + week_of.isoformat())
                self.assertEqual(week.status, 200)
                html = await week.text()
                for shown in ('绘本与笔画完成记录', '起风了', '笔画练习', '绘本与笔画完成 2 项'):
                    self.assertIn(shown, html)
                for hidden in ('风筝落下来', '<td>木</td>', transcript):
                    self.assertNotIn(hidden, html)
                pdf = await client.get('/api/embodied/report?user_id=guest&format=pdf&week_of=' + week_of.isoformat())
                self.assertEqual(pdf.content_type, 'application/pdf')
                self.assertIn(b'/FontFile2', await pdf.read())
                month = await (await client.get('/api/embodied/report?user_id=guest&month=2020-01')).text()
                self.assertIn('风筝落下来', month)
                self.assertNotIn('起风了', month)
                self.assertEqual((await client.get(endpoint + '?user_id=someone_else')).status, 409)
                service.parent.takeover()
                self.assertEqual((await client.post(endpoint, json=payload)).status, 423)
                service.memory.clear_user('guest')
                self.assertEqual(service.memory.materials_progress('guest'), {'book': [], 'stroke': []})
            finally:
                await client.close()
