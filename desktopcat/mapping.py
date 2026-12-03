"""Calibrated camera localization and mapping of coplanar ArUco landmarks."""

import math
from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np

from .aruco_persona import ArucoPersonaEngine


ORIGIN = 30
LANDMARKS = tuple(range(ORIGIN, 38))
TAG_M = .060
BOARD = (8, 6)
SQUARE_M = .020
MIN_VIEWS = 8
MAX_VIEWS = 20
MAP_LIMIT = 3.0
MAX_REPROJECTION_PX = 3.0
_BOARD_POINTS = np.zeros((BOARD[0] * BOARD[1], 3), dtype=np.float32)
_BOARD_POINTS[:, :2] = np.mgrid[:BOARD[0], :BOARD[1]].T.reshape(-1, 2) * SQUARE_M
_TAG_CORNERS = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]], dtype=np.float64) * (TAG_M / 2)


def _points(landmark):
    x, y, yaw = landmark
    cosine, sine = math.cos(yaw), math.sin(yaw)
    xy = _TAG_CORNERS @ np.array([[cosine, sine], [-sine, cosine]]) + [x, y]
    return np.column_stack([xy, np.zeros(len(xy))])


def _rms(errors):
    return float(np.sqrt(np.mean(np.sum(errors**2, axis=-1))))


@dataclass
class Calibration:
    source: str
    size: tuple
    matrix: np.ndarray
    distortion: np.ndarray
    error_px: float

    def as_dict(self):
        return dict(source=self.source, size=list(self.size), matrix=self.matrix.tolist(),
                    distortion=self.distortion.tolist(), error_px=self.error_px)

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or set(data) != {'source', 'size', 'matrix', 'distortion', 'error_px'}:
            raise ValueError('标定数据格式无效')
        size, source = data['size'], data['source']
        if (source not in ('laptop', 'robot') or not isinstance(size, list) or len(size) != 2
                or any(type(value) is not int or not 240 <= value <= 1920 for value in size)):
            raise ValueError('标定相机或分辨率无效')
        try:
            matrix = np.asarray(data['matrix'], dtype=np.float64)
            distortion = np.asarray(data['distortion'], dtype=np.float64)
            error = float(data['error_px'])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError('标定数值无效') from exc
        if (matrix.shape != (3, 3) or distortion.shape != (5,) or not np.isfinite(matrix).all()
                or not np.isfinite(distortion).all() or not 0 <= error <= 1.5):
            raise ValueError('标定误差过大或标定矩阵无效')
        fx, fy = matrix[0, 0], matrix[1, 1]
        w, h = size
        if (not .4 * w <= fx <= 4 * w or not .4 * h <= fy <= 5 * h or not .75 <= fx / fy <= 1.35
                or not .15 * w <= matrix[0, 2] <= .85 * w or not .15 * h <= matrix[1, 2] <= .85 * h
                or not np.allclose(matrix[2], [0, 0, 1]) or matrix[1, 0] != 0 or matrix[0, 1] != 0
                or np.any(np.abs(distortion) > 4)):
            raise ValueError('相机标定不稳定，请增加有角度的棋盘照片')
        return cls(source, tuple(size), matrix, distortion, error)


