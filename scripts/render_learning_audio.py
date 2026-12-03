"""Build the embedded Mandarin book, question, hint and feedback pack."""

import argparse
import io
from itertools import product
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import wave
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from desktopcat.child_hints import hint_request
from desktopcat.education import (FIRST_CORRECT_FEEDBACK, HINTED_CORRECT_FEEDBACK, RETRY_PREFIX, SKILL_TOPICS, TOPICS,
                                  UNCLEAR_FEEDBACK, addition_prompts, make_card, solution_feedback)
from desktopcat.learning_materials import NARRATION_PACK, PAGES, narration_key
from desktopcat.safety import review_output


def narration_lines():
    texts = {UNCLEAR_FEEDBACK, FIRST_CORRECT_FEEDBACK, HINTED_CORRECT_FEEDBACK}
    books = {text for _, story, line, _ in PAGES.values() for text in (story, line)}
    # Retain every five-by-five addition prompt so older in-progress cards can still be read aloud.
    for left, right in product(range(1, 6), repeat=2):
        question, hint = addition_prompts(left, right)
        texts.update((question, RETRY_PREFIX + hint, solution_feedback(str(left + right))))
    for topic in TOPICS:
        skills = [None, *(skill for skill, primary in SKILL_TOPICS.items() if topic == primary)]
        # 270 steps cover the number-card cycle and the shorter scenario rotations.
        for index, transfer, young, skill in product(range(270), (True, False), (True, False), skills):
            card = make_card(topic, index, transfer, practice=skill, young=young)
            fallback = RETRY_PREFIX + card['hint']
            texts.update((card['question'], fallback, solution_feedback(card['answer'])))
            incorrect = next(choice for choice in card['choices'] if choice != card['answer'])
            if item := hint_request({**card, 'feedback': fallback}, incorrect):
                texts.update(item[1].values())
    return books | {review_output(text)[1] for text in texts}


def build(model, target):
    import numpy as np
    import sherpa_onnx
    from scipy.signal import resample_poly

    voices = sherpa_onnx.OfflineTtsKokoroModelConfig(
        model=str(model / 'model.int8.onnx'), voices=str(model / 'voices.bin'), tokens=str(model / 'tokens.txt'),
        data_dir=str(model / 'espeak-ng-data'),
        lexicon=','.join(str(model / file) for file in ('lexicon-us-en.txt', 'lexicon-zh.txt')))
    config = sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(kokoro=voices, num_threads=2))
    if not config.validate():
        raise ValueError('请指定完整的 Kokoro 中文 int8 模型目录')
    engine = sherpa_onnx.OfflineTts(config)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='learning-audio-', dir=target.parent) as folder:
        output = Path(folder) / target.name
        with ZipFile(output, 'w') as archive:
            for text in sorted(narration_lines()):
                spoken = re.sub(r'10|[0-9]', lambda match: '零一二三四五六七八九十'[int(match[0])], text)
                audio = engine.generate(spoken, sid=3, speed=.91)
                if audio.sample_rate != 24000 or len(audio.samples) < 2400:
                    raise ValueError(f'朗读音频为空或格式异常 · {text}')
                samples = resample_poly(audio.samples, 2, 3)
                pcm = (np.clip(samples, -1, 1) * 32767).astype('<i2')
                if not np.any(pcm):
                    raise ValueError(f'朗读音频无声音 · {text}')
                result = io.BytesIO()
                with wave.open(result, 'wb') as clip:
                    clip.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                    clip.writeframes(pcm.tobytes())
                archive.writestr(ZipInfo(narration_key(text)), result.getvalue(), ZIP_DEFLATED)
                print(text, flush=True)
        output.replace(target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('model', type=Path)
    parser.add_argument('--out', type=Path, default=NARRATION_PACK)
    arguments = parser.parse_args()
    build(arguments.model, arguments.out)
