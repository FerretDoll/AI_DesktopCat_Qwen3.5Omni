"""Frozen visual features shared by visible and near-infrared scene classifiers."""

import hashlib
import logging
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import cv2
import numpy as np


MODEL_DIR = Path(__file__).resolve().parents[1] / '.models' / 'spectral-scene'
BACKBONE_SHA256 = '3b4d048057854022232aa20bf68262e31718ab7119a17f920b8a2dc1433f824b'
POOL = 'resnetv22_pool1_fwd'
SCENES = {
    'country': '乡村', 'field': '田野', 'forest': '森林', 'indoor': '室内', 'mountain': '山地',
    'oldbuilding': '历史建筑', 'street': '街道', 'urban': '城市景观', 'water': '水域',
}
_CLASS_IDS = tuple(SCENES)
_HEAD_FILES = {'version.npy', 'classes.npy', 'head.npy', 'temperature.npy', 'threshold.npy'}
log = logging.getLogger(__name__)


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as data:
        for block in iter(lambda: data.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def verify_backbone(path):
    if sha256_file(path) != BACKBONE_SHA256:
        raise ValueError('场景识别基础模型的校验值不匹配')


class SceneFeatures:
    def __init__(self, path):
        verify_backbone(path)
        self.net = cv2.dnn.readNetFromONNX(str(path))

    def feature(self, image):
        if image.ndim == 2:
            rgb = cv2.cvtColor(image, cv2.COLOR_GRAY2RGB)
        else:
            rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        scale = 256 / min(h, w)
        resized = cv2.resize(rgb, (round(w * scale), round(h * scale)),
                             interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        y, x = (resized.shape[0] - 224) // 2, (resized.shape[1] - 224) // 2
        pixels = resized[y:y + 224, x:x + 224].astype(np.float32) / 255.
        pixels -= np.float32([.485, .456, .406])
        pixels /= np.float32([.229, .224, .225])
        blob = np.ascontiguousarray(pixels.transpose(2, 0, 1)[None, ...])
        self.net.setInput(blob)
        pooled = np.sqrt(np.maximum(0, self.net.forward(POOL).reshape(512)))
        return pooled / max(float(np.linalg.norm(pooled)), 1e-6)


def logits(features, head):
    return features @ head[:-1] + head[-1]


def probabilities(scores, temperature):
    exponents = np.exp((scores - scores.max(axis=-1, keepdims=True)) / temperature)
    return exponents / exponents.sum(axis=-1, keepdims=True)


class SceneHead:
    def __init__(self, head, temperature, threshold):
        self.head = head
        self.temperature = temperature
        self.threshold = threshold

    @classmethod
    def load(cls, path):
        with ZipFile(path) as package:
            members = package.infolist()
            if (len(members) != len(_HEAD_FILES) or {item.filename for item in members} != _HEAD_FILES
                    or sum(item.file_size for item in members) > 64 * 1024):
                raise ValueError('场景模型参数文件无效')
        with np.load(path, allow_pickle=False) as artifact:
            version, classes, head = artifact['version'], artifact['classes'], artifact['head']
            temperature, threshold = artifact['temperature'], artifact['threshold']
            if (version.shape != () or version.item() != 1 or classes.shape != (len(SCENES),)
                    or tuple(classes.tolist()) != _CLASS_IDS or head.shape != (513, len(SCENES))
                    or head.dtype.kind != 'f' or not np.isfinite(head).all() or np.max(np.abs(head)) > 1000
                    or temperature.shape != () or threshold.shape != ()
                    or not .02 <= float(temperature) <= .5 or not .4 <= float(threshold) <= .95):
                raise ValueError('场景模型参数与当前程序不兼容')
            return cls(head.astype(np.float32), float(temperature), float(threshold))

    def classify(self, rgb, nir):
        visible, infrared = logits(rgb, self.head), logits(nir, self.head)
        if not np.isfinite(visible).all() or not np.isfinite(infrared).all():
            return {'status': 'uncertain'}
        category = int(visible.argmax())
        if category != infrared.argmax():
            return {'status': 'uncertain'}
        confidence = float(probabilities((visible + infrared) / 2, self.temperature)[category])
        if confidence < self.threshold:
            return {'status': 'uncertain'}
        scene = _CLASS_IDS[category]
        return {'status': 'recognized', 'id': scene, 'label': SCENES[scene], 'score': round(confidence, 3)}


class SceneRecognition:
    def __init__(self, directory=None):
        self.directory = MODEL_DIR if directory is None else Path(directory)
        self._classifier = None
        self._last_error = None

    def describe(self, rgb, nir):
        backbone, head = (self.directory / name for name in ('resnet18.onnx', 'scene-head.npz'))
        try:
            if self._classifier is None:
                self._classifier = SceneHead.load(head), SceneFeatures(backbone)
            classifier, features = self._classifier
            return classifier.classify(features.feature(rgb), features.feature(nir))
        except FileNotFoundError:
            return {'status': 'unavailable'}
        except (OSError, ValueError, TypeError, EOFError, BadZipFile, cv2.error) as exc:
            reason = str(exc)
            if self._last_error != reason:
                log.warning('光谱场景模型无法使用 · %s', reason)
                self._last_error = reason
            return {'status': 'unavailable'}
