"""Build the distributable device, firmware and remote portal source ZIP."""

import argparse
import json
from pathlib import Path
import re
from shutil import copyfileobj
import stat
from subprocess import CalledProcessError, check_output
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = 'ZhituHuiban'
FIRMWARE = Path('upload_facial_expression')
SERVER = FIRMWARE / 'integrated/server'
ENV_SAMPLE = SERVER / '.env.example'
WIFI_SAMPLE = FIRMWARE / 'integrated/wifi_config.example.h'
WECHAT_PROJECT = Path('miniprogram/project.config.json')
REQUIREMENTS = {'requirements.txt', 'requirements-classroom.txt', 'requirements-storage.txt',
                'requirements-usb-vision.txt'}
TOP_LEVEL = REQUIREMENTS | {'.gitignore', '3Dprint.3mf', 'LICENSE', 'README.md', 'LOCAL_CONFIG.md', 'USB_TESTING.md',
                            'usb_test_server.py', 'start_usb_test.command', 'configure_parent_pin.command'}
PUBLIC_DOCS = {'小猫的本地语音.md', '项目代码架构.md', '系统功能说明文档.md'}
SCRIPTS = {'build_deployment.py', 'export_twin.py', 'flash_usb_firmware.sh', 'generate_aruco_cards.py',
           'prepare_speech.py', 'render_classroom_voice.py', 'render_learning_audio.py', 'child_hint_data.py',
           'train_child_hint_selector.py', 'evaluate_expression.py', 'prepare_expression.py',
           'evaluate_visual_map.py', 'train_spectral_scene.py'}
TREE_SUFFIXES = {
    'desktopcat': {'.py'},
    'miniprogram': {'.js', '.json', '.wxml', '.wxss'},
    'tests': {'.py', '.mjs', '.js'},
    'web': {'.css', '.glb', '.html', '.js', '.png', '.svg', '.wav', '.webp'},
}
FIRMWARE_SUFFIXES = {'.csv', '.h', '.ino', '.jpg', '.md', '.mp4', '.py', '.task', '.txt'}
PRIVATE_NAMES = re.compile(r'(^|[._-])(private|secrets?|credentials?)([._-]|$)|(^|\.)local(\.|$)', re.I)
BUILD_FOLDERS = {'__pycache__', 'node_modules', 'miniprogram_npm'}
ASSETS = {'desktopcat/assets/learning-audio/mandarin.zip', 'desktopcat/assets/learning-audio/README.md',
          'desktopcat/assets/learning-audio/LICENSE', 'desktopcat/assets/report-font/NotoSansSC-Regular.ttf',
          'desktopcat/assets/report-font/README.md', 'desktopcat/assets/report-font/OFL.txt'}
REQUIRED = TOP_LEVEL | ASSETS | {
    ENV_SAMPLE.as_posix(), WIFI_SAMPLE.as_posix(), WECHAT_PROJECT.as_posix(),
    'desktopcat/education.py', 'desktopcat/remote_server.py', 'web/embodied.html', 'web/remote.html',
    'web/learning-materials.js', 'web/materials/kite-story.png', 'web/twin/printed.glb',
    'miniprogram/pages/index/index.wxml', 'miniprogram/services/remote.js',
    'upload_facial_expression/integrated/integrated.ino', 'upload_facial_expression/data/anim1/0001.jpg',
    (SERVER / 'models/hand_landmarker.task').as_posix(),
}


def include(path, tracked):
    if path == ENV_SAMPLE or path.as_posix() in TOP_LEVEL:
        return True
    if any(part.startswith('.') or part in BUILD_FOLDERS or PRIVATE_NAMES.search(part) for part in path.parts):
        return False
    if path.as_posix() in ASSETS:
        return True
    folder = path.parts[0]
    if folder in TREE_SUFFIXES:
        return path.suffix in TREE_SUFFIXES[folder]
    if path.parent == Path('scripts'):
        return path.name in SCRIPTS
    if path.parent == Path('docs'):
        return path.name in PUBLIC_DOCS
    if path.is_relative_to('docs/images'):
        return tracked
    return tracked and path.is_relative_to(FIRMWARE) and path.suffix in FIRMWARE_SUFFIXES


def git_paths(*options):
    raw = check_output(['git', 'ls-files', '-z', *options], cwd=ROOT)
    return {Path(raw_path.decode('utf-8')) for raw_path in raw.split(b'\0') if raw_path}


def validate_templates():
    env_lines = (ROOT / ENV_SAMPLE).read_text(encoding='utf-8').splitlines()
    if any(line.partition('=')[2].strip() and line.strip() != 'ASR_DEBUG_RAW=0'
           for line in env_lines if not line.lstrip().startswith('#')):
        raise ValueError(f'{ENV_SAMPLE} 必须使用空白配置模板')
    wifi = (ROOT / WIFI_SAMPLE).read_text(encoding='utf-8')
    for name in ('CAT_WIFI_SSID', 'CAT_WIFI_PASS', 'CAT_SERVER_HOST'):
        if re.findall(rf'^\s*#define\s+{name}\s+(\S[^\n]*)', wifi, re.M) != ['""']:
            raise ValueError(f'{WIFI_SAMPLE} 必须使用空白配置模板')
    if json.loads((ROOT / WECHAT_PROJECT).read_text(encoding='utf-8')).get('appid') != 'touristappid':
        raise ValueError(f'{WECHAT_PROJECT} 必须使用游客 AppID')


def build(destination):
    tracked = git_paths('--cached')
    candidates = tracked | git_paths('--others', '--exclude-standard')
    files = []
    for path in sorted(candidates, key=Path.as_posix):
        source = ROOT / path
        if include(path, path in tracked) and source.is_file() and source.resolve() == source:
            files.append(path)
    missing = REQUIRED.difference(path.as_posix() for path in files)
    if missing:
        raise ValueError('部署文件缺失 · ' + '、'.join(sorted(missing)))
    validate_templates()

    destination = destination.absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='deployment-', dir=destination.parent) as folder:
        staged = Path(folder) / destination.name
        with ZipFile(staged, 'w') as archive:
            for path in files:
                source = ROOT / path
                info = ZipInfo(f'{PACKAGE}/{path.as_posix()}')
                info.compress_type = ZIP_DEFLATED
                permission = 0o755 if source.stat().st_mode & stat.S_IXUSR else 0o644
                info.external_attr = (stat.S_IFREG | permission) << 16
                with source.open('rb') as content, archive.open(info, 'w') as member:
                    copyfileobj(content, member)
        staged.replace(destination)
    return len(files)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=ROOT / 'dist/知途慧伴_部署包.zip')
    args = parser.parse_args()
    try:
        count = build(args.out)
    except (OSError, ValueError, CalledProcessError) as exc:
        parser.exit(1, f'{exc}\n')
    print(f'{args.out.absolute()} · {count} 个文件')
