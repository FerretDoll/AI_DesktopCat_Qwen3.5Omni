"""Offline face detection, SFace/LBPH identity, persistence, and head follow.

Persist only normalized embeddings and 100×100 grayscale LBPH templates,
never the original photographs.
"""

import re
import threading
import time
import uuid
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from .database import connect
from .identity_roles import name_key, role_fields

ROOT = Path(__file__).resolve().parents[1]
FACE_SIZE = (100, 100)
CONFIDENCE_THRESHOLD = 85.0
ENROLL_MATCH_THRESHOLD = 78.0
SFACE_THRESHOLD = .363
SFACE_ENROLL_THRESHOLD = .43
SFACE_MARGIN = .07
EMBEDDING_SIZE = 128
SAMPLE_LIMIT = 16
YUNET_THRESHOLD = .8
MIN_FACE_EDGE = 64
MIN_SHARPNESS = 70.0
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
    """Detect all faces, recognize enrolled people simultaneously, and follow primary face."""

    def __init__(self, models_dir=None, db_path=None, *, db_key=None):
        cascade = cv2.data.haarcascades + 'haarcascade_frontalface_alt2.xml'
        self._cascade = cv2.CascadeClassifier(cascade)
        self._yunet = None
        self._sface = None
        self.backend = 'haar+lbph'
        self._load_yunet(models_dir)
        self._clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        self._lock = threading.RLock()
        self._db = None
        self._users = {}
        self._user_summary = ()
        self._label_to_user = {}
        self._recognizers = {}
        self._streaks = {}
        if db_path is not None:
            self._init_db(db_path, db_key)

    def _init_db(self, db_path, db_key):
        self._db = connect(db_path, key=db_key, timeout=10.0)
        with self._db:
            self._db.execute('PRAGMA secure_delete=ON')
            self._db.execute("""
                CREATE TABLE IF NOT EXISTS enrolled_faces (
                    user_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    samples_blob BLOB NOT NULL,
                    sample_count INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    role TEXT NOT NULL DEFAULT 'owner',
                    embeddings_blob BLOB NOT NULL DEFAULT X'',
                    embedding_count INTEGER NOT NULL DEFAULT 0,
                    legacy_sample_count INTEGER NOT NULL DEFAULT -1
                )
            """)
            columns = {row['name'] for row in self._db.execute('PRAGMA table_info(enrolled_faces)')}
            for name, definition in (
                ('role', "TEXT NOT NULL DEFAULT 'owner'"),
                ('embeddings_blob', "BLOB NOT NULL DEFAULT X''"),
                ('embedding_count', 'INTEGER NOT NULL DEFAULT 0'),
                ('legacy_sample_count', 'INTEGER NOT NULL DEFAULT -1'),
            ):
                if name not in columns:
                    self._db.execute(f'ALTER TABLE enrolled_faces ADD COLUMN {name} {definition}')
        self._load_from_db()

    def _load_from_db(self):
        if self._db is None:
            return
        h, w = FACE_SIZE[1], FACE_SIZE[0]
        frame_bytes = h * w
        rows = self._db.execute(
            'SELECT * FROM enrolled_faces ORDER BY created_at, user_id'
        ).fetchall()
        for row in rows:
            blob = bytes(row['samples_blob'])
            count = int(row['sample_count'])
            if count <= 0 or len(blob) != count * frame_bytes:
                continue
            arr = np.frombuffer(blob, dtype=np.uint8).reshape((count, h, w))
            deep = bytes(row['embeddings_blob'])
            n_deep = int(row['embedding_count'])
            embeddings = []
            if 0 < n_deep <= SAMPLE_LIMIT and len(deep) == n_deep * EMBEDDING_SIZE * 4:
                for sample in np.frombuffer(deep, dtype='<f4').reshape(n_deep, EMBEDDING_SIZE):
                    vector = self._unit_vector(sample)
                    if vector is not None:
                        embeddings.append(vector)
            legacy_count = row['legacy_sample_count']
            self._users[row['user_id']] = {
                'name': str(row['name']),
                'role': row['role'],
                'samples': [arr[i].copy() for i in range(count)],
                'embeddings': embeddings,
                'legacy_count': count if legacy_count < 0 else min(count, legacy_count),
            }
        self._retrain()

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def _load_yunet(self, models_dir):
        directories = [Path(models_dir)] if models_dir is not None else (ROOT / '.models', Path.cwd() / '.models')
        seen = set()
        for directory in directories:
            key = directory.resolve()
            if key in seen or not directory.is_dir():
                continue
            seen.add(key)
            matches = sorted(directory.rglob('face_detection_yunet*.onnx'))
            if not matches:
                continue
            try:
                detector = cv2.FaceDetectorYN.create(str(matches[0]), '', (320, 320), YUNET_THRESHOLD)
            except (cv2.error, AttributeError):
                continue
            self._yunet = detector
            self.backend = 'yunet+lbph'
            recognizers = sorted(directory.rglob('face_recognition_sface*.onnx'))
            if recognizers:
                try:
                    self._sface = cv2.FaceRecognizerSF.create(str(recognizers[0]), '')
                except (cv2.error, AttributeError):
                    pass
                else:
                    self.backend = 'yunet+sface'
                    return
            # With no explicit directory, continue looking for a complete pair.

    def _detect_faces(self, bgr):
        height, width = bgr.shape[:2]
        if self._yunet is not None:
            self._yunet.setInputSize((width, height))
            _, faces = self._yunet.detect(bgr)
            return [] if faces is None else list(faces)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        found = self._cascade.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=3, minSize=(24, 24))
        return [(int(x), int(y), int(w), int(h)) for x, y, w, h in found]

    @property
    def has_landmarks(self):
        return self._yunet is not None

    def detect_landmarks(self, image):
        """Return YuNet geometry without touching identity templates or recognition streaks."""
        with self._lock:
            return self._detect_faces(image) if self.has_landmarks else []

    def _largest_face(self, bgr):
        boxes = self._detect_faces(bgr)
        if not boxes:
            return None
        return max(boxes, key=lambda box: max(0, box[2]) * max(0, box[3]))

    def _gray_crop(self, bgr, box):
        height, width = bgr.shape[:2]
        x, y, w, h = (int(v) for v in box[:4])
        x0 = _clamp(x, 0, width - 1)
        y0 = _clamp(y, 0, height - 1)
        x1 = _clamp(x + max(w, 1), x0 + 1, width)
        y1 = _clamp(y + max(h, 1), y0 + 1, height)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
        crop = gray[y0:y1, x0:x1]
        if crop.size == 0:
            return None
        return crop

    @staticmethod
    def _sample_gray(face):
        image = np.asarray(face)
        if image.size == 0:
            return None
        if image.ndim == 3:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        if image.dtype != np.uint8:
            image = np.clip(image, 0, 255).astype(np.uint8)
        if image.shape[:2] != FACE_SIZE:
            image = cv2.resize(image, FACE_SIZE, interpolation=cv2.INTER_LINEAR)
        return image

    def _crop_face(self, bgr, box):
        crop = self._gray_crop(bgr, box)
        if crop is not None:
            with self._lock:
                return self._lbph_sample(self._sample_gray(crop))

    def _lbph_sample(self, raw):
        # Suppress JPEG speckle before local contrast enhancement amplifies it.
        return self._clahe.apply(cv2.GaussianBlur(raw, (3, 3), .8))

    @staticmethod
    def _unit_vector(value):
        vector = np.asarray(value, dtype=np.float32).reshape(-1)
        if vector.size != EMBEDDING_SIZE:
            return None
        norm = np.linalg.norm(vector)
        return vector / norm if np.isfinite(norm) and norm > 0 else None

    def _feature(self, image, detection):
        if self._sface is None or len(detection) < 15:
            return None
        try:
            aligned = self._sface.alignCrop(image, np.asarray(detection, dtype=np.float32))
            return self._unit_vector(self._sface.feature(aligned))
        except cv2.error:
            return None

    def _fresh_user_id(self):
        # Restart-unique, and without a 5-digit run: memory audit treats that as a phone number.
        while True:
            user_id = f'u_{uuid.uuid4().hex[:8]}'
            if not re.search(r'\d{5,}', user_id):
                return user_id

    def _add_user(self, name, samples, user_id=None, *, role=None, allow_update=True, embeddings=None):
        with self._lock:
            name = str(name).strip()
            if not name:
                raise ValueError('称呼不能为空')
            # Updating a profile is harder to undo than recognizing a frame.
            features = embeddings if embeddings is not None else [None] * len(samples)
            processed = [self._lbph_sample(sample) for sample in samples]
            predictions = (self._match_face(raw, ready, feature, enroll=True)
                           for raw, ready, feature in zip(samples, processed, features))
            matches = Counter(uid for uid, _, _, _ in predictions if uid)
            matched_id = next((uid for uid, count in matches.most_common(1) if count > len(samples) / 2), None)
            named = next((uid for uid, user in self._users.items()
                          if name_key(user['name']) == name_key(name)), None)
            if not allow_update and (matched_id or named):
                return {'ok': False, 'updated': False}
            if matched_id and named and matched_id != named:
                raise ValueError('该称呼已属于另一张人脸，请换个称呼')
            user_id = matched_id or named or user_id
            if role is None:
                role = self._users.get(user_id, {}).get('role')
                if role is None:
                    role = 'family' if any(u['role'] == 'owner' for u in self._users.values()) else 'owner'
            fields = role_fields(role)
            if user_id is None or not str(user_id).strip():
                user_id = self._fresh_user_id()
            else:
                user_id = str(user_id).strip()
            previous = self._users.get(user_id)
            normalized = (previous['samples'] if previous else []) + processed
            dropped = max(0, len(normalized) - SAMPLE_LIMIT)
            normalized = normalized[dropped:]
            legacy_count = max(0, (previous['legacy_count'] if previous else 0) - dropped)
            vectors = ((previous['embeddings'] if previous else []) +
                       [feature for feature in features if feature is not None])[-SAMPLE_LIMIT:]
            if self._db is not None:
                blob = np.stack(normalized, axis=0).tobytes()
                deep = np.asarray(vectors, dtype='<f4').tobytes()
                with self._db:
                    self._db.execute(
                        'INSERT INTO enrolled_faces(user_id, name, samples_blob, sample_count, created_at, role, '
                        'embeddings_blob, embedding_count, legacy_sample_count) VALUES(?,?,?,?,?,?,?,?,?) '
                        'ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, role=excluded.role, '
                        'samples_blob=excluded.samples_blob, sample_count=excluded.sample_count, '
                        'embeddings_blob=excluded.embeddings_blob, embedding_count=excluded.embedding_count, '
                        'legacy_sample_count=excluded.legacy_sample_count',
                        (user_id, name, blob, len(normalized), time.time(), role, deep, len(vectors), legacy_count),
                    )
            self._users[user_id] = {'name': name, 'samples': normalized, 'role': role,
                                    'embeddings': vectors, 'legacy_count': legacy_count}
            self._retrain()
            self._streaks.clear()
            return {
                'ok': True,
                'user_id': user_id,
                'name': name,
                'samples': len(normalized),
                'accepted_samples': len(processed),
                'embedding_count': len(vectors),
                'backend': self.backend,
                'updated': previous is not None,
                'matched_by': 'biometric' if matched_id else 'name' if named else None,
                **fields,
            }

    def _retrain(self):
        self._publish_user_summary()
        self._label_to_user = dict(enumerate(self._users, start=1))
        self._recognizers.clear()
        # Old databases already hold globally equalized crops. Use their matching
        # preprocessing only for those samples so an upgrade needs no recapture.
        for mode in ('clahe', 'legacy'):
            faces, labels = [], []
            for label, uid in self._label_to_user.items():
                row = self._users[uid]
                end = row['legacy_count']
                samples = row['samples'][:end] if mode == 'legacy' else row['samples'][end:]
                faces.extend(samples)
                labels.extend([label] * len(samples))
            if faces:
                model = cv2.face.LBPHFaceRecognizer_create(radius=1, neighbors=8, grid_x=8, grid_y=8)
                model.train(faces, np.asarray(labels, dtype=np.int32))
                self._recognizers[mode] = model

    def enroll(self, name: str, jpeg_frames: list[bytes], user_id: str | None = None, *, role=None) -> dict:
        with self._lock:
            candidates = []
            for payload in jpeg_frames:
                image = _decode_jpeg(payload)
                if image is None:
                    continue
                detection = self._largest_face(image)
                if detection is None:
                    continue
                crop = self._gray_crop(image, detection)
                if crop is not None:
                    sharpness = float(cv2.Laplacian(crop, cv2.CV_32F).var())
                    candidates.append((sharpness, min(crop.shape), self._sample_gray(crop), image, detection))
            if not candidates:
                raise ValueError('画面中未检测到清晰人脸，请正对镜头后重试')
            chosen = [row for row in candidates if row[0] >= MIN_SHARPNESS and row[1] >= MIN_FACE_EDGE]
            if not chosen:
                chosen = [max(candidates, key=lambda row: row[:2])]
            features = [self._feature(image, detection) for _, _, _, image, detection in chosen]
            return self._add_user(name, [row[2] for row in chosen], user_id, role=role, embeddings=features)

    enroll_jpegs = enroll

    def enroll_arrays(self, name: str, gray_faces: list[np.ndarray], user_id: str | None = None,
                      *, role=None, allow_update=True) -> dict:
        samples = []
        for face in gray_faces:
            prepared = self._sample_gray(face)
            if prepared is not None:
                samples.append(prepared)
        if not samples:
            raise ValueError('画面中未检测到清晰人脸，请正对镜头后重试')
        return self._add_user(name, samples, user_id, role=role, allow_update=allow_update)

    def _deep_match(self, feature, threshold):
        scores = []
        for uid, user in self._users.items():
            vectors = user['embeddings']
            if not vectors:
                continue
            gallery = np.asarray(vectors)
            center = self._unit_vector(gallery.mean(axis=0))
            peak = float(np.max(gallery @ feature))
            score = .7 * peak + .3 * float(center @ feature) if center is not None else peak
            scores.append((score, uid))
        if not scores:
            return '', None
        scores.sort(reverse=True)
        score, uid = scores[0]
        separated = len(scores) == 1 or score - scores[1][0] >= SFACE_MARGIN
        return (uid if score >= threshold and separated else ''), score

    def _match_face(self, raw, clahe, feature, *, enroll=False):
        deep_score = None
        if feature is not None:
            uid, deep_score = self._deep_match(feature, SFACE_ENROLL_THRESHOLD if enroll else SFACE_THRESHOLD)
            if uid or (deep_score is not None and deep_score >= SFACE_THRESHOLD):
                # Do not circumvent a low-margin deep match with an LBPH result.
                return uid, self._users[uid]['name'] if uid else '新朋友', deep_score, 'cosine'

        threshold = ENROLL_MATCH_THRESHOLD if enroll else CONFIDENCE_THRESHOLD
        closest, winner = None, ''
        for mode, model in self._recognizers.items():
            label, distance = model.predict(clahe if mode == 'clahe' else cv2.equalizeHist(raw))
            uid = self._label_to_user.get(int(label))
            # Keep legacy profiles usable, but never re-identify a rejected deep
            # profile with weaker LBPH while the deep model is available.
            if not uid or (self._sface is not None and self._users[uid]['embeddings']):
                continue
            if closest is None or distance < closest:
                closest, winner = float(distance), uid if distance < threshold else ''
        if not winner and deep_score is not None:
            return '', '新朋友', deep_score, 'cosine'
        return winner, self._users[winner]['name'] if winner else '新朋友', closest, 'lbph'

    def _empty(self):
        self._streaks.clear()
        return {
            'detected': False,
            'backend': self.backend,
            'box': None,
            'center': None,
            'user_id': '',
            'name': '新朋友',
            'confidence': None,
            'match_metric': None,
            'confirmed': False,
            'angles': None,
            'faces': [],
            **role_fields(),
        }

    def detect_and_track(self, jpeg_bytes: bytes, *, current_angles=(90, 90), enable_follow=True) -> dict:
        return self.detect_bgr(_decode_jpeg(jpeg_bytes), current_angles=current_angles, enable_follow=enable_follow)

    def detect_bgr(self, image, *, current_angles=(90, 90), enable_follow=True) -> dict:
        with self._lock:
            if image is None:
                return self._empty()
            boxes = self._detect_faces(image)
            if not boxes:
                fallback = self._largest_face(image)
                if fallback is not None:
                    boxes = [fallback]
            if not boxes:
                return self._empty()
            boxes = sorted(boxes, key=lambda b: max(0, b[2]) * max(0, b[3]), reverse=True)
            height, width = image.shape[:2]
            raw_faces = []
            seen_ids = set()
            for detection in boxes:
                x, y, w, h = (int(v) for v in detection[:4])
                x0 = _clamp(x, 0, max(width - 1, 0))
                y0 = _clamp(y, 0, max(height - 1, 0))
                bw = _clamp(w, 1, width - x0)
                bh = _clamp(h, 1, height - y0)
                crop = self._gray_crop(image, (x0, y0, bw, bh))
                if crop is None:
                    continue
                raw = self._sample_gray(crop)
                norm = [x0 / width, y0 / height, bw / width, bh / height]
                center = [norm[0] + norm[2] / 2, norm[1] + norm[3] / 2]
                user_id, name, confidence, metric = self._match_face(
                    raw, self._lbph_sample(raw), self._feature(image, detection))
                if user_id:
                    seen_ids.add(user_id)
                raw_faces.append({
                    'box': norm,
                    'center': center,
                    'user_id': user_id,
                    'name': name,
                    'confidence': confidence,
                    'match_metric': metric,
                    **role_fields(self._users.get(user_id, {}).get('role', 'guest')),
                })
            if not raw_faces:
                return self._empty()
            next_streaks = {uid: self._streaks.get(uid, 0) + 1 for uid in seen_ids}
            self._streaks = next_streaks
            faces = [
                {**item, 'confirmed': bool(item['user_id'] and self._streaks.get(item['user_id'], 0) >= 2)}
                for item in raw_faces
            ]
            primary = faces[0]
            angles = None
            if enable_follow:
                target_yaw, target_pitch = _follow_target(primary['center'][0], primary['center'][1])
                old_yaw, old_pitch = current_angles
                angles = {
                    'yaw': _smooth(old_yaw, target_yaw),
                    'pitch': _smooth(old_pitch, target_pitch),
                }
            return {
                'detected': True,
                'backend': self.backend,
                'box': primary['box'],
                'center': primary['center'],
                'user_id': primary['user_id'],
                'name': primary['name'],
                'confidence': primary['confidence'],
                'match_metric': primary['match_metric'],
                'confirmed': primary['confirmed'],
                'angles': angles,
                'faces': faces,
                **role_fields(primary['role']),
            }

    def list_users(self) -> list[dict]:
        return [row.copy() for row in self._user_summary]

    def _publish_user_summary(self):
        # Publish a fresh metadata snapshot under the writer lock. Status
        # polling never waits for the detector/recognizer or exposes samples.
        self._user_summary = tuple(
            {'user_id': user_id, 'name': user['name'], 'samples': len(user['samples']),
             'embedding_count': len(user['embeddings']), **role_fields(user['role'])}
            for user_id, user in self._users.items()
        )

    def rename_user(self, name, *, user_id, required_role=None):
        with self._lock:
            user = self._users.get(user_id)
            if user is None or (required_role and user['role'] != required_role):
                return {'ok': False, 'updated': 0}
            if user['name'] == name:
                return {'ok': True, 'updated': 0}
            if not required_role and any(uid != user_id and name_key(other['name']) == name_key(name)
                   for uid, other in self._users.items()):
                raise ValueError('该称呼已属于另一张人脸，请换个称呼')
            if self._db is not None:
                with self._db:
                    self._db.execute('UPDATE enrolled_faces SET name=? WHERE user_id=?', (name, user_id))
            user['name'] = name
            self._publish_user_summary()
            return {'ok': True, 'updated': 1}

    def rename_owner(self, name, *, user_id):
        return self.rename_user(name, user_id=user_id, required_role='owner')

    def delete_user(self, user_id=None) -> dict:
        return self.delete_users(None if user_id is None else [user_id])

    def delete_users(self, user_ids) -> dict:
        with self._lock:
            ids = list(self._users) if user_ids is None else list(dict.fromkeys(user_ids))
            if any(uid not in self._users for uid in ids):
                return {'ok': False, 'removed': 0}
            if self._db is not None:
                with self._db:
                    self._db.executemany('DELETE FROM enrolled_faces WHERE user_id=?', [(uid,) for uid in ids])
            for uid in ids:
                del self._users[uid]
            self._streaks.clear()
            self._retrain()
            return {'ok': True, 'removed': len(ids)}

    def update_roles(self, user_ids, role) -> dict:
        role_fields(role)
        ids = list(dict.fromkeys(user_ids))
        with self._lock:
            if any(uid not in self._users for uid in ids):
                return {'ok': False, 'updated': 0}
            if self._db is not None:
                with self._db:
                    self._db.executemany('UPDATE enrolled_faces SET role=? WHERE user_id=?', [(role, uid) for uid in ids])
            for uid in ids:
                self._users[uid]['role'] = role
            self._publish_user_summary()
            return {'ok': True, 'updated': len(ids)}
