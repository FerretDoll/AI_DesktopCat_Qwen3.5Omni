"""Render the reviewed Mandarin classroom lines with Qwen-Audio 3.1 TTS Plus."""

import argparse
import asyncio
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
import wave

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktopcat import ai_settings, companion, safety

SAMPLE_RATE = 16000
STYLE = '你在为一只温柔好奇的小猫配音。用自然、轻快的普通话，像和面前一个小朋友说悄悄话，字音清楚，亲切带笑。'
LINES = {**safety.LINES, **companion.LINES}


def direction(key):
    if key == 'chat-song':
        return ('你是一只爱唱歌的小猫。请用轻盈明亮的声音，清唱这首两句的原创中文儿歌。'
                '中速四拍，有可以跟唱的旋律，歌词一字一音，每句第七字延长。'
                '两句简谱是 1 3 2 4 3 2 5，4 3 2 1 3 2 1。直接唱歌词。')
    if key.startswith('chat-poem'):
        return STYLE + '先轻轻报出题目和诗人，再慢半拍吟诵，每行留一点气口。'
    if key in ('privacy', 'adult', 'pause', 'again', 'chat-bye'):
        return STYLE + '放慢一点，语气平和，让对方觉得安心。'
    if 'hint' in key or key in ('ask', 'look', 'unclear', 'chat-riddle'):
        return STYLE + '像一起发现了一个小线索，问句末尾轻轻扬起，给对方思考的余地。'
    return STYLE + '跟着句意自然停顿，在发现和鼓励的词上带出一点惊喜。'


def classroom_wav(data):
    with wave.open(io.BytesIO(data)) as clip:
        if (clip.getnchannels(), clip.getsampwidth(), clip.getframerate()) != (1, 2, SAMPLE_RATE):
            raise ValueError('语音格式应为 16 kHz、16 位、单声道 WAV')
        frames = clip.getnframes()
        # The service may use a streaming WAV header with a placeholder length.
        pcm = clip.readframes(min(frames, len(data) // 2))
        if frames < 0x3fff0000 and len(pcm) != frames * 2:
            raise ValueError('音频下载不完整')
        if len(pcm) < SAMPLE_RATE * 2 // 5 or len(pcm) % 2 or not any(pcm):
            raise ValueError('音频为空或太短')
    result = io.BytesIO()
    with wave.open(result, 'wb') as wav:
        wav.setparams((1, 2, SAMPLE_RATE, 0, 'NONE', 'not compressed'))
        wav.writeframes(pcm)
    return result.getvalue()


async def render(http, endpoint, key, model, voice, name):
    body = {'model': model, 'input': {
        'text': LINES[name], 'voice': voice, 'instruction': direction(name),
        'format': 'wav', 'sample_rate': SAMPLE_RATE, 'seed': 42,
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
    return classroom_wav(data)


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
    voice = cfg['QWEN_TTS_VOICE'] or ai_settings.TTS_VOICE
    return endpoint, key, model, voice


async def generate(output, names):
    settings = synthesis_settings()
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output, prefix='.qwen-') as temp:
        staged = Path(temp)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as http:
            # Small batches stay within the voice service's concurrency limit.
            for index in range(0, len(names), 2):
                batch = names[index:index + 2]
                clips = await asyncio.gather(*(render(http, *settings, name) for name in batch))
                for name, clip in zip(batch, clips):
                    (staged / (name + '.wav')).write_bytes(clip)
                    print(name, flush=True)
        for name in names:
            (staged / (name + '.wav')).replace(output / (name + '.wav'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=ROOT / 'web/audio')
    parser.add_argument('--line', choices=LINES, action='append', help='只生成指定台词，可重复')
    args = parser.parse_args()
    try:
        asyncio.run(generate(args.out, list(dict.fromkeys(args.line or LINES))))
    except (ValueError, RuntimeError, aiohttp.ClientError, TimeoutError, wave.Error) as exc:
        # HTTP errors can carry a signed URL. Print only our own safe messages.
        parser.exit(1, (str(exc) if type(exc) in (RuntimeError, ValueError) else type(exc).__name__) + '\n')