class PlaneMap:
    def __init__(self):
        self.calibration = None
        self._sample_camera = None
        self._views = []
        self._detector = ArucoPersonaEngine(refine_corners=True)
        self.clear_map()

    def clear_map(self):
        self.landmarks = {}
        self._pending = {}
        self.pose = None
        self.trail = deque(maxlen=160)
        self._gap = True

    def clear_calibration(self):
        self._sample_camera = None
        self._views.clear()
        self.calibration = None
        self.clear_map()

    def snapshot(self, status, *, visible=()):
        return dict(status=status, samples=len(self._views), minimum=MIN_VIEWS, maximum=MAX_VIEWS,
                    calibration=None if not self.calibration else dict(source=self.calibration.source,
                    size=list(self.calibration.size), error_px=round(self.calibration.error_px, 3)),
                    landmarks=[dict(id=marker, x=round(x, 4), y=round(y, 4))
                               for marker, (x, y, _) in sorted(self.landmarks.items())],
                    pose=self.pose, trail=list(self.trail), visible=list(visible))

    def sample(self, image, source):
        if self.calibration:
            raise ValueError('请先重设相机标定，再采样')
        h, w = image.shape[:2]
        camera = source, (w, h)
        if self._sample_camera is not None and camera != self._sample_camera:
            return self.snapshot('different_camera')
        if len(self._views) >= MAX_VIEWS:
            return self.snapshot('sample_limit')
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        found, points = cv2.findChessboardCornersSB(gray, BOARD, flags=cv2.CALIB_CB_NORMALIZE_IMAGE)
        if not found:
            return self.snapshot('no_board')
        points = points.reshape(-1, 2)
        corners = points[[0, BOARD[0] - 1, -1, -BOARD[0]]]
        if cv2.contourArea(corners) < .03 * w * h:
            return self.snapshot('small_board')
        rel = corners / [w, h]
        if np.any((rel < .02) | (rel > .98)):
            return self.snapshot('board_clipped')
        edges = np.linalg.norm(np.roll(rel, -1, axis=0) - rel, axis=1)
        metric = np.hstack([rel.mean(axis=0), edges, rel[1] - rel[0]])
        if any(np.linalg.norm(metric - previous) < .09 for previous, _ in self._views):
            return self.snapshot('duplicate_view')
        self._sample_camera = camera
        self._views.append((metric, points))
        return self.snapshot('sampled')

    def discard_sample(self):
        if self._views and not self.calibration:
            self._views.pop()
            if not self._views:
                self._sample_camera = None
        return self.snapshot('idle')

    def calibrate(self):
        if not self._sample_camera or len(self._views) < MIN_VIEWS:
            raise ValueError(f'至少采集 {MIN_VIEWS} 个不同角度的棋盘画面')
        source, size = self._sample_camera
        try:
            rms, matrix, distortion, _, _ = cv2.calibrateCamera([_BOARD_POINTS] * len(self._views),
                [points for _, points in self._views], size, None, None, flags=cv2.CALIB_FIX_K3)
        except cv2.error as exc:
            raise ValueError('这组棋盘画面无法标定，请换几个角度重试') from exc
        self.calibration = Calibration.from_dict(dict(source=source, size=list(size), matrix=matrix,
            distortion=distortion.reshape(-1), error_px=rms))
        self.clear_map()
        return self.snapshot('calibrated')

    def export(self):
        if not self.calibration:
            raise ValueError('请先完成摄像头标定')
        return {'version': 1, 'calibration': self.calibration.as_dict(),
                'landmarks': {str(key): list(value) for key, value in self.landmarks.items()}}

    def restore(self, data):
        if (not isinstance(data, dict) or set(data) != {'version', 'calibration', 'landmarks'}
                or type(data['version']) is not int or data['version'] != 1):
            raise ValueError('地图文件版本或格式无效')
        calibration = Calibration.from_dict(data['calibration'])
        marks = data['landmarks']
        if not isinstance(marks, dict) or any(key not in {str(marker) for marker in LANDMARKS} for key in marks):
            raise ValueError('地图地标编号无效')
        if marks and marks.get(str(ORIGIN)) != [0, 0, 0]:
            raise ValueError('地图缺少原点标记')
        for value in marks.values():
            if (not isinstance(value, list) or len(value) != 3 or any(type(item) not in (int, float) for item in value)
                    or any(not -MAP_LIMIT <= item <= MAP_LIMIT for item in value[:2])
                    or not -math.pi <= value[2] <= math.pi):
                raise ValueError('地图地标坐标无效')
        self.clear_calibration()
        self.calibration = calibration
        self.landmarks = {int(key): tuple(value) for key, value in marks.items()}
        return self.snapshot('calibrated')

    def _lost(self, status, visible=()):
        self.pose = None
        self._pending.clear()
        self._gap = True
        return self.snapshot(status, visible=visible)

    def _observations(self, image):
        # Duplicate tags violate the stationary landmark assumption.
        h, w = image.shape[:2]
        found, duplicate = {}, set()
        for marker in self._detector.find_markers(image):
            key = marker['id']
            pixels = np.asarray(marker['corners']) * [w, h]
            if key in LANDMARKS and cv2.contourArea(pixels.astype(np.float32)) >= 220:
                if key in found:
                    duplicate.add(key)
                found[key] = pixels
        return found, duplicate

    def scale_marker(self, image):
        found, duplicate = self._observations(image)
        return found.get(ORIGIN) if ORIGIN not in duplicate else None

    def reference_pose(self, image):
        corners = self.scale_marker(image)
        if corners is None:
            raise ValueError('请让地面上的 30 号地标完整入镜')
        located = self._locate({ORIGIN: corners}, reference_only=True)
        if not located:
            raise ValueError('无法确认地面姿态，请检查相机标定和地标')
        _, _, _, rotation, translation = located
        return corners, rotation, translation

    def _locate(self, observations, *, reference_only=False):
        matrix, distortion = self.calibration.matrix, self.calibration.distortion
        landmarks = {ORIGIN: (0., 0., 0.)} if reference_only else self.landmarks
        known = {key: corners for key, corners in observations.items() if key in landmarks}
        candidates = []
        for key, corners in known.items():
            success, rotations, translations, _ = cv2.solvePnPGeneric(_points(landmarks[key]), corners,
                matrix, distortion, flags=cv2.SOLVEPNP_IPPE)
            if not success:
                continue
            for vector, translation in zip(rotations, translations):
                rotation, _ = cv2.Rodrigues(vector)
                center = (-rotation.T @ translation).reshape(3)
                if (not np.isfinite(center).all() or not .035 <= -center[2] <= 3.0
                        or np.any(np.abs(center[:2]) > MAP_LIMIT) or translation[2, 0] < .03):
                    continue
                errors = []
                for mark, measured in known.items():
                    predicted, _ = cv2.projectPoints(_points(landmarks[mark]), vector, translation, matrix, distortion)
                    errors.append(_rms(predicted.reshape(4, 2) - measured))
                inliers = [error for error in errors if error <= MAX_REPROJECTION_PX]
                if len(inliers) > len(known) // 2:
                    mean = float(np.mean(inliers))
                    # Among similarly plausible planar poses, prefer continuity when tracking is uninterrupted.
                    shift = 0 if reference_only or self.pose is None else np.linalg.norm(center[:2] - [self.pose['x'], self.pose['y']])
                    candidates.append(((-len(inliers), mean + min(.6, .8 * shift)), mean, center, rotation, translation))
        return min(candidates, key=lambda candidate: candidate[0]) if candidates else None

    def _learn(self, observations, rotation, translation):
        matrix, distortion = self.calibration.matrix, self.calibration.distortion
        homography = matrix @ np.column_stack([rotation[:, :2], translation])
        inverse = np.linalg.inv(homography)
        pending = {}
        for marker, corners in observations.items():
            if marker in self.landmarks:
                continue
            pixels = cv2.undistortPoints(corners[:, None, :], matrix, distortion, P=matrix)
            xy = cv2.perspectiveTransform(pixels.reshape(1, 4, 2), inverse)[0]
            x, y = xy.mean(axis=0)
            right = (xy[1] - xy[0]) + (xy[2] - xy[3])
            yaw = math.atan2(right[1], right[0])
            mark = (float(x), float(y), yaw)
            if (not np.isfinite(xy).all() or max(abs(x), abs(y)) > MAP_LIMIT
                    or _rms(xy - _points(mark)[:, :2]) > .012):
                continue
            previous, seen = self._pending.get(marker, (mark, 0))
            aligned = _rms(_points(mark) - _points(previous)) < .03
            if aligned and seen >= 2:
                self.landmarks[marker] = mark
            else:
                pending[marker] = (mark, seen + 1 if aligned else 1)
        self._pending = pending

    def track(self, image, source, *, discontinuity=False):
        if discontinuity:
            self._lost('idle')
        if not self.calibration:
            return self._lost('need_calibration')
        if source != self.calibration.source or image.shape[:2][::-1] != self.calibration.size:
            return self._lost('different_camera')
        found, duplicate = self._observations(image)
        if duplicate:
            return self._lost('duplicate_markers', found)
        if not self.landmarks:
            if ORIGIN not in found:
                return self._lost('need_origin', found)
            self.landmarks[ORIGIN] = (0., 0., 0.)
        if not set(found).intersection(self.landmarks):
            return self._lost('lost', found)
        candidate = self._locate(found)
        if candidate is None:
            return self._lost('inconsistent', found)
        _, error, (x, y, z), rotation, translation = candidate
        heading = -rotation.T[:, 1]
        x, y, z = map(float, (x, y, z))
        self.pose = dict(x=round(x, 4), y=round(y, 4), height=round(-z, 4),
                         heading=round(math.atan2(heading[1], heading[0]), 4), error_px=round(error, 2))
        self._learn(found, rotation, translation)
        if self._gap or not self.trail or math.hypot(x - self.trail[-1]['x'], y - self.trail[-1]['y']) >= .012:
            self.trail.append(dict(x=round(x, 4), y=round(y, 4), start=self._gap))
        self._gap = False
        return self.snapshot('tracking', visible=found)
