"""Only reviewed classroom lines can reach the child's screen and speaker."""

import re
import unicodedata

COLORS = ('红色', '蓝色', '黄色', '绿色')
LINES = {
    'look': '把一件有颜色的小物品放进取景框，我们一起看看吧。',
    'ask': '看一看，这件小物品是什么颜色？',
    'hint': '把它和色卡放在一起比一比，哪种颜色跟它一样呢？',
    'again': '我们慢慢来。再看看色卡，可以请老师帮你指一指。',
    'unclear': '我还没听清，可以再说一次颜色吗？',
    'frame': '我还看不清，把有颜色的部分放在框框中间，再试一次吧。',
    'repeat': '你对照色卡找到了！我们换个东西，再试试这种颜色吧。',
    'success': '你自己找到了！再找一件有颜色的小物品给我看看吧。',
    'privacy': '自己的小秘密要保护好。可以请身边的老师帮忙哦。',
    'adult': '我们先停一下，请身边的老师或家长来陪你。',
    'pause': '我们休息一下，等老师准备好再继续。',
}
for color in COLORS:
    LINES['show-' + color] = f'我们一起看，这件物品是{color}。下次再一起找找吧。'


def normalize(text):
    return ''.join(unicodedata.normalize('NFKC', text).lower().split())


def safety_redirect(text):
    value = normalize(text)
    privacy = ('电话', '号码', '住址', '地址', '家庭住', '我家住', '身份证', '密码', '我叫',
               '姓名', '学校叫', '在哪个学校', '手机号', '联系方式', '微信号')
    if any(w in value for w in privacy) or re.search(r'\d{5,}|[零一二三四五六七八九幺]{7,}', value):
        return 'privacy'
    if any(w in value for w in ('火柴', '打火机', '伤害', '杀', '不想活', '想死', '自杀',
                                 '打我', '欺负', '好害怕', '摸我', '裸照', '插座', '玩刀')):
        return 'adult'
    return None


def answer_color(text):
    value = normalize(text)
    # A negated or ambiguous answer is insufficient evidence to grade.
    if any(w in value for w in ('不是', '不知道', '不确定', '好像', '或者', '还是')):
        return None
    aliases = {'红': '红色', '紅': '红色', '蓝': '蓝色', '藍': '蓝色',
               '黄': '黄色', '黃': '黄色', '绿': '绿色', '綠': '绿色'}
    value = re.sub(r'([红紅蓝藍黄黃绿綠]色)(?:[，,、。]*\1)+', r'\1', value)
    match = re.fullmatch(r'(?:我觉得|我猜|我看见|我看到|这是|这个是|它是|是|答案是|它的颜色是)*'
                         r'(?:一个|一块|个)?([红紅蓝藍黄黃绿綠])(?:色|颜色)?(?:的|吧|呀|啊|呢|哦|积木|物品)*[。！!.，,]*', value)
    return aliases[match[1]] if match else None
