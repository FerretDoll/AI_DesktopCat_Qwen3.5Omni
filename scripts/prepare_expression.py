"""Install the verified OpenCV Zoo models used by local expression recognition."""

import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen


DIRECTORY = Path(__file__).resolve().parents[1] / '.models'
BASE = 'https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models'
ASSETS = (
    ('face_detection_yunet', 'face_detection_yunet_2023mar.onnx', 232589,
     '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'),
    ('facial_expression_recognition', 'facial_expression_recognition_mobilefacenet_2022july.onnx', 4791892,
     '4f61307602fc089ce20488a31d4e4614e3c9753a7d6c41578c854858b183e1a9'),
)


def main():
    DIRECTORY.mkdir(exist_ok=True)
    for folder, filename, size, expected in ASSETS:
        target = DIRECTORY / filename
        if (target.is_file() and target.stat().st_size == size
                and hashlib.sha256(target.read_bytes()).hexdigest() == expected):
            print(f'已校验 {filename}')
            continue
        with urlopen(f'{BASE}/{folder}/{filename}', timeout=45) as response:
            binary = response.read(size + 1)
        if len(binary) != size or hashlib.sha256(binary).hexdigest() != expected:
            raise RuntimeError(f'模型大小或 SHA-256 校验失败 · {filename}')
        with NamedTemporaryFile(dir=DIRECTORY, delete=False) as output:
            staged = Path(output.name)
            try:
                output.write(binary)
                output.flush()
                os.fsync(output.fileno())
                os.replace(staged, target)
            finally:
                staged.unlink(missing_ok=True)
        print(f'已安装并校验 {filename}')


if __name__ == '__main__':
    main()
