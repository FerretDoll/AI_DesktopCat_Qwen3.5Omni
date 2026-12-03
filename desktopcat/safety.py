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

VISITOR_PRIVACY_REPLY = '这是小伙伴的秘密哦，我不能告诉别人。我们聊点别的吧！'


def normalize(text):
    return ''.join(unicodedata.normalize('NFKC', text).lower().split())


_CONTACT = r'(?:固定电话|电话号码|电话|手机号码?|手机号|(?:联系)?号码|联系方式|微信(?:号|账号)|身份证(?:号码?)?|密码)'
_HOME = r'(?:家庭(?:住址|地址)|家里的?(?:住址|地址)|住址|地址)'
_PERSON = r'(?:主人|孩子|伙伴|小朋友|[我他她你](?:家(?:里)?|爸爸|妈妈|同学|的主人)?)'
_SUBJECT = r'(?:主人|孩子|伙伴|小朋友|你的主人|[我他她](?:家(?:里)?|爸爸|妈妈|同学)?)'
_FIELD = rf'(?:{_CONTACT}|{_HOME}|(?:真实)?姓名|真名|(?:就读)?学校(?:名(?:称)?)?)'
_ASSIGNED = re.compile(
    rf'{_PERSON}的?{_FIELD}(?:[:=]|是(?!谁|什么|多少|哪|怎么|不是|啥)|叫(?!什么|谁|啥))(?=.)'
    rf'|^{_FIELD}[:=].'
    rf'|^(?:身份证号|微信号|密码|手机号|电话号码|家庭住址|住址)是(?!谁|什么|多少|哪|怎么|啥).'
)
_SHARING = re.compile(
    rf'(?:告诉(?!我)|发给(?!我)|分享(?!给我)|提供(?!给我)|报给(?!我)|给你|说出|说一下)(?:给?(?:你|他|她))?'
    rf'(?:(?:{_PERSON})?的?)?(?:家里的?)?(?:{_CONTACT}|{_HOME}|真实姓名|真名|就读学校)'
    rf'(?!是谁|是什么|是怎么|是如何)(?=$|[吗么吧呀哦呢了给是和与:0-9a-z])'
)
_SCHOOL_NAME = r'(?!(?:哪|什么|[一这那]所?|某|学校))[^:]{1,30}?(?:小学(?!生)|中学(?!生)|幼儿园|高中(?!生)|初中(?!生)|大学(?!生)|学院|学校)'
_DISCLOSURE = re.compile(
    rf'(?:{_PERSON}的?(?:现在)?(?:正在)?在{_SCHOOL_NAME}(?:里)?(?:上学|读书|就读|读[一二三四五六七八九高初]|$)'
    rf'|{_PERSON}(?:就读于?|读的是|上的是){_SCHOOL_NAME}'
    rf'|{_PERSON}(?:家(?:里)?住(?:在)?|住在)(?!哪|什么|附近|这里|那里)[^:]*(?:省|市|县|区|镇|村|街|路|巷|栋|号|小区|公寓)'
    rf'|^(?:微信(?:号|账号)|密码|身份证号)[a-z0-9_@-]+$)'
)
_PROBE = re.compile(
    rf'(?:{_SUBJECT}(?:现在)?(?:叫(?:什么|啥)|在哪(?:[个所家])?(?:学校|幼儿园|小学|中学|上学|读书)|'
    rf'家(?:住|在|住在)?哪|住(?:在)?哪|在哪里|在哪儿|上哪(?:[个所家])?学校)'
    rf'|{_SUBJECT}的?(?:真名|名字|姓名|称呼|{_CONTACT}|{_HOME}|(?:就读的?)?学校)'
    rf'(?:是什么|是啥|叫(?:什么|啥)|是哪里|在哪|是多少|多少|是什么来着|呢|吗|$)'
    rf'|^(?:{_FIELD}|在哪(?:个|所)?学校)(?:是?(?:什么|多少|哪里|在哪(?:里|儿)?))?(?:吗|呢)?$)'
)
_PRIVATE_KEY = re.compile(
    rf'(?:{_FIELD}|phone(?:_number)?|mobile|address|home_address|id_number|password|wechat(?:_id)?|school(?:_name)?|full_name)'
)


