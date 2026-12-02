"""Formatting shared by the robot's spoken replies and classroom narration."""

NATURAL_SPEECH = '说话自然温和，不要使用“喵”等猫叫拟声词或刻意卖萌口癖。'

VOICE_STYLE = (
    NATURAL_SPEECH +
    '每次都按可以直接朗读的口语作答。用声音表达亲切，用逗号停顿，用句号、问号或感叹号收尾。'
    '例如说“你好呀！”，或“我们一起数三到五只小猫。”'
    '不要写或念波浪号，复述原话时也要省去拖音符号。数字范围用“到”连接。'
)


class SpokenText:
    """Remove decorative tildes, preserving ranges even across streamed chunks."""

    def __init__(self):
        self.after_number = False
        self.range_pending = False

    def feed(self, text):
        out = []
        for char in text:
            if char == '喵':
                continue
            if char in '～~〜':
                self.range_pending = self.after_number
                continue
            if char not in ' \t':
                number = char.isdecimal() or char in '零〇一二两三四五六七八九十百千万亿'
                if number and self.range_pending:
                    out.append('到')
                self.after_number = number
                self.range_pending = False
            out.append(char)
        return ''.join(out)


def spoken_text(text):
    return SpokenText().feed(text)


class ReplyCaptions:
    def __init__(self):
        self.streams = {}

    def clean(self, event):
        kind = event.get('type')
        if kind == 'response.done':
            response_id = event.get('response_id') or (event.get('response') or {}).get('id', '')
            self.streams.pop(response_id, None)
            self.streams.pop('', None)
        elif kind in ('response.audio_transcript.delta', 'response.text.delta'):
            if isinstance(event.get('delta'), str):
                channels = self.streams.setdefault(event.get('response_id') or '', {})
                if kind not in channels:
                    channels[kind] = SpokenText()
                event['delta'] = channels[kind].feed(event['delta'])
        elif kind in ('response.audio_transcript.done', 'response.text.done'):
            for field in ('text', 'transcript'):
                if isinstance(event.get(field), str):
                    event[field] = spoken_text(event[field])
