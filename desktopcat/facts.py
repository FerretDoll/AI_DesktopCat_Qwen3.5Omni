"""Deterministic checks for elementary arithmetic and reviewed science questions."""

import re
import unicodedata
from dataclasses import dataclass

from .safety import normalize

_DIGITS = {letter: idx for idx, letter in enumerate('零一二三四五六七八九')}
_DIGITS.update({'两': 2, '〇': 0})
_NUMBER = r'(?:[0-9]{1,2}|[一二三四五六七八九]?十[一二三四五六七八九]?|[零〇一二两三四五六七八九])'
_ARITHMETIC = re.compile(
    rf'(?:请问|帮我算算|算一算)?(?P<a>{_NUMBER})(?P<op>加上?|减去?|乘以?|除以|[+\-−×*÷/])'
    rf'(?P<b>{_NUMBER})(?:(?:=|等于|是)(?P<claim>[+\-−]?[0-9]{{1,4}}|{_NUMBER})'
    r'(?:对不对|对吗|吗)?|(?:=|等于|是)?(?:多少|几|几啊|几呀)?)')

_EARTH = 'https://science.nasa.gov/earth/facts/'
_MOON = 'https://science.nasa.gov/moon/top-moon-questions/'
_WATER = 'https://pubs.usgs.gov/gip/219/gip219.pdf#page=2'
_PRESSURE = r'(?:在?标准大气压下|在?海平面(?:上|附近)?),?'
_TEMPERATURE = rf'(?:[-+−]?[0-9]{{1,3}}|{_NUMBER}|一百)'
_CELSIUS = rf'({_TEMPERATURE})(?:摄氏度|°c)'
_TEMPERATURE_QUESTION = rf'(?:多少|几|{_TEMPERATURE})(?:摄氏度|°c|度)'
_PLANET_COUNT = r'太阳系(?:里|中)?(?:现在)?(?:总共|一共|只)?有'
_PLANETS = r'(?:颗|个)?大?行星'


@dataclass(frozen=True)
class _FactCard:
    question: str
    claim: str
    reply: str
    title: str
    url: str
    correct_amount: int | None = None

    def checked(self):
        return {'reply': self.reply, 'fact_check': {'label': '已核对来源', 'title': self.title, 'url': self.url}}

    def contradicts(self, statement):
        match = re.fullmatch(self.claim, statement)
        if match is None or self.correct_amount is None:
            return match is not None
        return _integer(match[match.lastindex]) != self.correct_amount


