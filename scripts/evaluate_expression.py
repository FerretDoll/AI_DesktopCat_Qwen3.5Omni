"""Evaluate local expression recognition on an authorized, labeled image directory."""

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktopcat.face_expression import FaceExpression, LABELS, MODEL_NAME
from desktopcat.face_identity import FaceIdentityEngine, _decode_jpeg


def evaluate(dataset, classifier, detector):
    timings = []
    counts = Counter()
    matrix = {label: Counter() for label in LABELS}
    for expected in LABELS:
        folder = dataset / expected
        for item in sorted(folder.iterdir()) if folder.is_dir() else ():
            if not item.is_file() or item.suffix.lower() not in {'.jpg', '.jpeg', '.png'}:
                continue
            started = perf_counter()
            result = classifier.observe(_decode_jpeg(item.read_bytes()), detector)
            timings.append((perf_counter() - started) * 1000)
            status = result['status']
            counts[status] += 1
            matrix[expected][result.get('label', status)] += 1
    total = len(timings)
    if not total:
        raise ValueError('未找到带有类别标注的图片')
    if counts['model_error']:
        raise RuntimeError('表情模型运行失败，请校验模型后重试')
    correct = sum(matrix[label][label] for label in LABELS)
    observed = counts['observed']
    per_label = {}
    for label, row in matrix.items():
        label_total = sum(row.values())
        label_observed = sum(row[predicted] for predicted in LABELS)
        label_correct = row[label]
        per_label[label] = {
            'images': label_total,
            'observed': label_observed,
            'correct': label_correct,
            'coverage': label_observed / label_total if label_total else None,
            'accuracy_all': label_correct / label_total if label_total else None,
            'accuracy_observed': label_correct / label_observed if label_observed else None,
        }
    ordered = sorted(timings)
    return {
        'images': total,
        'observed': observed,
        'correct': correct,
        'coverage': observed / total,
        'accuracy_all': correct / total,
        'accuracy_observed': correct / observed if observed else None,
        'status_counts': dict(counts),
        'per_label': per_label,
        'missing_labels': [label for label, metrics in per_label.items() if not metrics['images']],
        'confusion': {label: dict(row) for label, row in matrix.items()},
        'end_to_end_ms': {'p50': round(median(ordered), 2), 'p95': round(ordered[(95 * total + 99) // 100 - 1], 2)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path, help='含有 happy、neutral 等类别子目录的图片目录')
    parser.add_argument('--models-dir', type=Path, default=Path(__file__).resolve().parents[1] / '.models')
    args = parser.parse_args()
    classifier = FaceExpression(args.models_dir / MODEL_NAME)
    detector = FaceIdentityEngine(models_dir=args.models_dir)
    if not classifier.available or not detector.has_landmarks:
        parser.error('请先安装 YuNet 与表情模型')
    try:
        print(json.dumps(evaluate(args.dataset, classifier, detector), indent=2, ensure_ascii=False))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
