"""Optional, read-only facial expression classification on the local CPU."""

from pathlib import Path

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
MODEL_NAME = 'facial_expression_recognition_mobilefacenet_2022july.onnx'
LANDMARKS = np.array([
    [38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
    [41.5493, 92.3655], [70.7299, 92.2041],
], dtype=np.float32)
LABELS = ('angry', 'disgust', 'fearful', 'happy', 'neutral', 'sad', 'surprised')


class FaceExpression:
    def __init__(self, model_path=None):
        self.path = Path(model_path) if model_path is not None else ROOT / '.models' / MODEL_NAME
        self.net = None
        self.failed = False

    @property
    def available(self):
        return not self.failed and self.path.is_file()

    def _scores(self, face):
        if self.net is None:
            net = cv2.dnn.readNet(str(self.path))
            net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
            net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
            self.net = net
        blob = cv2.dnn.blobFromImage(face, scalefactor=1 / 127.5, mean=(127.5,) * 3, swapRB=True)
        self.net.setInput(blob, 'data')
        return self.net.forward('label').reshape(-1)

    def observe(self, image, detector):
        if not self.available:
            return {'status': 'model_error' if self.failed else 'model_missing'}
        if not detector.has_landmarks:
            return {'status': 'detector_missing'}
        if image is None:
            return {'status': 'no_face'}
        try:
            boxes = detector.detect_landmarks(image)
        except cv2.error:
            return {'status': 'detector_error'}
        if not boxes:
            return {'status': 'no_face'}
        if len(boxes) > 1:
            return {'status': 'multiple_faces'}
        detection = np.asarray(boxes[0], dtype=np.float32)
        if detection.shape != (15,) or not np.isfinite(detection).all() or min(detection[2:4]) < 76:
            return {'status': 'poor_quality'}
        src = detection[4:14].reshape(5, 2)
        height, width = image.shape[:2]
        if (src < 0).any() or (src[:, 0] >= width).any() or (src[:, 1] >= height).any():
            return {'status': 'poor_quality'}
        transform, inliers = cv2.estimateAffinePartial2D(src, LANDMARKS, ransacReprojThreshold=8)
        if transform is None or np.count_nonzero(inliers) < 4:
            return {'status': 'poor_quality'}
        face = cv2.warpAffine(image, transform, (112, 112))
        gray = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
        if not 43 <= gray.mean() <= 225 or cv2.Laplacian(gray, cv2.CV_32F).var() < 45:
            return {'status': 'poor_quality'}
        try:
            scores = np.asarray(self._scores(face), dtype=np.float64)
        except cv2.error:
            self.failed = True
            self.net = None
            return {'status': 'model_error'}
        if scores.shape != (len(LABELS),) or not np.isfinite(scores).all():
            return {'status': 'uncertain'}
        if (scores < 0).any() or not np.isclose(scores.sum(), 1, atol=1e-4):
            scores = np.exp(scores - scores.max())
            scores /= scores.sum()
        second, best = np.argsort(scores)[-2:]
        if scores[best] < .65 or scores[best] - scores[second] < .25:
            return {'status': 'uncertain'}
        return {'status': 'observed', 'label': LABELS[best]}