_CARDS = (
    _FactCard(
        r'地球(?:是不是|会不会|会|是)?(?:绕着?|围绕|围着)(?:什么|谁|哪个天体|太阳)(?:转|公转)(?:吗)?'
        r'|太阳(?:是不是|会不会|会|是)?(?:绕着?|围绕|围着)地球(?:转|公转)(?:吗)?',
        r'太阳(?:会|是)?(?:绕着?|围绕|围着)地球(?:转|公转)|地球(?:并)?不(?:绕着?|围绕|围着)太阳(?:转|公转)',
        '地球绕着太阳转，绕一圈大约要一年。', 'NASA · 地球知识', _EARTH),
    _FactCard(
        r'月(?:球|亮)绕(?:着)?(?:什么|谁|哪个天体|地球)(?:转|公转)(?:吗)?'
        r'|月(?:球|亮)是(?:不是)?(?:地球的(?:天然)?卫星|(?:一[颗个])?(?:行星|恒星))(?:吗)?',
        r'月(?:球|亮)(?:是(?:一[颗个])?(?:行星|恒星)|(?:并)?不是地球的(?:天然)?卫星|不(?:绕着?|围绕|围着)地球(?:转|公转))',
        '月球绕着地球转，是地球的天然卫星。', 'NASA · 月球问答', _MOON),
    _FactCard(
        r'月(?:球|亮)(?:会不会|会|为什么|能不能|能)(?:自己)?发光(?:吗)?|月光(?:是)?从哪(?:里|儿)?来(?:的)?|月亮为什么会亮',
        r'月(?:球|亮)(?:会|能|可以)?(?:自己|自行)发光|月光(?:并?不是|并非是?)(?:由)?太阳光反射(?:而来|形成的)?',
        '月亮看起来会发光，是因为它反射了太阳光。', 'NASA · 月球问答', _MOON),
    _FactCard(
        rf'{_PLANET_COUNT}(?:几|多少|{_NUMBER}){_PLANETS}(?:吗)?',
        rf'{_PLANET_COUNT}({_NUMBER}){_PLANETS}',
        '太阳系有八颗行星，冥王星属于矮行星。', 'NASA · 太阳系知识',
        'https://science.nasa.gov/solar-system/solar-system-facts/', correct_amount=8),
    _FactCard(
        rf'(?:{_PRESSURE})?(?:纯水|淡水|水)(?:在?{_TEMPERATURE_QUESTION}(?:会|开始)?(?:结冰|冻结)'
        rf'|的冰点(?:是)?(?:多少|{_TEMPERATURE_QUESTION}))(?:吗)?',
        rf'(?:{_PRESSURE})?(?:纯水|水)的(?:冰点|凝固点)(?:是|为|等于){_CELSIUS}',
        '通常情况下，纯水的冰点是零摄氏度。', '美国地质调查局 · 水的性质', _WATER, correct_amount=0),
    _FactCard(
        rf'(?:{_PRESSURE})?(?:纯水|淡水|水)(?:在?{_TEMPERATURE_QUESTION}(?:会|开始)?(?:沸腾|烧开|开)'
        rf'|的沸点(?:是)?(?:多少|{_TEMPERATURE_QUESTION}))(?:吗)?',
        rf'{_PRESSURE}(?:纯水|水)(?:的沸点(?:是|为|等于){_CELSIUS}|在{_CELSIUS}(?:就|才)?(?:会|开始)?(?:沸腾|烧开))',
        '在标准大气压下，纯水到一百摄氏度会沸腾。', '美国地质调查局 · 水的性质', _WATER, correct_amount=100),
)


def _integer(value):
    if value.isascii() or value.startswith('−'):
        return int(value.replace('−', '-'))
    if value == '一百':
        return 100
    if '十' in value:
        tens, units = value.split('十')
        return 10 * _DIGITS.get(tens, 1) + _DIGITS.get(units, 0)
    return _DIGITS[value]


def _calculation(match):
    a, b = _integer(match['a']), _integer(match['b'])
    op = match['op'][0]
    if op in '÷/除':
        if not b:
            return '除数不能是零。', None
        result, remainder = divmod(a, b)
        if remainder:
            return f'{a}除以{b}，商是{result}，余{remainder}。', None
    elif op in '+加':
        result = a + b
    elif op in '-−减':
        result = a - b
    else:
        result = a * b
    symbol = '加' if op in '+加' else '减' if op in '-−减' else '乘' if op in '×*乘' else '除以'
    return f'{a}{symbol}{b}等于{result}。', result


def _arithmetic_answer(match):
    reply, _ = _calculation(match)
    return {'reply': reply, 'fact_check': {'label': '本机计算'}}


def answer(text):
    value = normalize(text).rstrip('。?!')
    prefix = re.match(r'(?:请帮我)?(?:核验|核实|查证)[:：]', value)
    if prefix:
        value = value[prefix.end():]
    if match := _ARITHMETIC.fullmatch(value):
        return _arithmetic_answer(match)
    for card in _CARDS:
        if re.fullmatch(r'(?:请问)?(?:' + card.question + r')', value):
            return card.checked()
    if prefix:
        return {'reply': '我还没有找到能核实这件事的资料，暂时不能确定。', 'fact_check': {'label': '待核实'}}


def correct_reply(text):
    """Check standalone assertions and leave context-dependent examples intact."""
    for clause, ending in re.findall(r'([^。!?;\n]+)([。!?;]*)', unicodedata.normalize('NFKC', text)):
        if '?' in ending:
            continue
        value = normalize(clause)
        match = _ARITHMETIC.fullmatch(value)
        if match and match['claim'] and not value.endswith(('吗', '对不对')):
            _, result = _calculation(match)
            if result != _integer(match['claim']):
                return _arithmetic_answer(match)
        for card in _CARDS:
            if card.contradicts(value):
                return card.checked()
