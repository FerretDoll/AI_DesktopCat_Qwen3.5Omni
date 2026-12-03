"""Incremental monocular landmarks and pose in the first camera's coordinate frame."""

import math
from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np

from .mapping import TAG_M


MIN_LANDMARKS = 16
MAX_KEYFRAMES = 18


@dataclass
class Frame:
    image_points: np.ndarray
    descriptors: np.ndarray
    landmarks: np.ndarray
    pose: np.ndarray | None = None  # World to camera, [R | t].

    @property
    def center(self):
        return -self.pose[:, :3].T @ self.pose[:, 3]


def _pairs(matcher, first, second):
    choices = matcher.knnMatch(first.descriptors, second.descriptors, k=2)
    candidates = sorted((one for one, two in choices if one.distance < .80 * two.distance), key=lambda row: row.distance)
    indices, seen = [], set()
    for candidate in candidates:
        if candidate.trainIdx not in seen:
            indices.append((candidate.queryIdx, candidate.trainIdx))
            seen.add(candidate.trainIdx)
    return np.asarray(indices, dtype=int).reshape(-1, 2).T


def _spread(points, area):
    return cv2.contourArea(cv2.convexHull(points.astype(np.float32))) >= .025 * area


def _project(frame, points, matrix):
    camera = points @ frame.pose[:, :3].T + frame.pose[:, 3]
    pixels = camera @ matrix.T
    return pixels[:, :2] / np.maximum(camera[:, [2]], 1e-9), camera[:, 2]


def _triangulate(first, second, pairs, matrix):
    a, b = pairs
    if not len(a):
        return a, b, np.empty((0, 3)), np.empty(0)
    px1, px2 = first.image_points[a], second.image_points[b]
    raw = cv2.triangulatePoints(matrix @ first.pose, matrix @ second.pose, px1.T, px2.T).T
    with np.errstate(divide='ignore', invalid='ignore'):
        world = raw[:, :3] / raw[:, [3]]
    finite = np.isfinite(world).all(axis=1)
    world, a, b, px1, px2 = world[finite], a[finite], b[finite], px1[finite], px2[finite]
    first_view, z1 = _project(first, world, matrix)
    second_view, z2 = _project(second, world, matrix)
    first_rays, second_rays = world - first.center, world - second.center
    ray_product = np.linalg.norm(first_rays, axis=1) * np.linalg.norm(second_rays, axis=1)
    sine = np.linalg.norm(np.cross(first_rays, second_rays), axis=1) / np.maximum(ray_product, 1e-9)
    good = ((z1 > .05) & (z2 > .05) & (z1 < 48) & (z2 < 48)
            & (sine > math.sin(math.radians(.65)))
            & (np.linalg.norm(first_view - px1, axis=1) < 2.25)
            & (np.linalg.norm(second_view - px2, axis=1) < 2.25))
    return a[good], b[good], world[good], sine[good]


