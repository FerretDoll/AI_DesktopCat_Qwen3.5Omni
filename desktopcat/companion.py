"""Offline activities. Every response has a matching local voice clip."""

import re

INTRO = 'chat-hello'
LINES = {
    INTRO: '喵，你好！我是知学侠。想听我唱支歌，还是一起玩成语接龙？',
    'chat-options': '我会唱儿歌、背唐诗、猜谜语，还会动耳朵。你想试哪个？',
    'chat-ears': '看我的耳朵！你能学我动一动吗？',
    'chat-nod': '好呀，我点点头。轮到你啦！',
    'chat-happy': '喵！跟你一起玩，我真开心。',
    'chat-riddle': '身穿花衣裳，喵喵轻声唱，胡须长又长。猜猜我是谁？',
    'chat-riddle-hint': '它有小爪子，会喵喵叫。再猜猜？',
    'chat-riddle-win': '猜对啦，是小猫！轮到你给我出题啦。',
    'chat-song': '小猫小猫，耳朵摇。看见星星，喵喵叫。',
    'chat-poem': '《静夜思》，李白。床前明月光，疑是地上霜。举头望明月，低头思故乡。',
    'chat-poem-next': '《春晓》，孟浩然。春眠不觉晓，处处闻啼鸟。夜来风雨声，花落知多少。',
    'chat-idiom': '来玩成语接龙！我说一心一意。你接一个“意”字开头的成语吧。',
    'chat-chain-end': '接得好！这一条龙完成啦。要再玩一轮吗？',
    'chat-bye': '好呀，我陪你休息一下。想玩了就叫我。',
    'chat-unclear': '我刚才没听清，你能再说一遍吗？',
}
# Each accepted answer is followed by the cat's idiom. The next turn
# must start with the final character the child actually heard.
CHAIN = {
    '意': {'意气风发': '发扬光大', '意味深长': '长年累月', '意想不到': '到此为止'},
    '大': {'大功告成': '成千上万', '大显身手': '手舞足蹈'},
    '月': {'月明星稀': '稀世之宝', '月下老人': '人山人海'},
    '止': {'止步不前': '前所未有'},
    '万': {'万事如意': None, '万紫千红': None},
    '蹈': {'蹈矩循规': None}, '宝': {'宝刀未老': None},
    '海': {'海阔天空': None}, '有': {'有声有色': None},
}
for first, options in CHAIN.items():
    LINES['chain-hint-' + first] = f'要从“{first}”字开始哦。可以试试“{next(iter(options))}”。'
    for play, reply in options.items():
        if reply:
            LINES['chain-' + play] = f'“{play}”，接上啦！我接“{reply}”。轮到你，从“{reply[-1]}”字开始。'


class Companion:
    def __init__(self):
        self.topic = ''
        self.first = ''

    def reply(self, text):
        value = re.sub(r'[\s，。？！、,.!?“”]', '', text)
        if not value:
            return 'chat-unclear', 'listening'
        if any(word in value for word in ('儿歌', '唱歌', '唱一', '唱首', '唱支')):
            self.topic = 'song'
            return 'chat-song', 'happy'
        if '春晓' in value or (self.topic == 'poem' and any(w in value for w in ('再来', '换一', '下一', '还有'))):
            self.topic = 'poem'
            return 'chat-poem-next', 'thinking'
        if any(word in value for word in ('诗', '静夜思', '李白')):
            self.topic = 'poem'
            return 'chat-poem', 'thinking'
        if '接龙' in value or '成语' in value and self.topic != 'chain':
            self.topic, self.first = 'chain', '意'
            return 'chat-idiom', 'excited'
        if '谜' in value:
            self.topic = 'riddle'
            return 'chat-riddle', 'thinking'
        for words, line, emotion in [
            (('耳朵',), 'chat-ears', 'excited'),
            (('点头',), 'chat-nod', 'listening'),
            (('开心', '高兴', '喜欢'), 'chat-happy', 'happy'),
            (('再见', '休息', '不玩了'), 'chat-bye', 'sleepy'),
            (('你好', '您好', '你是谁'), INTRO, 'happy'),
        ]:
            if any(w in value for w in words):
                self.topic = ''
                return line, emotion
        if self.topic == 'riddle':
            if '猫' in value:
                self.topic = ''
                return 'chat-riddle-win', 'happy'
            return 'chat-riddle-hint', 'listening'
        if self.topic == 'chain':
            options = CHAIN[self.first]
            play = next((w for w in options if w in value), None)
            if not play:
                return 'chain-hint-' + self.first, 'thinking'
            reply = options[play]
            if reply:
                self.first = reply[-1]
                return 'chain-' + play, 'happy'
            self.topic = ''
            return 'chat-chain-end', 'happy'
        return 'chat-options', 'listening'
