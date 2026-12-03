"""Install the verified local Mandarin ASR and optional voiceprint models."""

import argparse
import hashlib
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

MODEL = 'vosk-model-small-cn-0.22'
DIGEST = '3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba'
DIRECTORY = Path(__file__).resolve().parents[1] / '.models'
VOICEPRINT_ASSETS = (
    ('eres2netv2-zh.onnx',
     'https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/'
     '3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx',
     'eda0bf86422a9725a3523d5a1d3d75dedf340664e0ba65cfc1c7b2a78b6cf0b5'),
    ('convtasnet-16k.onnx',
     'https://huggingface.co/Unbakedcookie/live-translator-models/resolve/'
     '50473df5681764ebdef107dd78f7d21da66c28a7/separation-convtasnet.zip',
     'cac8af049a9e040684854590ce730b8befd32f4caeae5d58903aca53a3e73831'),
)


def download(url, target, expected):
    with urllib.request.urlopen(url, timeout=90) as response, target.open('wb') as output:
        shutil.copyfileobj(response, output)
    with target.open('rb') as source:
        if hashlib.file_digest(source, 'sha256').hexdigest() != expected:
            raise SystemExit('模型校验失败，请重新运行。')


def install_asr():
    target = DIRECTORY / MODEL
    if (target / 'am/final.mdl').is_file():
        print(f'离线中文模型已就绪：{target}')
        return
    DIRECTORY.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DIRECTORY) as temporary:
        work = Path(temporary)
        archive = work / 'model.zip'
        print('正在下载约 44 MB 的离线中文模型…', flush=True)
        download(f'https://alphacephei.com/vosk/models/{MODEL}.zip', archive, DIGEST)
        with zipfile.ZipFile(archive) as package:
            package.extractall(work)
        (work / MODEL).rename(target)
    print(f'已就绪：{target}')


def install_voiceprint():
    target = DIRECTORY / 'voiceprint'
    target.mkdir(parents=True, exist_ok=True)
    for name, url, digest in VOICEPRINT_ASSETS:
        destination = target / name
        if destination.is_file():
            continue
        with tempfile.TemporaryDirectory(dir=target) as temporary:
            downloaded = Path(temporary) / name
            print(f'正在下载 {name}…', flush=True)
            download(url, downloaded, digest)
            if name.startswith('convtasnet'):
                with zipfile.ZipFile(downloaded) as package:
                    for notice in ('LICENCE.txt', 'NOTICE.txt'):
                        (target / notice).write_bytes(package.read(notice))
                    downloaded = Path(package.extract('model.onnx', temporary))
            downloaded.replace(destination)
    print(f'本机声纹与双人分离模型已就绪：{target}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--voiceprint', action='store_true', help='同时安装本机声纹和双人语音分离模型')
    options = parser.parse_args()
    install_asr()
    if options.voiceprint:
        install_voiceprint()


if __name__ == '__main__':
    main()
