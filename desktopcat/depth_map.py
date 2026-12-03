"""Local occupancy and route preview from registered, metric depth observations."""

import io
import math
from collections import deque

import cv2
import numpy as np
from PIL import Image, UnidentifiedImageError


CELLS = 48
CELL_M = .05
ORIGIN_M = -(CELLS // 2) * CELL_M
UNKNOWN, FLOOR, OBSTACLE = 0, 1, 2


def decode_depth(raw, size):
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != 'PNG' or image.size != size:
                raise ValueError('深度图须为与相机标定同分辨率的 PNG')
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError('无法读取深度 PNG') from exc
    depth = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if depth is None or depth.dtype != np.uint16 or depth.shape != size[::-1]:
        raise ValueError('深度图须为保留原始 16 位数值的灰度 PNG')
    return depth


def observe_depth(mapping, color, raw_depth, units_per_m):
    calibration = mapping.calibration
    if not calibration or color.shape[:2][::-1] != calibration.size:
        raise ValueError('请先导入或完成这组 RGB-D 图像对应的相机标定')
    if not 1 <= units_per_m <= 65535:
        raise ValueError('请输入一米对应的深度数值（1–65535）')
    depth = decode_depth(raw_depth, calibration.size)
    corners, rotation, translation = mapping.reference_pose(color)
    x, y = corners.mean(axis=0).round().astype(int)
    nearby = depth[max(0, y - 2):y + 3, max(0, x - 2):x + 3]
    nearby = nearby[nearby > 0] / units_per_m
    if len(nearby) < 4 or abs(float(np.median(nearby)) - translation[2, 0]) > max(.04, .08 * translation[2, 0]):
        raise ValueError('地标处的深度与彩色图不一致，请检查配准和深度单位')
    return occupancy(depth, calibration, rotation, translation, units_per_m)


def occupancy(depth, calibration, rotation, translation, units_per_m):
    vertical, horizontal = np.nonzero(depth)
    z = depth[vertical, horizontal] / units_per_m
    valid = (.10 <= z) & (z <= 4.)
    pixels = np.column_stack((horizontal[valid], vertical[valid])).astype(np.float64)
    if not len(pixels):
        return np.zeros((CELLS, CELLS), dtype=np.uint8)
    rays = cv2.undistortPoints(pixels[:, None, :], calibration.matrix, calibration.distortion).reshape(-1, 2)
    scaled = np.column_stack((rays, np.ones(len(rays)))) * z[valid, None]
    points = (scaled - translation.reshape(3)) @ rotation
    cells = np.floor((points[:, :2] - ORIGIN_M) / CELL_M).astype(int)
    inside = ((0 <= cells) & (cells < CELLS)).all(axis=1)
    x, y = cells[inside].T
    height = -points[inside, 2]
    indices = y * CELLS + x
    floor = np.bincount(indices[np.abs(height) <= .035], minlength=CELLS * CELLS)
    blocked = np.bincount(indices[height > .035], minlength=CELLS * CELLS)
    return np.where(blocked > 0, OBSTACLE, np.where(floor >= 3, FLOOR, UNKNOWN)).astype(np.uint8).reshape(CELLS, CELLS)


def grid_snapshot(grid):
    return dict(cells=grid.tolist(), cell_m=CELL_M, origin_m=ORIGIN_M)


def route(grid, start, goal, clearance_cm):
    def checked_cell(value):
        if (not isinstance(value, list) or len(value) != 2
                or any(type(cell) is not int or not 0 <= cell < CELLS for cell in value)):
            raise ValueError('请选择网格内的起点和终点')
        return tuple(value)

    start, goal = checked_cell(start), checked_cell(goal)
    if type(clearance_cm) not in (int, float) or not 0 <= clearance_cm <= 40:
        raise ValueError('净距须在 0 至 40 厘米之间')
    safe = grid == FLOOR
    if clearance_cm:
        distance = cv2.distanceTransform(np.pad(safe.astype(np.uint8), 1), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
        # Measure from cell centers and reserve room for the square and the segment between centers.
        safe &= distance[1:-1, 1:-1] >= clearance_cm / (100 * CELL_M) + math.sqrt(.5) + .5
    if not safe[start[1], start[0]] or not safe[goal[1], goal[0]]:
        return []
    visited = {start: None}
    pending = deque([start])
    while pending:
        cell = pending.popleft()
        if cell == goal:
            path = []
            while cell is not None:
                path.append(cell)
                cell = visited[cell]
            return path[::-1]
        x, y = cell
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if 0 <= nx < CELLS and 0 <= ny < CELLS and safe[ny, nx] and (nx, ny) not in visited:
                visited[nx, ny] = cell
                pending.append((nx, ny))
    return []
