"""Offline face detection, LBPH identity, and smoothed head follow.

Training crops stay in memory as 100×100 equalized gray matrices. Raw
photographs are never written to disk.
"""

import re
import uuid
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
FACE_SIZE = (100, 100)
CONFIDENCE_THRESHOLD = 85.0
YAW_LIMIT = (50, 130)
PITCH_LIMIT = (70, 96)


def _decode_jpeg(payload):
    if not payload:
        return None
    buffer = np.frombuffer(payload, dtype=np.uint8)
    if buffer.size == 0:
        return None
    return cv2.imdecode(buffer, cv2.IMREAD_COLOR)


def _clamp(value, low, high):
    return max(low, min(high, value))


def _follow_target(cx, cy):
    # twin.js: pitch > 90 tilts head UP (max 96), pitch < 90 tilts head DOWN (min 70).
    # In image coords cy=0 is top (user moved UP -> look UP), cy=1 is bottom (look DOWN).
    yaw = int(round(90 - 80 * (cx - 0.5)))
    pitch = int(round(90 - 26 * (cy - 0.5)))
    return _clamp(yaw, *YAW_LIMIT), _clamp(pitch, *PITCH_LIMIT)


def _smooth(old, target):
    return int(round(0.65 * old + 0.35 * target))


class FaceIdentityEngine:
    """Detect a primary face, recognize an enrolled person, and follow it."""

    def __init__(self, models_dir=None):
        cascade = cv2.data.haarcascades + 'haarcascade_frontalface_alt2.xml'
        self._cascade = cv2.CascadeClassifier(cascade)
        self._yunet = None
        self.backend = 'haar+lbph'
        self._load_yunet(models_dir)
        self._recognizer = cv2.face.LBPHFaceRecognizer_create(
            radius=1, neighbors=8, grid_x=8, grid_y=8)
        self._users = {}
        self._label_to_user = {}
        self._trained = False
        self._streak_id = None
        self._streak = 0

    def _load_yunet(self, models_dir):
        directories = []
        if models_dir:
            directories.append(Path(models_dir))
        directories.extend((ROOT / '.models', Path.cwd() / '.models'))
        seen = set()
        for directory in directories:
            key = str(directory.resolve()) if directory.exists() else str(directory)
            if key in seen or not directory.is_dir():
                continue
            seen.add(key)
            matches = sorted(directory.rglob('face_detection_yunet*.onnx'))
            if not matches:
                continue
            try:
                self._yunet = cv2.FaceDetectorYN.create(str(matches[0]), '', (320, 320))
            except cv2.error:
                self._yunet = None
                continue
            self.backend = 'yunet+sface'
            return

    def _detect_faces(self, bgr):
        height, width = bgr.shape[:2]
        if self._yunet is not None:
            self._yunet.setInputSize((width, height))
            _, faces = self._yunet.detect(bgr)
            boxes = []
            if faces is not None:
                for face in faces:
                    boxes.append((int(face[0]), int(face[1]), int(face[2]), int(face[3])))
            return boxes
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        found = self._cascade.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=3, minSize=(24, 24))
        return [(int(x), int(y), int(w), int(h)) for x, y, w, h in found]

    def _largest_face(self, bgr):
        boxes = self._detect_faces(bgr)
        if not boxes:
            return None
        return max(boxes, key=lambda box: max(0, box[2]) * max(0, box[3]))

    def _crop_face(self, bgr, box):
        height, width = bgr.shape[:2]
        x, y, w, h = (int(v) for v in box)
        x0 = _clamp(x, 0, width - 1)
        y0 = _clamp(y, 0, height - 1)
        x1 = _clamp(x + max(w, 1), x0 + 1, width)
        y1 = _clamp(y + max(h, 1), y0 + 1, height)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
        crop = gray[y0:y1, x0:x1]
        if crop.size == 0:
            return None
        resized = cv2.resize(crop, FACE_SIZE, interpolation=cv2.INTER_LINEAR)
        return cv2.equalizeHist(resized)

    def _prepare_array(self, face):
        image = np.asarray(face)
        if image.size == 0:
            return None
        if image.ndim == 3:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        if image.dtype != np.uint8:
            image = np.clip(image, 0, 255).astype(np.uint8)
        if image.shape[:2] != FACE_SIZE:
            image = cv2.resize(image, FACE_SIZE, interpolation=cv2.INTER_LINEAR)
        return cv2.equalizeHist(image)

    def _fresh_user_id(self):
        # Restart-unique, and without a 5-digit run: memory audit treats that as a phone number.
        while True:
            user_id = f'u_{uuid.uuid4().hex[:8]}'
            if not re.search(r'\d{5,}', user_id):
                return user_id

    def _add_user(self, name, samples, user_id=None):
        if user_id is None or not str(user_id).strip():
            user_id = self._fresh_user_id()
        else:
            user_id = str(user_id).strip()
        if user_id in self._users:
            raise ValueError('该用户已录入')
        self._users[user_id] = {'name': str(name), 'samples': samples}
        self._retrain()
        return {
            'ok': True,
            'user_id': user_id,
            'name': str(name),
            'samples': len(samples),
            'backend': self.backend,
        }

    def _retrain(self):
        self._recognizer = cv2.face.LBPHFaceRecognizer_create(
            radius=1, neighbors=8, grid_x=8, grid_y=8)
        self._label_to_user = {}
        faces = []
        labels = []
        for index, (user_id, user) in enumerate(self._users.items(), start=1):
            self._label_to_user[index] = user_id
            for sample in user['samples']:
                faces.append(sample)
                labels.append(index)
        if not faces:
            self._trained = False
            return
        self._recognizer.train(faces, np.asarray(labels, dtype=np.int32))
        self._trained = True

    def enroll(self, name: str, jpeg_frames: list[bytes], user_id: str | None = None) -> dict:
        samples = []
        for payload in jpeg_frames:
            image = _decode_jpeg(payload)
            if image is None:
                continue
            box = self._largest_face(image)
            if box is None:
                continue
            face = self._crop_face(image, box)
            if face is not None:
                samples.append(face)
        if not samples:
            raise ValueError('画面中未检测到清晰人脸，请正对镜头后重试')
        return self._add_user(name, samples, user_id)

    def enroll_arrays(self, name: str, gray_faces: list[np.ndarray], user_id: str | None = None) -> dict:
        samples = []
        for face in gray_faces:
            prepared = self._prepare_array(face)
            if prepared is not None:
                samples.append(prepared)
        if not samples:
            raise ValueError('画面中未检测到清晰人脸，请正对镜头后重试')
        return self._add_user(name, samples, user_id)

    def _identify(self, face):
        if not self._trained:
            self._streak_id = None
            self._streak = 0
            return '', '新朋友', None, False
        label, confidence = self._recognizer.predict(face)
        confidence = float(confidence)
        user_id = self._label_to_user.get(int(label), '')
        user = self._users.get(user_id)
        if user is not None and confidence < CONFIDENCE_THRESHOLD:
            if self._streak_id == user_id:
                self._streak += 1
            else:
                self._streak_id = user_id
                self._streak = 1
            return user_id, user['name'], confidence, self._streak >= 2
        self._streak_id = None
        self._streak = 0
        return '', '新朋友', confidence, False

    def _empty(self):
        self._streak_id = None
        self._streak = 0
        return {
            'detected': False,
            'backend': self.backend,
            'box': None,
            'center': None,
            'user_id': '',
            'name': '新朋友',
            'confidence': None,
            'confirmed': False,
            'angles': None,
        }

    def detect_and_track(self, jpeg_bytes: bytes, *, current_angles=(90, 90), enable_follow=True) -> dict:
        image = _decode_jpeg(jpeg_bytes)
        if image is None:
            return self._empty()
        box = self._largest_face(image)
        if box is None:
            return self._empty()
        height, width = image.shape[:2]
        x, y, w, h = (int(v) for v in box)
        x0 = _clamp(x, 0, max(width - 1, 0))
        y0 = _clamp(y, 0, max(height - 1, 0))
        bw = _clamp(w, 1, width - x0)
        bh = _clamp(h, 1, height - y0)
        norm = [x0 / width, y0 / height, bw / width, bh / height]
        center = [norm[0] + norm[2] / 2, norm[1] + norm[3] / 2]
        face = self._crop_face(image, (x0, y0, bw, bh))
        if face is None:
            return self._empty()
        user_id, name, confidence, confirmed = self._identify(face)
        angles = None
        if enable_follow:
            target_yaw, target_pitch = _follow_target(center[0], center[1])
            old_yaw, old_pitch = current_angles
            angles = {
                'yaw': _smooth(old_yaw, target_yaw),
                'pitch': _smooth(old_pitch, target_pitch),
            }
        return {
            'detected': True,
            'backend': self.backend,
            'box': norm,
            'center': center,
            'user_id': user_id,
            'name': name,
            'confidence': confidence,
            'confirmed': confirmed,
            'angles': angles,
        }

    def list_users(self) -> list[dict]:
        return [
            {'user_id': user_id, 'name': user['name'], 'samples': len(user['samples'])}
            for user_id, user in self._users.items()
        ]

    def delete_user(self, user_id=None) -> dict:
        if user_id is None:
            removed = len(self._users)
            self._users.clear()
        elif user_id not in self._users:
            return {'ok': False, 'removed': 0}
        else:
            del self._users[user_id]
            removed = 1
        self._streak_id = None
        self._streak = 0
        self._retrain()
        return {'ok': True, 'removed': removed}
