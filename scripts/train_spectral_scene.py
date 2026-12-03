"""Train and evaluate a local RGB/NIR scene head from the official EPFL preview archive."""

import argparse
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import cv2
import numpy as np

from desktopcat.spectral import align
from desktopcat.spectral_scene import (BACKBONE_SHA256, MODEL_DIR, SCENES, SceneFeatures,
                                       SceneRecognition, logits, probabilities, sha256_file)


PREVIEW = re.compile(r'nirscene0/jpg1/([a-z]+)_[0-9]{4}\.jpg')
CLASSES = tuple(SCENES)


@dataclass
class Samples:
    rgb: list
    nir: list
    labels: list
    filenames: list

    def arrays(self):
        return np.asarray(self.rgb), np.asarray(self.nir), np.asarray(self.labels)


def _crop(panel):
    _, _, stats, _ = cv2.connectedComponentsWithStats(np.uint8(panel.max(axis=2) > 10), connectivity=8)
    if len(stats) < 2:
        raise ValueError('公开预览中的配对图像没有有效像素')
    x, y, w, h, _ = max(stats[1:], key=lambda row: row[-1])
    if min(w, h) < 160:
        raise ValueError('公开预览中的配对图像过小')
    return panel[y:y + h, x:x + w]


def paired_preview(raw):
    atlas = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if atlas is None or atlas.shape != (798, 1182, 3):
        raise ValueError('数据格式与 EPFL 公开配对预览不符')
    width = atlas.shape[1] // 2
    return _crop(atlas[:, :width]), cv2.cvtColor(_crop(atlas[:, width:]), cv2.COLOR_BGR2GRAY)


