"""Local model settings shared by the settings page and the cloud clients."""
import hashlib
import io
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web
from dotenv import dotenv_values
from dotenv.parser import parse_stream

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / 'upload_facial_expression/integrated/server/.env'
SETTINGS_FILE = web.AppKey('ai_settings_file', Path)
REALTIME_MODEL = 'qwen3.8-omni-flash-realtime'
REALTIME_PATH = '/api-ws/v1/realtime'
TTS_PATH = '/api/v1/services/audio/tts/SpeechSynthesizer'
TTS_MODEL = 'qwen-audio-3.1-tts-flash'
TTS_VOICE = 'longjielidou_v3.1'
COMPAT_BASE = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
BEIJING_SUFFIX = '.cn-beijing.maas.aliyuncs.com'
PUBLIC_HOSTS = {'dashscope.aliyuncs.com', 'dashscope-intl.aliyuncs.com'}
GROUPS = [
    ('access', '连接凭据', '各项服务默认使用百炼通用密钥。也可以在对应服务中单独指定密钥。', [
        ('DASHSCOPE_API_KEY', '百炼 API Key', ''),
        ('DASHSCOPE_WORKSPACE_ID', '北京业务空间 ID', '可选，填写后优先使用空间专属地址'),
    ]),
    ('classroom', '课堂实时对话', '用于互动课堂里的视频对话。保存后，下次通话生效。', [
        ('CLASSROOM_REALTIME_MODEL', '实时模型', REALTIME_MODEL),
        ('CLASSROOM_REALTIME_VOICE', '回复音色', '默认龙杰力豆童声，也可填写 Omni 音色'),
        ('CLASSROOM_REALTIME_ASR', '语音转写模型', 'qwen3-asr-flash-realtime'),
        ('CLASSROOM_REALTIME_URL', '实时 WebSocket 地址', '留空沿用已配置的实时地址，默认百炼北京接口'),
        ('CLASSROOM_REALTIME_API_KEY', '课堂专用 API Key', ''),
    ]),
    ('voice', '语音合成', '密钥和接口用于视频对话的童声、课件配音。课件的模型与音色在重新生成时生效。', [
        ('QWEN_TTS_MODEL', '合成模型', TTS_MODEL),
        ('QWEN_TTS_VOICE', '配音音色', TTS_VOICE),
        ('QWEN_TTS_URL', '语音合成 HTTP 地址', '自动选择百炼北京接口'),
        ('QWEN_TTS_API_KEY', '配音专用 API Key', ''),
    ]),
    ('realtime', 'Wi-Fi 机器人实时语音', '用于原版 Wi-Fi 机器人的语音对话。保存并重启 Wi-Fi 服务后生效。', [
        ('QWEN_REALTIME_MODEL', '实时模型', 'qwen3.5-omni-plus-realtime'),
        ('QWEN_REALTIME_VOICE', '回复音色', 'Sunnybobi'),
        ('QWEN_REALTIME_TRANSCRIPTION_MODEL', '语音转写模型', 'gummy-realtime-v1'),
        ('QWEN_REALTIME_WS_URL', '实时 WebSocket 地址', 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime'),
        ('QWEN_REALTIME_API_KEY', '实时语音专用 API Key', ''),
    ]),
    ('robot', '机器人图文与情绪', '原版 Wi-Fi 机器人的多模态回复、图像理解、文字分析与情绪判断共用这个兼容接口。重启原版服务后生效。', [
        ('DASHSCOPE_COMPAT_BASE', 'OpenAI 兼容 API 基础地址', COMPAT_BASE),
        ('QWEN_COMPAT_API_KEY', '兼容接口专用 API Key', ''),
        ('QWEN_OMNI_MODEL', '多模态对话模型', 'qwen3-omni-flash'),
        ('QWEN_OMNI_VOICE', '多模态回复音色', 'Mochi'),
        ('QWEN_VISION_MODEL', '图像理解模型', 'qwen-vl-plus'),
        ('QWEN_TEXT_MODEL', '文字分析模型', 'qwen-plus'),
        ('QWEN_MODEL', '情绪判断模型', 'qwen-turbo'),
    ]),
]
FIELDS = {name: (label, hint) for _, _, _, group in GROUPS for name, label, hint in group}
URLS = {'CLASSROOM_REALTIME_URL', 'QWEN_TTS_URL', 'QWEN_REALTIME_WS_URL', 'DASHSCOPE_COMPAT_BASE'}
SECRETS = {name for name in FIELDS if name.endswith('API_KEY')}
MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,191}')
SPACE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
NO_STORE = {'Cache-Control': 'no-store'}


def trusted_host(host):
    return host in PUBLIC_HOSTS or (host.endswith(BEIJING_SUFFIX) and
                                    SPACE_ID.fullmatch(host[:-len(BEIJING_SUFFIX)]) is not None)


def read_values(path, environ=None, names=FIELDS):
    env = os.environ if environ is None else environ
    values = dotenv_values(path) if path.is_file() else {}
    return {name: str(env.get(name, values.get(name)) or '').strip() for name in names}


