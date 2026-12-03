"""Decode one classroom observation locally. The raw sample is never persisted."""

import base64
import binascii
import colorsys
import io
import json
import os
from collections import Counter
from importlib.util import find_spec
from pathlib import Path
from threading import Lock

from PIL import Image, UnidentifiedImageError

ROOT = Path(__file__).resolve().parents[1]
MODEL_NAME = 'vosk-model-small-cn-0.22'


def binary_field(value, limit):
    if not isinstance(value, str) or not value or len(value) > ((limit + 2) // 3) * 4:
        raise ValueError('媒体数据为空或超过本轮大小限制。')
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError('媒体编码无效，请重新采集。') from exc
    if not data or len(data) > limit:
        raise ValueError('媒体大小超出范围。')
    return data


def reference_color(jpeg):
    try:
        with Image.open(io.BytesIO(jpeg)) as img:
            if img.format != 'JPEG' or img.width * img.height > 3_000_000:
                raise ValueError('请使用小于 300 万像素的 JPEG 画面。')
            w, h = img.size
            sample = img.crop((w * .35, h * .35, w * .65, h * .65)).convert('RGB').resize((24, 24))
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValueError('无法读取这张画面，请重新取景。') from exc
    votes = Counter()
    for r, g, b in (sample.getpixel((x, y)) for y in range(sample.height) for x in range(sample.width)):
        hue, saturation, light = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        hue *= 360
        if saturation < .34 or light < .19:
            continue
        if hue < 18 or hue >= 340:
            votes['红色'] += 1
        elif 38 <= hue <= 70:
            votes['黄色'] += 1
        elif 75 <= hue <= 165:
            votes['绿色'] += 1
        elif 193 <= hue <= 255:
            votes['蓝色'] += 1
    if votes:
        color, count = votes.most_common(1)[0]
        if count >= 24 * 24 * .52:
            return color
    return None


class LocalSpeech:
    def __init__(self):
        self.path = Path(os.getenv('VOSK_MODEL_PATH') or ROOT / '.models' / MODEL_NAME)
        self.model = None
        self.lock = Lock()
        self.failed = False

    @property
    def available(self):
        return not self.failed and (self.path / 'am/final.mdl').is_file() and find_spec('vosk') is not None

    def recognize(self, pcm, *, grammar=None):
        if not self.available:
            raise ValueError('本机离线语音未就绪，可使用教师代录。')
        if len(pcm) % 2 or not 1600 <= len(pcm) <= 256000:
            raise ValueError('请录制 0.05 到 8 秒的单声道语音。')
        with self.lock:
            try:
                from vosk import KaldiRecognizer, Model, SetLogLevel
                if self.model is None:
                    SetLogLevel(-1)
                    self.model = Model(str(self.path))
            except Exception as exc:
                self.failed = True
                raise ValueError('中文语音模型载入失败，请使用教师代录。') from exc
            recognizer = (KaldiRecognizer(self.model, 16000, json.dumps(grammar, ensure_ascii=False))
                          if grammar else KaldiRecognizer(self.model, 16000))
            words = []
            for offset in range(0, len(pcm), 8000):
                if recognizer.AcceptWaveform(pcm[offset:offset + 8000]):
                    words.append(json.loads(recognizer.Result()).get('text', ''))
            words.append(json.loads(recognizer.FinalResult()).get('text', ''))
            return ''.join(words).replace(' ', '')
