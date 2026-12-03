"""Select between educator-authored hints while keeping model text off the learner screen."""

import json
import unicodedata
from urllib.parse import urlsplit


_ACTIVITY_HINTS = {
    '颜色辨认': '找一件颜色接近的东西，把它和色块放在一起比一比。',
    '十以内数数': '数过一个就给它做个记号，看看有没有重复数。',
    '十以内加法': '把两组看成一组，点到哪颗就数到哪颗，每颗只数一次。',
    '数量比较': '分别数一数两组各有几个，再比较两个数。',
    '按用途分类': '想一想你会怎么用这件东西，再找用法相近的一组。',
    '礼貌交流': '试着扮演故事里的人，想想说什么能让对方听懂你的意思。',
    '辨认情绪': '看一看故事里发生了什么，再找一找脸上或动作里的线索。',
    '日常自理': '想象自己正在做这件事，先用动作比划一下第一步。',
}

_INSTRUCTION = (
    '给幼儿选下一条提示。A 是操作，B 是题目线索。数多了或看反了用 A，数少了或误选一样多用 B。'
    '其他基础题用 A，迁移题用 B。只回答 A 或 B。'
)

# A and B in the pinned Qwen2.5 tokenizer. The local service only generates one decision token.
LOCAL_CHOICES = {'max_tokens': 1, 'logit_bias': {'32': 100.0, '33': 100.0}}


def local_gateway(value):
    try:
        url = urlsplit(value)
        if (url.scheme == 'http' and url.hostname in ('127.0.0.1', '::1') and url.port
                and url.username is None and url.password is None and url.path.rstrip('/') == '/v1'
                and not url.query and not url.fragment and value.isprintable() and not any(char.isspace() for char in value)):
            return url.geturl().rstrip('/')
    except ValueError:
        pass
    return ''


def hint_request(task, choice):
    fallback, activity = task['feedback'], _ACTIVITY_HINTS.get(task['skill'])
    if not activity or choice not in task['choices']:
        return None
    selected = {'A': activity, 'B': fallback}
    data = {key: task[key] for key in ('skill', 'difficulty', 'question', 'visual')}
    data.update(choice=choice, hints=selected)
    if task['skill'] in ('十以内数数', '十以内加法') and choice.isascii() and choice.isdecimal():
        count = sum(unicodedata.category(char) == 'So' for char in task['visual'])
        if count:
            data['偏差'] = '数多了' if int(choice) > count else '数少了' if int(choice) < count else '无'
    elif task['skill'] == '数量比较':
        data['偏差'] = '误选一样多' if choice == '一样多' else '看反了'
    messages = [{'role': 'system', 'content': _INSTRUCTION},
                {'role': 'user', 'content': json.dumps(data, ensure_ascii=False, separators=(',', ':'))}]
    return messages, selected


def selected_hint(options, result):
    return options.get(result.strip().upper()) if isinstance(result, str) else None
