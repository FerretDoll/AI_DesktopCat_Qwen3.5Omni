"""In-memory evidence from one lesson. No recordings or raw transcripts."""

from datetime import datetime, timezone


def update_mastery(prior, first_correct):
    slip, guess, learn = 0.1, 0.25, 0.15
    positive = prior * (1 - slip if first_correct else slip)
    negative = (1 - prior) * (guess if first_correct else 1 - guess)
    posterior = positive / (positive + negative)
    return posterior + (1 - posterior) * learn


class Progress:
    def __init__(self, session_id):
        self.session_id = session_id
        self.events = {}
        self.mastery = {}

    def finish(self, task_id, color, first_correct, hints, source, outcome):
        if task_id in self.events:
            return self.events[task_id]
        # Demonstration BKT parameters. Each task contributes one independent result.
        prior = self.mastery.get(color, 0.4)
        mastery = update_mastery(prior, first_correct)
        self.mastery[color] = mastery
        skill = f'辨认{color}'
        observations = 1 + sum(event['skill'] == skill for event in self.events.values())
        if outcome == '示范后结束':
            why = f'老师示范了{color}，下一题再用同色物品练习。'
            next_kind = '巩固'
        elif not first_correct:
            why = f'这次借助色卡认出了{color}，下一题换一件同色物品再独立试试。'
            next_kind = '巩固'
        elif observations == 1:
            why = f'第一次独立认出了{color}，换一件物品再观察一次。'
            next_kind = '补充观察'
        elif mastery < .65:
            why = f'这次独立答对了，前面的作答还需要提示。再换一件{color}物品巩固。'
            next_kind = '巩固'
        else:
            why = f'结合本节 {observations} 次作答，可以试着从另一件物品上辨认颜色。'
            next_kind = '迁移'
        event = dict(session_id=self.session_id, task_id=task_id, skill=skill,
                     difficulty='基础 · 单一颜色辨认', first_correct=first_correct,
                     hints=hints, source=source, outcome=outcome, probability=round(mastery, 3),
                     time=datetime.now(timezone.utc).isoformat(timespec='seconds'), reason=why,
                     next_kind=next_kind)
        self.events[task_id] = event
        return event
