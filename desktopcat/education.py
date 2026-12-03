"""Server-owned task cards. Only a completed card provides independent BKT evidence."""

import json
import re
import time
from uuid import uuid4

from .education_cards import SCENARIOS, curriculum_reference
from .progress import update_mastery
from .safety import COLORS, answer_color, normalize

TOPICS = {'color': '颜色认知', 'number': '数数、比较与加法', 'sort': '物品分类',
          **{topic: data[0] for topic, data in SCENARIOS.items()}}
SKILL_TOPICS = {'颜色辨认': 'color', '十以内数数': 'number', '数量比较': 'number', '十以内加法': 'number',
                '按用途分类': 'sort', **{data[1]: topic for topic, data in SCENARIOS.items()}}
TRANSFER_THRESHOLD = .65
RECENT_PRACTICES = 5
GROUPS = ('水果', '衣物', '玩具')
EMOTION_ALIASES = {'高兴': '开心', '快乐': '开心', '伤心': '难过', '愤怒': '生气'}
COMPARE_LABELS = ('蓝莓更多', '一样多', '草莓更多')
COMPARE_ALIASES = {'蓝莓多': '蓝莓更多', '草莓多': '草莓更多', '相同': '一样多',
                   '蓝莓比草莓多': '蓝莓更多', '草莓比蓝莓多': '草莓更多', '同样多': '一样多'}
UNCLEAR_FEEDBACK = '这一轮没有听清，可以重新选一次。'
RETRY_PREFIX = '再试一次。'
FIRST_CORRECT_FEEDBACK = '你自己找到了！'
HINTED_CORRECT_FEEDBACK = '你跟着提示找到了！'


def solution_feedback(answer):
    return f'我们一起看看，答案是{answer}。'


def addition_prompts(left, right):
    return (f'盘子里有{left}颗草莓，又放进{right}颗。现在一共有几颗？',
            f'先数到{left}，再接着往后数{right}下。')


def _practice_feedback(probability, first_tries):
    if not first_tries:
        return '补充观察', '先做一道基础题，看看这个知识点从哪里开始。'
    if not first_tries[0]:
        return '基础巩固', '这次首次作答有误，下题再独立试一次。'
    if len(first_tries) == 1:
        return '补充观察', '已经独立答对一次，换一道题再确认。'
    if not first_tries[1]:
        return '基础巩固', '这次独立答对了，再完成一道基础题，确认这个知识点。'
    if probability < TRANSFER_THRESHOLD:
        return '基础巩固', '最近两次都独立答对了，再练一道打牢基础。'
    return '迁移复习', '最近两次都独立答对了，可以换个情境试试。'


def spoken_answer(topic, text, choices=()):
    if not text:
        return None
    if topic == 'color':
        return answer_color(text)
    value = normalize(text).strip('。，,!.！?？“”「」')
    value = re.sub(r'^(?:我觉得|我选|答案是|一共有|一共|有|是)[，,:]*', '', value)
    if topic in SCENARIOS:
        candidates = [value, re.sub(r'^(?:它|小猫)(?:很|有点|感到)?', '', value)]
        for candidate in candidates:
            recognized = EMOTION_ALIASES.get(candidate, candidate) if topic == 'emotion' else candidate
            if recognized in choices:
                return recognized
        return None
    if topic == 'sort':
        return value if value in GROUPS else None
    if choices and choices[0] in COMPARE_LABELS:
        answer = COMPARE_ALIASES.get(value, value)
        return answer if answer in COMPARE_LABELS else None
    match = re.fullmatch(r'(10|[0-9零一二两三四五六七八九十])(?:个|颗)?', value)
    if not match:
        return None
    number = match[1].replace('两', '二')
    return number if number.isdigit() else str('零一二三四五六七八九十'.index(number))


