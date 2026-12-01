"""Install the verified small Chinese Vosk model once for offline classroom use."""

import hashlib
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

MODEL = 'vosk-model-small-cn-0.22'
DIGEST = '3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba'
DIRECTORY = Path(__file__).resolve().parents[1] / '.models'


def main():
    target = DIRECTORY / MODEL
    if (target / 'am/final.mdl').is_file():
        print(f'离线中文模型已就绪：{target}')
        return
    DIRECTORY.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DIRECTORY) as temporary:
        work = Path(temporary)
        archive = work / 'model.zip'
        print('正在下载约 44 MB 的离线中文模型…', flush=True)
        with urllib.request.urlopen(f'https://alphacephei.com/vosk/models/{MODEL}.zip', timeout=90) as response:
            with archive.open('wb') as output:
                shutil.copyfileobj(response, output)
        with archive.open('rb') as source:
            digest = hashlib.sha256()
            for block in iter(lambda: source.read(1 << 20), b''):
                digest.update(block)
        if digest.hexdigest() != DIGEST:
            raise SystemExit('模型校验失败，请重新运行。')
        with zipfile.ZipFile(archive) as package:
            package.extractall(work)
        (work / MODEL).rename(target)
    print(f'已就绪：{target}')


if __name__ == '__main__':
    main()
