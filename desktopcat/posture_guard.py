"""Offline viewing-distance and posture guard.

Face width, eye-line tilt, and head height are measured with the built-in
Haar cascades. Geometry checks are separate so tests can drive them directly.
"""

import math
import time

import cv2
import numpy as np

ALERTS = ('too_close', 'head_tilt', 'slouch')
MESSAGES = {
    'good': '坐姿端正，继续保持',
    'too_close': '离屏幕太近了，请稍微后退一点',
    'head_tilt': '头有点歪了，请把头摆正',
    'slouch': '请坐直，不要趴在桌上',
    'absent': '没有看到你，请回到镜头前',
}


def _decode_jpeg(payload):
    if not payload:
        return None
    buffer = np.frombuffer(payload, dtype=np.uint8)
    if buffer.size == 0:
        return None
    return cv2.imdecode(buffer, cv2.IMREAD_COLOR)


class PostureGuardEngine:
    """Debounced too-close, head-tilt, and slouch alerts."""

    def __init__(self, too_close_ratio=0.34, tilt_deg_threshold=14.0,
                 slouch_y_threshold=0.72, confirm_frames=3, alert_cooldown_s=8.0):
        root = cv2.data.haarcascades
        self._face = cv2.CascadeClassifier(root + 'haarcascade_frontalface_alt2.xml')
        self._eyes = cv2.CascadeClassifier(root + 'haarcascade_eye.xml')
        self.too_close_ratio = float(too_close_ratio)
        self.tilt_deg_threshold = float(tilt_deg_threshold)
        self.slouch_y_threshold = float(slouch_y_threshold)
        self.confirm_frames = int(confirm_frames)
        self.alert_cooldown_s = float(alert_cooldown_s)
        self.reset()

    def reset(self) -> None:
        self._pending = None
        self._pending_count = 0
        self._last_alert_at = None
        self._focus_since = None

    def calibrate(self, face_width_ratio: float) -> dict:
        baseline = float(face_width_ratio)
        tuned = min(0.55, max(0.24, baseline * 1.32))
        self.too_close_ratio = tuned
        return {'ok': True, 'too_close_ratio': tuned, 'baseline': baseline}

    def _classify(self, width, tilt, center_y, has_eyes):
        if width > self.too_close_ratio:
            return 'too_close'
        if has_eyes and tilt > self.tilt_deg_threshold:
            return 'head_tilt'
        if center_y > self.slouch_y_threshold:
            return 'slouch'
        return 'good'

    def _eye_pair(self, eyes):
        if not eyes or len(eyes) < 2:
            return [], 0.0
        points = sorted((float(p[0]), float(p[1])) for p in eyes)
        left, right = points[0], points[-1]
        dx = right[0] - left[0]
        dy = right[1] - left[1]
        tilt = abs(math.degrees(math.atan2(dy, dx))) if dx or dy else 0.0
        return [[left[0], left[1]], [right[0], right[1]]], tilt

    def analyze_geometry(self, face_box, eyes=None, now=None) -> dict:
        if now is None:
            now = time.time()
        now = float(now)
        if not face_box or len(face_box) < 4 or face_box[2] <= 0 or face_box[3] <= 0:
            self._pending = None
            self._pending_count = 0
            self._focus_since = None
            return self._result(False, 'absent', False, None, [], 0.0, 0.0, 0.0, 0.0)

        x, y, w, h = (float(v) for v in face_box[:4])
        width = w
        center_y = y + h / 2
        eye_centers, tilt = self._eye_pair(eyes)
        raw = self._classify(width, tilt, center_y, len(eye_centers) == 2)
        if raw in ALERTS:
            if self._pending == raw:
                self._pending_count += 1
            else:
                self._pending = raw
                self._pending_count = 1
            status = raw if self._pending_count >= self.confirm_frames else 'good'
        else:
            self._pending = None
            self._pending_count = 0
            status = 'good'

        if raw == 'good':
            if self._focus_since is None:
                self._focus_since = now
            focus = max(0.0, now - self._focus_since)
        else:
            self._focus_since = None
            focus = 0.0

        alert = False
        if status in ALERTS:
            cooled = (
                self._last_alert_at is None
                or now - self._last_alert_at >= self.alert_cooldown_s
            )
            if cooled:
                alert = True
                self._last_alert_at = now
        return self._result(
            True, status, alert, [x, y, w, h], eye_centers, width, tilt, center_y, focus)

    def _result(self, detected, status, alert, face_box, eye_centers,
                width, tilt, center_y, focus):
        return {
            'detected': detected,
            'status': status,
            'alert_triggered': alert,
            'message': MESSAGES[status],
            'metrics': {
                'face_width_ratio': float(width),
                'tilt_deg': float(tilt),
                'center_y': float(center_y),
                'focus_seconds': float(focus),
            },
            'face_box': face_box,
            'eye_centers': eye_centers,
        }

    def _detect(self, bgr):
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        height, width = gray.shape[:2]
        faces = self._face.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=3, minSize=(24, 24))
        if len(faces) == 0:
            return None, None
        x, y, fw, fh = max(faces, key=lambda rect: int(rect[2]) * int(rect[3]))
        x, y, fw, fh = int(x), int(y), int(fw), int(fh)
        roi = gray[y:y + fh, x:x + fw]
        found = self._eyes.detectMultiScale(
            roi, scaleFactor=1.1, minNeighbors=3, minSize=(8, 8))
        ranked = sorted(found, key=lambda rect: int(rect[2]) * int(rect[3]), reverse=True)[:2]
        centers = []
        for ex, ey, ew, eh in ranked:
            centers.append([(x + float(ex) + float(ew) / 2) / width,
                            (y + float(ey) + float(eh) / 2) / height])
        face_box = [x / width, y / height, fw / width, fh / height]
        return face_box, centers or None

    def analyze_jpeg(self, jpeg_bytes: bytes, now=None) -> dict:
        return self.analyze_bgr(_decode_jpeg(jpeg_bytes), now=now)

    def analyze_bgr(self, image, now=None) -> dict:
        if image is None:
            return self.analyze_geometry(None, now=now)
        face_box, eyes = self._detect(image)
        return self.analyze_geometry(face_box, eyes, now=now)