def validate(name, value):
    label = FIELDS[name][0]
    if not isinstance(value, str) or len(value) > 2048 or (value and not value.isprintable()):
        raise ValueError(f'{label} 的格式无效')
    if not value:
        return
    if value != value.strip() or '${' in value:
        raise ValueError(f'{label} 含有无效字符')
    if name in SECRETS:
        if not value.isascii() or any(c.isspace() for c in value):
            raise ValueError(f'{label} 含有无效字符')
    elif name in URLS:
        try:
            url = urlsplit(value.replace('{WorkspaceId}', 'workspace') if name != 'DASHSCOPE_COMPAT_BASE' else value)
            host, port = url.hostname or '', url.port
        except ValueError:
            raise ValueError(f'{label} 无效') from None
        if not host or url.username is not None or url.password is not None or url.query or url.fragment or '\\' in value or any(c.isspace() for c in value):
            raise ValueError(f'{label} 请填写不含凭据或查询参数的地址')
        if name == 'DASHSCOPE_COMPAT_BASE':
            if url.scheme != 'https' and not (url.scheme == 'http' and host in ('localhost', '127.0.0.1', '::1')):
                raise ValueError('兼容接口请使用 HTTPS 或本机 HTTP 地址')
        else:
            is_tts = name == 'QWEN_TTS_URL'
            if (url.scheme != ('https' if is_tts else 'wss') or port not in (None, 443)
                    or not trusted_host(host) or url.path.rstrip('/') != (TTS_PATH if is_tts else REALTIME_PATH)):
                raise ValueError(f'{label} 请填写百炼的完整官方接口地址')
    elif name == 'DASHSCOPE_WORKSPACE_ID':
        if not SPACE_ID.fullmatch(value):
            raise ValueError('业务空间 ID 格式无效')
    elif not MODEL_ID.fullmatch(value):
        raise ValueError(f'{label} 请填写接口使用的模型或音色 ID')


def read_source(path):
    return path.read_bytes() if path.exists() else b''


def revision(source):
    return hashlib.sha256(source).hexdigest()


def snapshot(path):
    source = read_source(path)
    values = read_values(path)
    groups = []
    for ident, title, description, group in GROUPS:
        fields = []
        for name, label, hint in group:
            value = values[name]
            field = dict(name=name, label=label, placeholder=hint, secret=name in SECRETS,
                         configured=bool(value), managed=name in os.environ)
            if name not in SECRETS:
                # Old manually configured URLs can contain credentials or signed queries.
                try:
                    validate(name, value)
                    if value and any(values[k] and values[k] in value for k in SECRETS):
                        raise ValueError()
                    field['value'] = value
                except ValueError:
                    field.update(value='', hidden_value=True)
            fields.append(field)
        groups.append(dict(id=ident, title=title, description=description, fields=fields))
    return dict(revision=revision(source), groups=groups)


def save(path, version, changes):
    if not isinstance(changes, dict) or not changes.keys() <= FIELDS.keys():
        raise ValueError('设置中有未知字段')
    source = read_source(path)
    if version != revision(source):
        raise web.HTTPConflict(text='设置已被修改，请重新载入后再编辑。', headers=NO_STORE)
    for name, value in changes.items():
        if name in os.environ:
            raise ValueError(f'{FIELDS[name][0]} 由启动环境管理')
        if value is None and name in SECRETS:
            continue
        validate(name, value)
        if name in SECRETS and not value:
            raise ValueError('清除密钥请使用清除选项')
    if not changes:
        return
    base = 'DASHSCOPE_COMPAT_BASE'
    key = 'QWEN_COMPAT_API_KEY'
    # An explicit empty dedicated credential disables a custom gateway without
    # redirecting the general DashScope credential to it.
    write_empty_key = False
    if base in changes or key in changes:
        existing = read_values(path)
        target = urlsplit(changes.get(base, existing[base]) or COMPAT_BASE)
        old = urlsplit(existing[base] or COMPAT_BASE)
        official = trusted_host(target.hostname or '') and target.port in (None, 443) and target.scheme == 'https'
        if not official and target.netloc != old.netloc and not changes.get(key):
            raise ValueError('请为自定义兼容接口填写该地址专用的 API Key')
        write_empty_key = not official and key in changes and changes[key] is None
        if official and base in changes and not existing[key] and key not in os.environ:
            changes.setdefault(key, None)
    # Keep unrelated settings and comments, including multiline dotenv entries.
    original = source.decode('utf-8')
    lines = [entry.original.string for entry in parse_stream(io.StringIO(original)) if entry.key not in changes]
    content = ''.join(lines)
    if content and not content.endswith('\n'):
        content += '\n'
    for name, value in changes.items():
        if name == key and write_empty_key:
            content += f"{name}=''\n"
        elif value:
            escaped = value.replace('\\', '\\\\').replace("'", "\\'")
            content += f"{name}='{escaped}'\n"
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            staged = Path(temp.name)
            temp.write(content.encode())
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


async def settings_page(request):
    raise web.HTTPFound('/?modal=settings', headers=NO_STORE)


async def settings_api(request):
    path = request.app[SETTINGS_FILE]
    if request.method == 'PATCH':
        if request.content_type != 'application/json':
            raise web.HTTPUnsupportedMediaType(headers=NO_STORE)
        try:
            data = await request.json()
            if not isinstance(data, dict):
                raise ValueError('请求格式无效')
            save(path, data.get('revision'), data.get('changes'))
            if {'CLASSROOM_REALTIME_VOICE', 'QWEN_TTS_VOICE'} & data['changes'].keys():
                from .embodied import EMBODIED_SERVICE
                service = request.app.get(EMBODIED_SERVICE)
                if service:
                    service.reload_voice()
        except ValueError as exc:
            return web.json_response({'error': str(exc)}, status=400, headers=NO_STORE)
    return web.json_response(snapshot(path), headers=NO_STORE)


def register(app, path=None):
    app[SETTINGS_FILE] = path or ENV_PATH
    app.router.add_get('/settings', settings_page)
    app.router.add_get('/static/ai-settings.html', settings_page)
    app.router.add_get('/api/ai-settings', settings_api)
    app.router.add_patch('/api/ai-settings', settings_api)
