"""DashScope speech synthesis used by the classroom and the offline voice renderer."""

import io
from urllib.parse import urlsplit
import wave

from . import ai_settings
from upload_facial_expression.integrated.server.spoken_text import spoken_text

CHILD_MODEL = 'qwen-audio-3.1-tts-flash'
CHILD_VOICES = {'longjielidou_v3.1': '龙杰力豆 · 男童声', 'longling_v3.1': '龙铃 · 女童声'}
CHILD_STYLE = '用自然、明亮的普通话和伙伴聊天，语气轻快，清楚地读出台词。'
PREVIEW_TEXT = '你好呀，我是小猫。我们一起玩吧！'


def _complete_wav(data, rate):
    try:
        with wave.open(io.BytesIO(data)) as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, rate):
                raise ValueError('配音服务返回了不支持的 WAV 格式')
            frames = source.getnframes()
            pcm = source.readframes(min(frames, len(data) // 2))
    except (EOFError, wave.Error) as exc:
        raise ValueError('配音服务没有返回有效的 WAV 音频') from exc
    # The downloaded stream may keep the service's near-2 GiB placeholder length.
    if not pcm or len(pcm) % 2 or (frames < 0x3fff0000 and len(pcm) != frames * 2):
        raise ValueError('配音下载不完整')
    result = io.BytesIO()
    with wave.open(result, 'wb') as clip:
        clip.setparams((1, 2, rate, 0, 'NONE', ''))
        clip.writeframes(pcm)
    return result.getvalue()


async def synthesize(http, endpoint, key, model, voice, text, instruction, *, fmt='wav', rate=16000):
    body = {'model': model, 'input': {
        'text': spoken_text(text), 'voice': voice, 'instruction': instruction,
        'format': fmt, 'sample_rate': rate, 'seed': 42,
    }}
    async with http.post(endpoint, json=body, headers={'Authorization': 'Bearer ' + key},
                         allow_redirects=False) as response:
        if response.status != 200:
            raise RuntimeError(f'千问语音合成请求失败，HTTP {response.status}')
        result = await response.json()
    url = result.get('output', {}).get('audio', {}).get('url')
    target = urlsplit(url or '')
    if target.scheme not in ('https', 'http') or not target.hostname or not target.hostname.endswith('.aliyuncs.com'):
        raise ValueError('服务没有返回有效的阿里云音频地址')
    # Signed download links are temporary and require no API key.
    async with http.get(target._replace(scheme='https').geturl(), allow_redirects=False) as response:
        if response.status != 200:
            raise RuntimeError(f'下载音频失败，HTTP {response.status}')
        data = await response.read()
    return _complete_wav(data, rate) if fmt == 'wav' else data


def synthesis_settings(path=None, environ=None):
    cfg = ai_settings.read_values(path or ai_settings.ENV_PATH, environ)
    key = cfg['QWEN_TTS_API_KEY'] or cfg['DASHSCOPE_API_KEY']
    if not key:
        raise ValueError('请在大模型设置中填写配音专用或通用 API Key')
    space = cfg['DASHSCOPE_WORKSPACE_ID']
    host = space + ai_settings.BEIJING_SUFFIX if space else 'dashscope.aliyuncs.com'
    if not space:
        previous = urlsplit(cfg['QWEN_REALTIME_WS_URL']).hostname or ''
        if previous.endswith(ai_settings.BEIJING_SUFFIX) and ai_settings.trusted_host(previous):
            host = previous
    endpoint = cfg['QWEN_TTS_URL'] or f'https://{host}{ai_settings.TTS_PATH}'
    if '{WorkspaceId}' in endpoint:
        if not space:
            raise ValueError('请填写配音接口使用的业务空间 ID')
        endpoint = endpoint.replace('{WorkspaceId}', space)
    ai_settings.validate('QWEN_TTS_URL', endpoint)
    model = cfg['QWEN_TTS_MODEL'] or ai_settings.TTS_MODEL
    voice = cfg['QWEN_TTS_VOICE'] or ('longanlingxin_v3.1' if model == 'qwen-audio-3.1-tts-plus' else ai_settings.TTS_VOICE)
    return endpoint, key, model, voice
