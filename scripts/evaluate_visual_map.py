"""Evaluate the monocular map against Freiburg 1 TUM motion capture using RGB frames only."""

import argparse
import json
import time
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from desktopcat.mapping import Calibration
from desktopcat.visual_map import VisualMap


CALIBRATION = Calibration('laptop', (640, 480), np.array([[517.3, 0, 318.6], [0, 516.5, 255.3], [0, 0, 1]]),
                          np.array([.2624, -.9531, -.0054, .0026, 1.1633]), 0.)


def similarity(estimated, measured):
    offset, target = estimated.mean(axis=0), measured.mean(axis=0)
    source = estimated - offset
    basis, singular, vectors = np.linalg.svd((measured - target).T @ source)
    signs = np.ones(3)
    signs[-1] = np.linalg.det(basis @ vectors)
    rotation = (basis * signs) @ vectors
    scale = float(np.dot(signs, singular) / np.sum(source**2))
    return (source @ rotation.T) * scale + target, scale


def evaluate(directory, stride, jpeg_quality=None):
    cv2.setRNGSeed(807)
    tracker = VisualMap()
    frames = [row.split() for row in (directory / 'rgb.txt').read_text().splitlines() if row and not row.startswith('#')]
    ground = np.loadtxt(directory / 'groundtruth.txt')
    positions, statuses, timings = [], Counter(), []
    for timestamp, filename in frames[::stride]:
        image = cv2.imread(str(directory / filename))
        if image is None:
            raise ValueError(f'无法读取序列图像 {filename}')
        if jpeg_quality is not None:
            _, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality])
            image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        started = time.perf_counter()
        product = tracker.track(image, CALIBRATION)
        timings.append(1000 * (time.perf_counter() - started))
        statuses[product['status']] += 1
        if product['pose']:
            positions.append((float(timestamp), [product['pose'][axis] for axis in 'xyz']))

    report = dict(sequence=directory.name, frame_stride=stride, frames=len(timings), statuses=dict(statuses),
                  jpeg_quality=jpeg_quality,
                  tracking_fraction=round(len(positions) / len(timings), 4), keyframes=len(tracker.keyframes),
                  processing_ms_median=round(float(np.median(timings)), 1),
                  processing_ms_p95=round(float(np.percentile(timings, 95)), 1))
    timestamp = np.array([row[0] for row in positions])
    after = np.minimum(np.searchsorted(ground[:, 0], timestamp), len(ground) - 1)
    before = np.maximum(0, after - 1)
    eligible = (timestamp >= ground[before, 0]) & (timestamp <= ground[after, 0])
    eligible &= (ground[after, 0] - ground[before, 0] <= .06)
    report['motion_capture_matches'] = int(eligible.sum())
    if eligible.sum() < 8:
        return report
    timestamps = timestamp[eligible]
    measured = np.column_stack([np.interp(timestamps, ground[:, 0], ground[:, index]) for index in (1, 2, 3)])
    estimated = np.asarray([row[1] for row in positions])[eligible]
    if np.max(np.ptp(estimated, axis=0)) < .01:
        return report
    aligned, scale = similarity(estimated, measured)
    errors = np.linalg.norm(aligned - measured, axis=1)
    within_second = np.minimum(np.searchsorted(timestamps, timestamps + 1), len(timestamps) - 1)
    continuous = np.abs(timestamps[within_second] - timestamps - 1) <= .16
    error_1s = np.linalg.norm((aligned[within_second] - aligned) - (measured[within_second] - measured), axis=1)
    report.update(scale_m_per_unit=round(scale, 4), absolute_rmse_m=round(float(np.sqrt(np.mean(errors**2))), 4),
                  absolute_median_m=round(float(np.median(errors)), 4),
                  relative_1s_median_m=round(float(np.median(error_1s[continuous])), 4) if continuous.any() else None)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directories', nargs='+', type=Path)
    parser.add_argument('--stride', type=int, default=6, help='take every Nth RGB frame')
    parser.add_argument('--jpeg-quality', type=int, choices=range(1, 101), metavar='1–100', help='simulate JPEG capture')
    args = parser.parse_args()
    if args.stride < 1:
        parser.error('--stride must be at least 1')
    print(json.dumps([evaluate(directory, args.stride, args.jpeg_quality) for directory in args.directories], indent=2))


if __name__ == '__main__':
    main()