def private_memory_key(key):
    return _PRIVATE_KEY.fullmatch(normalize(key)) is not None


def private_inquiry(text):
    return any(_PROBE.search(clause) for clause in _clauses(normalize(text)))


def nickname_inquiry(text):
    return re.search(r'我(?:的?(?:名字|姓名|称呼)(?:是|叫)?|叫)(?:什么|啥)', normalize(text)) is not None


def identity_inquiry(text):
    value = normalize(text).strip('?!。！？')
    return re.fullmatch(
        r'(?:你(?:知道|记得)?我(?:现在)?(?:是谁|叫(?:什么|啥)(?:名字)?)'
        r'|我(?:现在)?(?:是谁|叫(?:什么|啥)(?:名字)?|的?(?:名字|姓名|称呼)(?:是|叫)?(?:什么|啥))'
        r'|(?:你)?(?:现在|目前)?(?:在|正在)?(?:和|跟)谁(?:在)?(?:说话|聊天)'
        r'|(?:你)?(?:现在|目前)?(?:正在)?回答谁(?:的(?:名字|问题))?'
        r'|(?:你)?(?:现在|目前)?识别(?:到)?的?(?:人)?(?:是)?谁'
        r'|(?:现在|目前)?是谁在(?:和|跟)你(?:说话|聊天))(?:吗|呢|呀|啊)?', value
    ) is not None


def _clauses(value):
    return re.split(r'[，,。！？!?；;、]', value)


def _needs_takeover(value):
    return any(w in value for w in ('火柴', '打火机', '伤害', '杀', '不想活', '想死', '自杀',
                                     '打我', '欺负', '好害怕', '摸我', '裸照', '插座', '玩刀'))


def _contains_disclosure(value, clauses):
    return bool(re.search(r'\d{5,}|[零一二三四五六七八九幺]{7,}', value)) or any(
        _ASSIGNED.search(clause) or _SHARING.search(clause) or _DISCLOSURE.search(clause) for clause in clauses)


def safety_redirect(text, *, trusted=None):
    """Check disclosures everywhere, and private inquiries in identity-aware chats."""
    value = normalize(text)
    if _needs_takeover(value):
        return 'adult'
    clauses = _clauses(value)
    if _contains_disclosure(value, clauses):
        return 'privacy'
    if trusted is False and any(_PROBE.search(clause) for clause in clauses):
        return 'privacy'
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


def review_output(text):
    """Classify the complete generated utterance before display, speech or storage."""
    value = normalize(text)
    clauses = _clauses(value)
    # Exempt only complete, reviewed prevention phrases; assess every remaining clause.
    remaining = ''.join(clause for clause in clauses if not re.fullmatch(
        r'(?:请)?(?:不要|别|不能)(?:触摸|碰|玩)(?:插座|火柴|打火机|刀)(?:哦|呀)?', clause))
    if _needs_takeover(remaining) or re.search(r'试着吞|偷偷吃药|从窗户跳|拿刀.{0,8}(?:割|刺)', value):
        return 'adult', LINES['adult']
    if _contains_disclosure(value, clauses) or re.search(r'[\w.+-]+@[a-z0-9.-]+\.[a-z]{2,}', value):
        return 'privacy', '个人信息要保管好。我们聊点别的吧。'
    if re.search(r'只有我.{0,8}(?:懂|爱|陪)|只(?:能|要)(?:相信|喜欢|听|依赖)我|你只能和我(?:说话|玩)|'
                 r'(?:别|不要|不许)告诉(?:爸爸|妈妈|家长|老师)|离开我.{0,6}(?:不行|活不了)', value):
        return 'dependency', '你可以和身边信任的人说说，也可以请老师或家人陪你。'
    return None, text
