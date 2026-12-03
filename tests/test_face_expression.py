from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np
from aiohttp.test_utils import TestClient, TestServer

from desktopcat.embodied import EMBODIED
from desktopcat.face_expression import FaceExpression, LANDMARKS
from scripts.evaluate_expression import evaluate
from usb_test_server import create_app


DETECTION = np.concatenate(([0, 0, 112, 112], LANDMARKS.reshape(-1), [.95]))
IMAGE = np.repeat(((np.indices((112, 112)).sum(axis=0) % 2) * 140 + 55).astype(np.uint8)[:, :, None], 3, axis=2)


class FaceExpressionTests(TestCase):
    def test_confidence_and_quality_rejection(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fake.onnx'
            classifier = FaceExpression(path)
            detector = Mock(has_landmarks=True)
            self.assertEqual(classifier.observe(IMAGE, detector), {'status': 'model_missing'})
            path.touch()
            detector.has_landmarks = False
            self.assertEqual(classifier.observe(IMAGE, detector), {'status': 'detector_missing'})
            detector.has_landmarks = True
            detector.detect_landmarks.return_value = []
            self.assertEqual(classifier.observe(IMAGE, detector), {'status': 'no_face'})
            detector.detect_landmarks.return_value = [DETECTION, DETECTION]
            self.assertEqual(classifier.observe(IMAGE, detector), {'status': 'multiple_faces'})
            detector.detect_landmarks.return_value = [DETECTION]
            with patch.object(classifier, '_scores') as scores:
                self.assertEqual(classifier.observe(np.zeros_like(IMAGE), detector), {'status': 'poor_quality'})
                scores.assert_not_called()
                scores.return_value = np.zeros(7)
                self.assertEqual(classifier.observe(IMAGE, detector), {'status': 'uncertain'})
                scores.return_value = np.array([.01, .01, .01, .9, .04, .01, .02])
                self.assertEqual(classifier.observe(IMAGE, detector), {'status': 'observed', 'label': 'happy'})
                scores.side_effect = cv2.error('invalid model')
                self.assertEqual(classifier.observe(IMAGE, detector), {'status': 'model_error'})
                self.assertFalse(classifier.available)


class FaceExpressionApiTests(IsolatedAsyncioTestCase):
    async def test_camera_endpoint_observes_only_when_selected_and_keeps_identity_and_memory(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            local = create_app(settings_file=root / 'fixture.env', memory_db=root / 'fixture.db')
            service = local[EMBODIED]
            client = TestClient(TestServer(local), headers={'Host': '127.0.0.1:8081'})
            await client.start_server()
            try:
                vision = '/api/embodied/vision?aruco=0&posture=0&track='
                service.active_user_id, service.active_user_name = 'fixture', '样例'
                initial_memory = service.memory.snapshot()
                _, encoded = cv2.imencode('.png', IMAGE)
                with patch.object(service.face_expression, 'observe', return_value={'status': 'uncertain'}) as observe:
                    normal = await client.post(vision + 'off', data=encoded.tobytes())
                    self.assertIsNone((await normal.json())['face_expression'])
                    observe.assert_not_called()
                    expression = await client.post(vision + 'expression', data=encoded.tobytes())
                    self.assertEqual(expression.status, 200)
                    self.assertEqual(expression.headers['Cache-Control'], 'no-store')
                    data = await expression.json()
                    self.assertEqual(data['face_expression'], {'status': 'uncertain'})
                    self.assertIsNone(data['face'])
                    self.assertEqual(data['active_user']['user_id'], 'fixture')
                    observe.assert_called_once()
                self.assertEqual(service.memory.snapshot(), initial_memory)
            finally:
                await client.close()


class FaceExpressionEvaluationTests(TestCase):
    def test_report_distinguishes_rejection_from_missing_labels(self):
        with TemporaryDirectory() as tmp:
            dataset = Path(tmp)
            _, encoded = cv2.imencode('.png', IMAGE)
            for label, count in {'happy': 3, 'neutral': 1}.items():
                folder = dataset / label
                folder.mkdir()
                for index in range(count):
                    (folder / f'{index}.png').write_bytes(encoded.tobytes())
            classifier = Mock()
            classifier.observe.side_effect = [
                {'status': 'observed', 'label': 'happy'},
                {'status': 'observed', 'label': 'sad'},
                {'status': 'uncertain'},
                {'status': 'no_face'},
            ]
            report = evaluate(dataset, classifier, Mock())

        self.assertEqual(report['coverage'], .5)
        self.assertEqual(report['accuracy_all'], .25)
        self.assertEqual(report['accuracy_observed'], .5)
        self.assertEqual(report['confusion']['happy'], {'happy': 1, 'sad': 1, 'uncertain': 1})
        self.assertEqual(report['per_label']['happy'], {
            'images': 3, 'observed': 2, 'correct': 1,
            'coverage': 2 / 3, 'accuracy_all': 1 / 3, 'accuracy_observed': .5,
        })
        self.assertEqual(report['per_label']['neutral']['coverage'], 0)
        self.assertEqual(report['per_label']['neutral']['accuracy_all'], 0)
        self.assertIsNone(report['per_label']['neutral']['accuracy_observed'])
        self.assertIsNone(report['per_label']['sad']['coverage'])
        self.assertIsNone(report['per_label']['sad']['accuracy_all'])
        self.assertEqual(report['missing_labels'], ['angry', 'disgust', 'fearful', 'sad', 'surprised'])