def _number_question(n, transfer, practice, young):
    rotation = ('十以内数数', '数量比较') if young else ('十以内数数', '十以内加法', '数量比较')
    skill = practice if practice in rotation else rotation[n % len(rotation)]
    step = n // len(rotation)
    if skill != rotation[n % len(rotation)]:
        step += n % len(rotation)
    count_limit = 10 if transfer and not young else 5
    if skill == '数量比较':
        if transfer:
            variants = 2 if young else 4
            left = (4 if young else 7) + step % variants
            right = min(count_limit, left + step // variants % 3 - 1)
        else:
            left = 1 + (step + 1) % count_limit
            right = 1 + (step * 2 + 2) % count_limit
        answer = '一样多' if left == right else ('草莓更多' if left > right else '蓝莓更多')
        return ('草莓和蓝莓比一比。哪种更多，还是一样多？', '🍓' * left + ' · ' + '🫐' * right,
                list(COMPARE_LABELS), answer, '试着给每颗草莓配一颗蓝莓，看看哪一组剩下了。', skill)
    if skill == '十以内加法':
        if transfer:
            total = 6 + step % 5
            left = total - 5 + n % (11 - total)
            right = total - left
        else:
            left, right = 1 + n % 3, 1 + step % 2
            total = left + right
        question, hint = addition_prompts(left, right)
        visual = '🍓' * left + ' ＋ ' + '🍓' * right
        limit = 10
    else:
        first_count = 6 if count_limit == 10 else 2
        total = first_count + step % (count_limit - first_count + 1)
        question = '小猫想分草莓。盘子里一共有几颗？'
        visual, hint = '🍓' * total, '从最左边开始，每点一颗，就往下数一个数。'
        limit = count_limit
    choices = [str(v) for v in sorted((total, total - 1, total + 1 if total < limit else total - 2))]
    return question, visual, choices, str(total), hint, skill


def make_card(topic, n, transfer, *, practice=None, young=False):
    if topic == 'color':
        i = n % len(COLORS)
        object_name = ('围巾', '杯子', '气球', '小旗')[n // 4 % 4]
        question = f'我们来给{object_name}配颜色。看这个色块，它是什么颜色？'
        choices = list(COLORS if transfer else (COLORS[i], COLORS[(i + 1) % 4], COLORS[(i + 2) % 4]))
        answer, hint, skill = COLORS[i], '想想草叶、蓝天、熟香蕉和红苹果各是什么颜色。', '颜色辨认'
        visual = ('🟥', '🟦', '🟨', '🟩')[i]
    elif topic == 'number':
        question, visual, choices, answer, hint, skill = _number_question(n, transfer, practice, young)
    elif topic == 'sort':
        items = (('苹果', '梨', '橙子'), ('围巾', '帽子', '裙子'), ('积木', '玩偶', '陀螺'))
        i = n % 3
        visual = items[i][(n // 3 + int(transfer)) % 3]
        question = f'一起整理小商店吧。{visual}应该放在哪一类？'
        answer, choices, skill = GROUPS[i], list(GROUPS), '按用途分类'
        hint = ('想一想，哪一组可以像香蕉一样吃？', '想想我们出门时会穿戴哪些东西。', '想想我们游戏时会拿起哪些东西。')[i]
    else:
        _, skill, scenarios = SCENARIOS[topic]
        half = len(scenarios) // 2
        question, visual, answer, distractors, hint = scenarios[(half if transfer else 0) + n % half]
        choices = [answer, *distractors]
    if young and skill != '数量比较':
        distractors = [choice for choice in choices if choice != answer]
        if not transfer:
            choices = [answer, distractors[n % len(distractors)]]
        elif len(choices) > 3:
            choices = [answer, *distractors[:2]]
    if topic != 'number' or (young and skill == '十以内数数'):
        choices.sort()
    return dict(topic=topic, skill=skill, difficulty='迁移' if transfer else '基础', question=question,
                visual=visual, choices=choices, answer=answer, hint=hint)


class Education:
    def __init__(self, store):
        self.db, self.lock = store._db, store._lock
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS education_tasks (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, topic TEXT NOT NULL, card TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0, hints INTEGER NOT NULL DEFAULT 0,
                    unclear INTEGER NOT NULL DEFAULT 0, first_correct INTEGER, finished REAL,
                    probability REAL, reason TEXT, feedback TEXT, source TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS education_active ON education_tasks(user_id)
                    WHERE finished IS NULL;
                CREATE INDEX IF NOT EXISTS education_history ON education_tasks(user_id, finished);
                CREATE TABLE IF NOT EXISTS education_events (
                    task_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, skill TEXT NOT NULL, stamp REAL NOT NULL,
                    first_correct INTEGER NOT NULL, hints INTEGER NOT NULL, unclear INTEGER NOT NULL,
                    source TEXT NOT NULL, outcome TEXT NOT NULL, probability REAL NOT NULL, reason TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS education_by_user ON education_events(user_id, stamp);
                CREATE INDEX IF NOT EXISTS education_by_skill ON education_events(user_id, skill, stamp);
                CREATE TABLE IF NOT EXISTS education_mastery (
                    user_id TEXT NOT NULL, skill TEXT NOT NULL, probability REAL NOT NULL,
                    observations INTEGER NOT NULL, PRIMARY KEY(user_id, skill));
            """)

            if 'source' not in {r[1] for r in self.db.execute('PRAGMA table_info(education_tasks)')}:
                self.db.execute('ALTER TABLE education_tasks ADD COLUMN source TEXT')

    def _recent(self, uid, skill, limit=2):
        return self.db.execute('''SELECT first_correct,stamp FROM education_events WHERE user_id=?
            AND skill=? ORDER BY stamp DESC,rowid DESC LIMIT ?''', (uid, skill, limit)).fetchall()

    def _record_event(self, uid, task_id, skill, first, hints, unclear, source, outcome):
        """Caller holds a write transaction covering both the evidence and its posterior."""
        previous = self.db.execute('SELECT probability, observations FROM education_mastery '
                                   'WHERE user_id=? AND skill=?', (uid, skill)).fetchone()
        prior, n = previous or (.4, 0)
        probability = update_mastery(prior, first)
        if not first and skill.removeprefix('辨认') in COLORS:
            reason = '基础巩固 · 再对照色卡，换一件同色物品独立试试。'
        else:
            recent = self._recent(uid, skill, 1) if first and n else ()
            kind, detail = _practice_feedback(probability, [first, *(row[0] for row in recent)])
            reason = f'{kind} · {detail}'
        stamp = time.time()
        self.db.execute('INSERT OR REPLACE INTO education_mastery VALUES(?,?,?,?)', (uid, skill, probability, n + 1))
        self.db.execute('INSERT INTO education_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                        (task_id, uid, skill, stamp, first, hints, unclear, source, outcome, probability, reason))
        return stamp, probability, reason

    def classroom_result(self, uid, event, unclear):
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            prior = self.db.execute('SELECT probability, reason FROM education_events WHERE task_id=?',
                                    (event['task_id'],)).fetchone()
            if prior:
                return tuple(prior)
            _, probability, reason = self._record_event(
                uid, event['task_id'], event['skill'], event['first_correct'], event['hints'], unclear,
                event['source'], event['outcome'])
            return probability, reason

    @staticmethod
    def public(row):
        if row is None:
            return None
        card = json.loads(row['card'])
        return {k: card[k] for k in ('topic', 'skill', 'difficulty', 'question', 'visual', 'choices')} | {
            'id': row['id'], 'revision': row['revision'], 'complete': row['finished'] is not None,
            'feedback': row['feedback'] or '', 'reason': row['reason'] or '', 'probability': row['probability'],
            'curriculum': curriculum_reference(card['skill'])}

    def current(self, uid):
        with self.lock:
            return self.public(self.db.execute(
                'SELECT * FROM education_tasks WHERE user_id=? ORDER BY rowid DESC LIMIT 1', (uid,)).fetchone())

    def _recommend(self, uid, last, age_group):
        eligible = [skill for skill in SKILL_TOPICS if skill != '十以内加法' or age_group != '3-5']
        mastery = dict(self.db.execute('SELECT skill,probability FROM education_mastery WHERE user_id=?', (uid,)))
        recent = {skill: self._recent(uid, skill) for skill in eligible if skill in mastery}

        def plan(skill, pause=False):
            kind, reason = _practice_feedback(mastery.get(skill, 0.), [row[0] for row in recent.get(skill, ())])
            if pause:
                reason = '先换个知识点练习，之前遇到困难的题可以稍后再巩固。'
            return dict(skill=skill, topic=SKILL_TOPICS[skill], kind=kind, reason=reason,
                        difficulty='迁移' if kind == '迁移复习' else '基础')

        last_skill = last['skill'] if last else None
        recent_last = recent.get(last_skill, ())
        pause = len(recent_last) == 2 and not any(row[0] for row in recent_last)
        if recent_last and not pause and (not recent_last[0][0] or last['difficulty'] == '基础'):
            return plan(last_skill)

        def priority(skill):
            if not (entries := recent.get(skill)):
                return (0, 0., 0.)
            probability = mastery[skill]
            if _practice_feedback(probability, [row[0] for row in entries])[0] != '迁移复习':
                return (1, probability, entries[0][1])
            return (2, 0., entries[0][1])

        skill = min((skill for skill in eligible if skill != last_skill), key=priority)
        return plan(skill, pause)

    def session(self, uid, age_group=None):
        with self.lock:
            task = self.current(uid)
            next_task = None if task and not task['complete'] else self._recommend(uid, task, age_group)
            return {'task': task, 'recommendation': next_task, 'user_id': uid}

    def start(self, uid, topic, previous, *, age_group=None, recommended=False):
        if not recommended and (not isinstance(topic, str) or topic not in TOPICS):
            raise ValueError('请选择启蒙主题')
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            last = self.current(uid)
            if last and (not last['complete'] or previous != last['id']):
                return last
            plan = self._recommend(uid, last, age_group) if recommended else None
            if plan:
                topic = plan['topic']
            n = self.db.execute('SELECT count(*) FROM education_tasks WHERE user_id=? AND topic=?',
                                (uid, topic)).fetchone()[0]
            prior_task = self.db.execute('SELECT first_correct, card FROM education_tasks WHERE user_id=? '
                                         'AND topic=? ORDER BY finished DESC LIMIT 1', (uid, topic)).fetchone()
            practice = json.loads(prior_task['card'])['skill'] if prior_task and not prior_task['first_correct'] else None
            young = age_group == '3-5'
            if plan:
                card = make_card(topic, n, plan['difficulty'] == '迁移', practice=plan['skill'], young=young)
                if prior_task:
                    prior = json.loads(prior_task['card'])
                    if (card['question'], card['visual']) == (prior['question'], prior['visual']):
                        card = make_card(topic, n + 1, plan['difficulty'] == '迁移', practice=plan['skill'], young=young)
            else:
                card = make_card(topic, n, False, practice=practice, young=young)
                skill = card['skill']
                mastery = self.db.execute('SELECT probability FROM education_mastery WHERE user_id=? AND skill=?',
                                          (uid, skill)).fetchone()
                if mastery:
                    kind, _ = _practice_feedback(mastery[0], [row[0] for row in self._recent(uid, skill)])
                    if kind == '迁移复习':
                        card = make_card(topic, n, True, practice=skill, young=young)
            self.db.execute('INSERT INTO education_tasks(id,user_id,topic,card) VALUES(?,?,?,?)',
                            (uuid4().hex, uid, topic, json.dumps(card, ensure_ascii=False)))
            return self.current(uid)

    def answer(self, uid, task_id, revision, choice, *, speech=False):
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT * FROM education_tasks WHERE id=? AND user_id=?', (task_id, uid)).fetchone()
            if row is None:
                raise ValueError('请重新读取当前任务')
            if row['finished'] is not None or row['revision'] != revision:
                return self.current(uid)
            card = json.loads(row['card'])
            needs_hint = False
            if speech:
                choice = spoken_answer(card['topic'], choice, card['choices'])
            if choice is None:
                self.db.execute('''UPDATE education_tasks SET unclear=unclear+1, revision=revision+1,
                                   feedback=? WHERE id=?''', (UNCLEAR_FEEDBACK, task_id))
            elif not speech and choice not in card['choices']:
                raise ValueError('请选择本题的答案')
            else:
                if row['first_correct'] is None:
                    self.db.execute('UPDATE education_tasks SET source=? WHERE id=?',
                                    ('本机语音' if speech else '选项', task_id))
                correct = choice == card['answer']
                first = correct if row['first_correct'] is None else bool(row['first_correct'])
                if not correct and row['hints'] < 2:
                    needs_hint = True
                    self.db.execute('''UPDATE education_tasks SET hints=hints+1, first_correct=0,
                                       revision=revision+1, feedback=? WHERE id=?''',
                                    (RETRY_PREFIX + card['hint'], task_id))
                else:
                    if correct:
                        feedback = FIRST_CORRECT_FEEDBACK if first else HINTED_CORRECT_FEEDBACK
                        outcome = '独立答对' if first else '提示后完成'
                    else:
                        feedback = solution_feedback(card['answer'])
                        outcome = '示范后结束'
                    stamp, prob, why = self._record_event(
                        uid, task_id, card['skill'], first, row['hints'], row['unclear'],
                        row['source'] or ('本机语音' if speech else '选项'), outcome)
                    self.db.execute('''UPDATE education_tasks SET revision=revision+1, first_correct=?,
                                       finished=?, probability=?, reason=?, feedback=? WHERE id=?''',
                                    (first, stamp, prob, why, feedback, task_id))
            task = self.current(uid)
            if needs_hint:
                task['needs_hint'] = True
            return task

    def save_hint(self, uid, task, hint):
        with self.lock, self.db:
            self.db.execute('UPDATE education_tasks SET feedback=? WHERE user_id=? AND id=? AND revision=? '
                            'AND finished IS NULL', (hint, uid, task['id'], task['revision']))
            return self.current(uid)

    def _events(self, uid, since, until):
        return [dict(row) for row in self.db.execute("""SELECT task_id, skill, stamp AS time,
            first_correct, hints, unclear, source, outcome, probability, reason
            FROM education_events WHERE user_id=? AND stamp>=? AND stamp<? ORDER BY stamp, rowid""",
            (uid, since, until))]

    def history(self, uid, since=0, until=float('inf')):
        with self.lock:
            rows = self._events(uid, since, until)
        for row in rows:
            row.pop('task_id')
        return rows

    def review(self, uid, since=0, until=float('inf')):
        """Pair the evidence with recent reviewed prompts, never answers or transcripts."""
        with self.lock:
            events = self._events(uid, since, until)
            if not events:
                return [], []
            recent = events[-RECENT_PRACTICES:]
            ids = tuple(event['task_id'] for event in recent)
            slots = ','.join('?' for _ in ids)
            cards = {row['id']: json.loads(row['card']) for row in self.db.execute(
                f'SELECT id, card FROM education_tasks WHERE user_id=? AND id IN ({slots})', (uid, *ids))}
        recaps = []
        for event in reversed(recent):
            recap = {key: event[key] for key in ('time', 'skill', 'first_correct', 'hints', 'unclear', 'source', 'outcome')}
            recap['question'] = cards.get(event['task_id'], {}).get('question', '')
            recaps.append(recap)
        for event in events:
            event.pop('task_id')
        return events, recaps