def fingerprint(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    pixel = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = np.packbits(pixel[:, 1:] > pixel[:, :-1])
    return int.from_bytes(bits.tobytes(), byteorder='big')


def read_samples(archive, features):
    groups = {name: Samples([], [], [], []) for name in ('train', 'validation', 'test')}
    removed = 0
    with ZipFile(archive) as source:
        ordered = sorted(item for item in source.namelist() if PREVIEW.fullmatch(item))
        if len(ordered) != 477:
            raise ValueError('请选择包含 477 对图像的 EPFL 公开预览归档')
        queue = {name: [] for name in groups}
        for index, category in enumerate(CLASSES):
            entries = [item for item in ordered if PREVIEW.fullmatch(item)[1] == category]
            for position, item in enumerate(entries):
                partition = {1: 'validation', 3: 'test'}.get((position // 6) % 5, 'train')
                queue[partition].append((index, item))
        seen = []
        for partition, group in groups.items():
            for label, item in queue[partition]:
                info = source.getinfo(item)
                if info.file_size > 512 * 1024:
                    raise ValueError('公开预览归档内的文件大小异常')
                rgb, nir = paired_preview(source.read(info))
                key = fingerprint(rgb)
                if partition != 'train' and any((key ^ existing).bit_count() <= 3 for existing in seen):
                    removed += 1
                    continue
                group.rgb.append(features.feature(rgb))
                group.nir.append(features.feature(nir))
                group.labels.append(label)
                group.filenames.append(Path(item).stem)
                seen.append(key)
    return groups, removed


def fit(rgb, nir, labels, ridge, agreement):
    expected = np.eye(len(CLASSES))[labels]
    source = np.vstack([rgb, nir]) if nir is not None else rgb
    targets = np.vstack([expected, expected]) if nir is not None else expected
    center, target_mean = source.mean(axis=0), targets.mean(axis=0)
    features = source - center
    normal = features.T @ features + ridge * np.eye(features.shape[1])
    if nir is not None:
        mismatch = rgb - nir
        normal += agreement * (mismatch.T @ mismatch)
    weights = np.linalg.solve(normal, features.T @ (targets - target_mean))
    return np.vstack([weights, target_mean - center @ weights]).astype(np.float32)


def calibrated_threshold(rgb, nir, labels):
    fused = (rgb + nir) / 2
    options = (.035, .045, .06, .08, .1, .14, .2)

    def nll(value):
        truth = probabilities(fused, value)[np.arange(len(labels)), labels]
        return -np.mean(np.log(np.maximum(truth, 1e-8)))

    temperature = min(options, key=nll)
    confidence = probabilities(fused, temperature).max(axis=1)
    agrees = rgb.argmax(axis=1) == nir.argmax(axis=1)
    matches = fused.argmax(axis=1) == labels
    for threshold in (.45, .50, .55, .60, .65, .70, .75, .80, .85):
        kept = (confidence >= threshold) & agrees
        if kept.mean() >= .35 and matches[kept].mean() >= .85:
            return temperature, threshold
    return temperature, None


def summarize(rgb, nir, labels, baseline, head, temperature, threshold):
    visible, infrared = logits(rgb, head), logits(nir, head)
    fused = (visible + infrared) / 2
    predictions = fused.argmax(axis=1)
    retained = ((visible.argmax(axis=1) == infrared.argmax(axis=1))
                & (probabilities(fused, temperature).max(axis=1) >= (threshold if threshold is not None else 2)))
    return dict(count=len(labels), baseline_rgb=int(np.sum(logits(rgb, baseline).argmax(axis=1) == labels)),
                baseline_nir=int(np.sum(logits(nir, baseline).argmax(axis=1) == labels)),
                baseline_fused=int(np.sum((logits((rgb + nir) / 2, baseline)).argmax(axis=1) == labels)),
                adapted_rgb=int(np.sum(visible.argmax(axis=1) == labels)),
                adapted_nir=int(np.sum(infrared.argmax(axis=1) == labels)),
                adapted_fused=int(np.sum(predictions == labels)), accepted=int(retained.sum()),
                correct_accepted=int(np.sum((predictions == labels) & retained)),
                per_class={name: dict(total=int(np.sum(labels == index)), correct=int(np.sum((labels == index) & (predictions == labels))))
                           for index, name in enumerate(CLASSES)})


def assess_runtime(archive, directory, filenames):
    model = SceneRecognition(directory)
    paired, mismatched = [], []
    examples = {}
    with ZipFile(archive) as source:
        for name in filenames:
            rgb, nir = paired_preview(source.read(f'nirscene0/jpg1/{name}.jpg'))
            category = name.split('_', 1)[0]
            examples.setdefault(category, (name, rgb, nir))
            try:
                outcome = align(rgb, nir, scene_model=model)
            except ValueError:
                outcome = {'status': 'invalid_geometry'}
            paired.append(dict(pair=name, reference=category, alignment=outcome['status'], scene=outcome.get('scene')))
    examples = [examples[category] for category in CLASSES]
    for index, (name, rgb, _) in enumerate(examples):
        other, _, nir = examples[(index + 3) % len(examples)]
        outcome = align(rgb, cv2.resize(nir, rgb.shape[:2][::-1]), scene_model=model)
        mismatched.append(dict(rgb=name, nir=other, alignment=outcome['status'], scene=outcome.get('scene')))

    recognized = [row for row in paired if row['scene'] and row['scene']['status'] == 'recognized']
    summary = dict(total=len(paired), aligned=sum(row['alignment'] == 'aligned' for row in paired),
                   recognized=len(recognized), correct=sum(row['scene']['id'] == row['reference'] for row in recognized),
                   mismatched=len(mismatched), mismatched_rejected=sum(row['alignment'] != 'aligned' for row in mismatched))
    enabled = (summary['recognized'] >= .30 * summary['total']
               and summary['correct'] >= .80 * summary['recognized']
               and summary['mismatched_rejected'] == summary['mismatched'])
    return enabled, {**summary, 'paired_cases': paired, 'mismatched_cases': mismatched}


def train(archive, backbone, out):
    features = SceneFeatures(backbone)
    groups, removed = read_samples(archive, features)
    rgb, nir, labels = groups['train'].arrays()
    vr, vn, vl = groups['validation'].arrays()
    baseline = max((fit(rgb, None, labels, reg, 0) for reg in (.1, .3, 1., 3.)),
                   key=lambda trial: np.mean(logits(vr, trial).argmax(axis=1) == vl))
    candidates = [(reg, couple, fit(rgb, nir, labels, reg, couple))
                  for reg in (.08, .2, .5, 1.5, 4.) for couple in (0., .4, 1.2, 3.)]

    def validation_accuracy(candidate):
        _, _, head = candidate
        return np.mean(logits(vn, head).argmax(axis=1) == vl) + np.mean(logits((vr + vn) / 2, head).argmax(axis=1) == vl)

    regularization, coupling, head = max(candidates, key=validation_accuracy)
    temperature, threshold = calibrated_threshold(logits(vr, head), logits(vn, head), vl)
    validation = summarize(vr, vn, vl, baseline, head, temperature, threshold)
    test = summarize(*groups['test'].arrays(), baseline, head, temperature, threshold)
    enabled = (threshold is not None and test['adapted_nir'] > test['baseline_nir']
               and test['adapted_fused'] >= test['baseline_fused']
               and test['accepted'] / test['count'] >= .30
               and test['correct_accepted'] / test['accepted'] >= .80)
    report = dict(version=1, enabled=bool(enabled), train=len(labels), validation=validation, test=test,
                  removed_near_duplicates=removed, regularization=regularization, agreement_penalty=coupling,
                  temperature=temperature, min_confidence=threshold, backbone_sha256=BACKBONE_SHA256,
                  archive_sha256=sha256_file(archive), files={name: group.filenames for name, group in groups.items()})
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as staging:
        candidate = Path(staging)
        if enabled:
            shutil.copyfile(backbone, candidate / 'resnet18.onnx')
            np.savez_compressed(candidate / 'scene-head.npz', version=np.array(1), classes=np.asarray(CLASSES), head=head,
                                temperature=np.array(temperature), threshold=np.array(threshold))
            enabled, report['runtime'] = assess_runtime(archive, candidate, groups['test'].filenames)
            report['enabled'] = enabled
        summary = 'assessment.json' if enabled else 'assessment-rejected.json'
        (candidate / summary).write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        if enabled:
            for filename in ('resnet18.onnx', 'scene-head.npz'):
                (candidate / filename).replace(out / filename)
        (candidate / summary).replace(out / summary)
    report.pop('files')
    if 'runtime' in report:
        for group in ('paired_cases', 'mismatched_cases'):
            report['runtime'].pop(group)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return enabled


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='official nirscene0.zip')
    parser.add_argument('backbone', type=Path, help='pinned resnet18-v2-7.onnx')
    parser.add_argument('--output', type=Path, default=MODEL_DIR)
    args = parser.parse_args()
    return 0 if train(args.archive, args.backbone, args.output) else 1


if __name__ == '__main__':
    raise SystemExit(main())
