"""State of one classroom session, independent of transport and hardware."""

from uuid import uuid4

from . import companion
from .progress import Progress
from .safety import COLORS, LINES, answer_color, safety_redirect


def token():
    return uuid4().hex


class Lesson:
    def __init__(self):
        self.session_id = token()
        self.generation = 1
        self.mode = 'laptop'
        self.phase = 'idle'
        self.activity = 'chat'
        self.chat = companion.Companion()
        self.last_heard = ''
        self.reaction = 'neutral'
        self.progress = Progress(self.session_id)
        self.recommendation = ''
        self.task_id = self.turn_id = ''
        self.reference = self.line = ''
        self.practice_color = ''
        self.notice = ''
        self.unclear = self.hints = 0
        self.first_correct = None
        self.first_source = ''

    def new_task(self):
        self.last_heard = ''
        self.reaction = 'listening'
        if self.activity == 'chat':
            self.chat = companion.Companion()
            self.task_id, self.turn_id = token(), token()
            self.phase, self.line = 'chat', companion.INTRO
            self.reference = self.notice = self.practice_color = ''
            return
        last_color = self.reference
        if not self.recommendation:
            self.recommendation = '先观察一件物品，试着独立说出颜色。'
        completed = self.progress.events.get(self.task_id) if self.phase == 'complete' else None
        self.practice_color = last_color if completed and completed['next_kind'] == '巩固' else ''
        self.task_id, self.turn_id = token(), ''
        self.phase, self.line = 'observe', 'look'
        self.reference, self.notice = '', ''
        if self.practice_color:
            self.notice = f'巩固练习：请教师换一件{self.practice_color}物品。'
        elif completed:
            self.notice = completed['next_kind'] + '：请选择另一件物品。'
        self.unclear = self.hints = 0
        self.first_correct, self.first_source = None, ''

    def observe(self, color):
        if self.phase != 'observe':
            raise ValueError('请先开始下一题。')
        if color not in COLORS:
            self.line = 'frame'
            self.notice = '颜色不确定，可以重拍或选择色卡。'
            return
        if self.practice_color and color != self.practice_color:
            self.notice = f'本题巩固辨认{self.practice_color}，请更换道具或选对应色卡。'
            self.line = 'look'
            return
        self.phase, self.line, self.reference = 'answer', 'ask', color
        self.turn_id, self.notice = token(), ''

    def pause(self, line='pause'):
        self.last_heard = ''
        self.reaction = 'neutral'
        self.phase, self.line = 'paused', line
        self.generation += 1
        self.turn_id = ''
        self.notice = '课堂已暂停，由教师恢复后继续。'

    def answer(self, text, source):
        if self.phase not in ('answer', 'chat'):
            raise ValueError('请先观察物品再作答。')
        redirect = safety_redirect(text)
        if redirect:
            self.pause(redirect)
            return
        self.notice = ''
        self.turn_id = token()
        self.last_heard = text
        if self.phase == 'chat':
            self.line, self.reaction = self.chat.reply(text)
            return
        self.reaction = 'thinking'
        color = answer_color(text)
        if not color:
            self.unclear += 1
            self.line = 'unclear'
            self.notice = '本轮没有可判定的答案，未计分。'
            return
        correct = color == self.reference
        if self.first_correct is None:
            self.first_correct, self.first_source = correct, source
        if not correct and self.hints < 2:
            self.hints += 1
            self.line = 'hint' if self.hints == 1 else 'again'
            return
        if correct:
            self.line = 'success' if self.first_correct else 'repeat'
            outcome = '独立答对' if self.first_correct else '提示后完成'
        else:
            self.line, outcome = 'show-' + self.reference, '示范后结束'
        event = self.progress.finish(self.task_id, self.reference, self.first_correct,
                                     self.hints, self.first_source, outcome)
        self.recommendation = event['reason']
        self.phase = 'complete'
        self.reaction = 'happy' if correct else 'listening'

    def state(self):
        return dict(type='state', session_id=self.session_id, generation=self.generation,
                    mode=self.mode, phase=self.phase, task_id=self.task_id, turn_id=self.turn_id,
                    activity=self.activity, reaction=self.reaction, last_heard=self.last_heard,
                    gesture={'chat-ears': 14, 'chat-nod': 19}.get(self.line),
                    reference=self.reference, prompt=LINES.get(self.line) or companion.LINES.get(self.line, ''),
                    audio_url=f'/static/audio/{self.line}.wav' if self.line else '',
                    events=list(self.progress.events.values()),
                    recommendation=self.recommendation if self.activity == 'game' else '',
                    notice=self.notice)
