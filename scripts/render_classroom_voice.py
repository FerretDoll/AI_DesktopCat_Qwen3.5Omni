"""Render the reviewed Mandarin classroom lines with Qwen-Audio TTS."""

import argparse
import asyncio
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import wave

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktopcat import companion, safety
from desktopcat.synthesis import synthesis_settings, synthesize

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
    audio = await synthesize(http, endpoint, key, model, voice, LINES[name], direction(name))
    return classroom_wav(audio)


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