class VisualMap:
    def __init__(self):
        self.detector = cv2.SIFT_create(nfeatures=1050, contrastThreshold=.028)
        self.matcher = cv2.BFMatcher(cv2.NORM_L2)
        self.clear()

    def clear(self):
        self.keyframes = []
        self.reference = None
        self.trail = deque(maxlen=240)
        self.pose = None
        self.camera_pose = None
        self.metric_scale = None
        self.scale_reference = None
        self.inliers = 0
        self.gap = True
        self.anchor_misses = 0

    def snapshot(self, status):
        # Keep the wire response bounded independently of the number of frames tracked.
        points = []
        scale = self.metric_scale or 1.

        def scaled(position):
            return {**position, **{axis: round(position[axis] * scale, 4) for axis in ('x', 'y', 'z')}}

        if self.trail:
            for frame in self.keyframes:
                world = frame.landmarks[np.isfinite(frame.landmarks[:, 0])]
                stride = max(1, math.ceil(len(world) / 35))
                points.extend(np.round(world[::stride] * scale, 4).tolist())
        return dict(status=status, points=points, pose=scaled(self.pose) if self.pose else None,
                    trail=[scaled(point) for point in self.trail], unit='m' if self.metric_scale else 'relative',
                    scale_sampled=self.scale_reference is not None,
                    keyframes=len(self.keyframes) if self.trail else 0, inliers=self.inliers if self.pose else 0)

    def sample_scale(self, corners, calibration):
        if self.camera_pose is None:
            return self.snapshot('visual_lost')
        if corners is None:
            return self.snapshot('visual_scale_marker')
        pixels = cv2.undistortPoints(corners[:, None], calibration.matrix, calibration.distortion,
                                     P=calibration.matrix).reshape(4, 2)
        sample = Frame(pixels, np.empty(0), np.empty((0, 3)), self.camera_pose)
        reference = self.scale_reference
        if reference is None:
            self.scale_reference = sample
            return self.snapshot('visual_scale_anchor')
        baseline = np.linalg.norm(sample.center - reference.center)
        if baseline < .12:
            return self.snapshot('visual_scale_move')
        ids = np.arange(4)
        _, _, world, parallax = _triangulate(reference, sample, (ids, ids), calibration.matrix)
        if len(world) != 4 or np.min(parallax) < .025:
            return self.snapshot('visual_scale_move')
        sides = np.linalg.norm(world - np.roll(world, -1, axis=0), axis=1)
        diagonals = np.linalg.norm(world[:2] - world[2:], axis=1) / math.sqrt(2)
        edges = np.concatenate((sides, diagonals))
        side = float(np.median(edges))
        if not side > 0 or np.max(np.abs(edges - side)) > .15 * side or not .02 <= baseline * TAG_M / side <= 2.:
            self.scale_reference = sample
            return self.snapshot('visual_scale_inconsistent')
        self.metric_scale = TAG_M / side
        self.scale_reference = None
        return self.snapshot('visual_scale_ready')

    def _initial_pose(self, current, matrix, area):
        origin = self.keyframes[0]
        a, b = _pairs(self.matcher, origin, current)
        if len(a) < 35:
            self.anchor_misses += 1
            if self.anchor_misses >= 3:
                self.keyframes = [current]
                self.anchor_misses = 0
            return False
        self.anchor_misses = 0
        px1, px2 = origin.image_points[a], current.image_points[b]
        if np.median(np.linalg.norm(px1 - px2, axis=1)) < 13:
            return False
        essential, inliers = cv2.findEssentialMat(px1, px2, matrix, method=cv2.RANSAC, prob=.999, threshold=1.25)
        if essential is None or essential.shape != (3, 3):
            return False
        _, rotation, translation, kept = cv2.recoverPose(essential, px1, px2, matrix, mask=inliers)
        origin.pose = np.eye(3, 4)
        current.pose = np.column_stack((rotation, translation))
        usable = kept.ravel() != 0
        a, b, world, parallax = _triangulate(origin, current, (a[usable], b[usable]), matrix)
        if (len(world) < 35 or np.median(parallax) < .057 or not _spread(current.image_points[b], area)):
            return False
        origin.landmarks[a] = current.landmarks[b] = world
        self.keyframes.append(current)
        self.reference = current
        self.trail.append(dict(x=0., y=0., z=0., start=True))
        self.gap = False
        self.inliers = len(world)
        return True

    def _estimate_pose(self, current, observations, matrix, area):
        candidates = {}
        for frame, a, b in observations:
            good = np.isfinite(frame.landmarks[a, 0])
            for index, point in zip(b[good], frame.landmarks[a[good]]):
                candidates.setdefault(index, point)
        if len(candidates) < MIN_LANDMARKS:
            return 0
        ids = np.fromiter(candidates, dtype=int)
        world, pixels = np.asarray(list(candidates.values())), current.image_points[ids]
        ok, rotation, translation, inliers = cv2.solvePnPRansac(world, pixels, matrix, None, iterationsCount=100,
            reprojectionError=3.5, confidence=.995, flags=cv2.SOLVEPNP_EPNP)
        if not ok or len(inliers) < max(MIN_LANDMARKS, .33 * len(world)):
            return 0
        kept = inliers.ravel()
        if not _spread(pixels[kept], area):
            return 0
        rotation, translation = cv2.solvePnPRefineLM(world[kept], pixels[kept], matrix, None, rotation, translation)
        current.pose = np.column_stack((cv2.Rodrigues(rotation)[0], translation))
        projected, depths = _project(current, world, matrix)
        errors = np.linalg.norm(projected - pixels, axis=1)
        if (not np.isfinite(current.pose).all() or np.min(depths[kept]) <= 0 or np.median(errors[kept]) > 2.2):
            return 0
        good = (errors < 2.75) & (depths > 0)
        current.landmarks[ids[good]] = world[good]
        return len(kept)

    def _localize(self, current, matrix, area):
        candidates = [self.reference] + [frame for frame in reversed(self.keyframes) if frame is not self.reference]
        recent = [(frame, *_pairs(self.matcher, frame, current)) for frame in candidates[:4]]
        self.inliers = self._estimate_pose(current, recent, matrix, area)
        if self.inliers:
            self._add_keyframe(current, recent, matrix)
            return True
        for frame in candidates:
            observation = next((item for item in recent if item[0] is frame), None)
            if observation is None:
                observation = (frame, *_pairs(self.matcher, frame, current))
            self.inliers = self._estimate_pose(current, [observation], matrix, area)
            if self.inliers:
                self.reference = frame
                self._add_keyframe(current, [observation], matrix)
                return True
        return False

    def _add_keyframe(self, current, observations, matrix):
        reference, a, b = observations[0]
        if len(a) < 8 or np.median(np.linalg.norm(reference.image_points[a] - current.image_points[b], axis=1)) < 13:
            return
        added = 0
        for frame, a, b in observations:
            fresh = ~np.isfinite(frame.landmarks[a, 0]) & ~np.isfinite(current.landmarks[b, 0])
            a, b, world, _ = _triangulate(frame, current, (a[fresh], b[fresh]), matrix)
            if len(a) >= 5:
                frame.landmarks[a] = current.landmarks[b] = world
                added += len(a)
        if added >= 8:
            self.keyframes.append(current)
            if len(self.keyframes) > MAX_KEYFRAMES:
                self.keyframes.pop(1)  # Keep the origin available for relocalization.
            self.reference = current

    def track(self, image, calibration, *, discontinuity=False):
        if discontinuity:
            self.gap = True
        width, height = calibration.size
        factor = min(1., 640 / max(width, height))
        size = (round(width * factor), round(height * factor))
        matrix = np.diag([size[0] / width, size[1] / height, 1.]) @ calibration.matrix
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        if size != calibration.size:
            gray = cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
        keypoints, descriptors = self.detector.detectAndCompute(gray, None)
        self.pose = None
        self.camera_pose = None
        initialized = self.reference is not None
        if len(keypoints) < 60:
            if initialized:
                self.gap = True
            return self.snapshot('visual_lost' if initialized else 'visual_texture')
        pixels = np.float64([keypoint.pt for keypoint in keypoints])
        points = cv2.undistortPoints(pixels[:, None, :], matrix, calibration.distortion, P=matrix).reshape(-1, 2)
        current = Frame(points, descriptors, np.full((len(points), 3), np.nan))
        area = size[0] * size[1]
        if not self.keyframes:
            self.keyframes.append(current)
            return self.snapshot('visual_baseline')
        if not initialized and not self._initial_pose(current, matrix, area):
            return self.snapshot('visual_baseline')
        if initialized and not self._localize(current, matrix, area):
            self.gap = True
            return self.snapshot('visual_lost')
        xyz = dict(zip(('x', 'y', 'z'), np.round(current.center, 4).tolist()))
        self.pose = xyz
        self.camera_pose = current.pose
        if self.gap or not self.trail or math.dist(tuple(xyz.values()), tuple(self.trail[-1][axis] for axis in xyz)) > .025:
            self.trail.append({**xyz, 'start': self.gap})
        self.gap = False
        return self.snapshot('visual_tracking')
