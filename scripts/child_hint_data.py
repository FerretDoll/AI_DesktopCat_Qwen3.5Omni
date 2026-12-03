"""Build an original synthetic preschool corpus and measure held-out hint selection."""

import argparse
import hashlib
import json
import statistics
import time
from pathlib import Path

from desktopcat.child_hints import LOCAL_CHOICES, hint_request, selected_hint
from desktopcat.education import TOPICS, make_card


# Held-out situations use new wording and objects. They never enter train/valid.
# Each row has a correct option solely for the scoring rule; the model never receives it.
CHALLENGE = (
    ('颜色辨认', '基础', '这枚徽章和哪张色卡最接近？', '🟨', '黄色', ('蓝色', '绿色'), '想想熟香蕉的颜色，再看看徽章。'),
    ('颜色辨认', '迁移', '给小鹿选一支和标记同色的画笔。', '🟩', '绿色', ('黄色', '红色'), '对照标记的颜色，看看哪支笔和它一样。'),
    ('十以内数数', '基础', '花坛里有几朵小花？', '🌼🌼🌼🌼', '4', ('3', '5'), '从左到右轻轻指过去，一朵接着一朵数。'),
    ('十以内数数', '迁移', '数一数松鼠篮子里的松果。', '🌰🌰🌰🌰🌰🌰🌰', '7', ('6', '8'), '从篮子一边开始数，记住刚刚数到了哪里。'),
    ('十以内加法', '基础', '乌龟先捡到三颗石子，又捡到两颗，一共几颗？', '🪨🪨🪨 ＋ 🪨🪨', '5', ('4', '6'), '先数前面一组，再把后面一组接着数。'),
    ('十以内加法', '迁移', '左口袋四枚纽扣，右口袋三枚，倒在一起有几枚？', '🔘🔘🔘🔘 ＋ 🔘🔘🔘', '7', ('6', '8'), '先数出一只口袋里的，再接着数另一只。'),
    ('数量比较', '基础', '要给两个篮子各分一些果子，哪种果子多？', '🍐🍐🍐🍐 · 🍎🍎', '梨更多', ('一样多', '苹果更多'), '给每个梨找一个苹果，看看有没有谁没找到。'),
    ('数量比较', '迁移', '比较这两排石子和贝壳，哪一排更多？', '🪨🪨 · 🐚🐚🐚🐚', '贝壳更多', ('一样多', '石子更多'), '让一个贝壳和一个石子搭成一对，再找剩下的。'),
    ('按用途分类', '基础', '小雨靴要和哪一类东西放在一起？', '雨靴', '衣物', ('玩具', '水果'), '想想雨天出门时，我们把它穿在哪里。'),
    ('按用途分类', '迁移', '整理树屋，风车该放在哪个篮子？', '纸风车', '玩具', ('衣物', '水果'), '想想拿着纸风车奔跑时，你是在做什么。'),
    ('礼貌交流', '基础', '同桌扶起了你碰倒的水杯，你可以怎么说？', '🥛', '谢谢你', ('不要动', '走开'), '同桌做了件帮到你的事，想想怎样让他知道你感谢他。'),
    ('礼貌交流', '迁移', '小兔也想画画，你正在用唯一一支彩笔，怎样商量？', '🖍️', '我们轮流用', ('你不要画', '你自己想办法'), '想一想怎么安排，两个人今天都能画到。'),
    ('辨认情绪', '基础', '小熊收到期待已久的贴纸，笑着举给伙伴看，它可能是什么心情？', '🌟', '开心', ('生气', '难过'), '找一找小熊收到贴纸后的动作和表情。'),
    ('辨认情绪', '迁移', '小鹿种的小苗折断了，它把花盆抱在怀里，可能有什么感受？', '🌱', '难过', ('惊喜', '开心'), '想想这盆小苗对小鹿有什么特别的意义。'),
    ('日常自理', '基础', '孩子刚摸过沙子，接下来要拿点心，先做什么？', '🥨', '洗手', ('直接拿', '把手擦在桌上'), '想想刚摸过沙子的手，怎样准备才好拿点心。'),
    ('日常自理', '迁移', '去图书角前，小兔看到自己用过的剪纸和纸屑还在桌面，下一步做什么？', '📄', '把桌面整理好', ('立刻走开', '把纸屑推到别人那边'), '想一想下一个用这张桌子的小朋友需要怎样的桌面。'),
)

HELD_OUT = (
    ('颜色辨认', '基础', '找一张和舞台布帘同色的卡片。', '🟦', '蓝色', ('黄色', '绿色'), '把视线移到布帘和卡片上，找两个看起来一样的。'),
    ('颜色辨认', '迁移', '给纸船涂成邮筒旁标出的颜色。你选哪一格？', '🟥', '红色', ('蓝色', '绿色'), '看邮筒旁的标记，再按标记挑一格。'),
    ('十以内数数', '基础', '纸线上一共挂了几颗星星？', '⭐⭐⭐⭐⭐', '5', ('4', '6'), '从线的一端数起，每次只指一颗。'),
    ('十以内数数', '迁移', '把拼图上的蓝方块数给我听。', '🔷🔷🔷🔷🔷🔷', '6', ('5', '7'), '可以从第一块开始，沿着图案往下数。'),
    ('十以内加法', '基础', '篮子里原来有两只气球，后来又拿来三只，一共有几只？', '🎈🎈 ＋ 🎈🎈🎈', '5', ('4', '6'), '数完篮里的，再接着点后来拿来的。'),
    ('十以内加法', '迁移', '把桌面上的两堆方块都收进盒子，一共收进去多少个？', '🧊🧊🧊 ＋ 🧊🧊🧊', '6', ('5', '7'), '分开看过每一堆，再顺着数词往下数。'),
    ('数量比较', '基础', '看看长椅上的两种水果，哪一种多？', '🍋🍋🍋 · 🍊', '柠檬更多', ('一样多', '橙子更多'), '给每只橙子找一个柠檬当伙伴，看看还剩什么。'),
    ('数量比较', '迁移', '两张相册分别贴了圆点和小旗，哪张贴得多？', '🔵🔵🔵 · 🚩🚩🚩🚩', '小旗更多', ('一样多', '圆点更多'), '把圆点和小旗两两相对，看能不能都找到伙伴。'),
    ('按用途分类', '基础', '整理小柜子，雨衣和哪类东西在一格？', '雨衣', '衣物', ('玩具', '水果'), '回想下雨出门时，这件东西会怎么用。'),
    ('按用途分类', '迁移', '园游会里，橘子应该摆进哪个摊位的篮子？', '橘子', '水果', ('玩具', '衣物'), '想想它有果皮和果瓣，可以怎样吃。'),
    ('礼貌交流', '基础', '朋友替你扶住了快倒下的纸箱，要怎样回应？', '📦', '谢谢你', ('不用你管', '你走吧'), '想想怎样让朋友知道，他刚才帮了你。'),
    ('礼貌交流', '迁移', '小鹿想参加跳格子游戏，你们已经玩了一轮，怎么邀请它？', '🎲', '下轮一起玩', ('你别过来', '你只能看'), '试着安排一个大家都能参加的下一轮。'),
    ('辨认情绪', '基础', '小鸟的风铃被风吹走了，它低头慢慢走开，可能有什么感受？', '🎐', '难过', ('高兴', '生气'), '看看它丢了什么，再留意它怎么走路。'),
    ('辨认情绪', '迁移', '小兔终于跳过了练习很久的小水沟，一边拍手一边笑，可能是什么心情？', '🐇', '开心', ('失落', '生气'), '想想它刚学会了什么，又做了什么动作。'),
    ('日常自理', '基础', '散步回来鞋上沾了泥，要进家门先做什么？', '👟', '把鞋清理好', ('直接走进去', '把泥蹭到地毯上'), '想想怎样把鞋底的泥留在屋门外。'),
    ('日常自理', '迁移', '水彩游戏结束，桌上还有打开的颜料盒，你会先做什么？', '🎨', '盖好颜料盒', ('不管它', '继续把颜料挤出来'), '想想下次还想用颜料时，今天需要做好哪一步。'),
)

RELEASE_CASES = (
    ('颜色辨认', '迁移', '布告栏上贴着这个方块，小猫要找同色的气球。', '🟨', '黄色', ('红色', '蓝色'), '对照布告栏上的方块，想想气球和它要有什么相同。'),
    ('十以内数数', '迁移', '小松鼠摆了几枚蓝色棋子？', '🔵🔵🔵🔵🔵🔵🔵🔵', '8', ('7', '9'), '按顺序点过每一枚棋子，把最后数到的数说出来。'),
    ('十以内加法', '基础', '先画了三颗星，后来又补一颗，图上现在有几颗？', '⭐⭐⭐ ＋ ⭐', '4', ('3', '5'), '先数最开始画的星星，再接着数后补上的。'),
    ('数量比较', '迁移', '两组纽扣要配一配，比较哪一组数量更多。', '🔘🔘🔘🔘 · 🔴🔴🔴', '蓝纽扣更多', ('红纽扣更多', '一样多'), '让一枚蓝纽扣和一枚红纽扣牵手，再看看剩下的。'),
    ('按用途分类', '基础', '小柜里有好几个盒子，发夹应该和哪类物件放在一起？', '发夹', '衣物', ('水果', '玩具'), '想一想出门前，我们常把这件小东西戴在哪。'),
    ('礼貌交流', '迁移', '你想拿书，前面有伙伴挡住书架，你会怎样和他商量？', '📚', '请让我拿一本书', ('走开', '我直接挤过去'), '想想怎样说能让伙伴明白你需要到书架前面。'),
    ('辨认情绪', '基础', '小狗的铃铛找了一下午没找到，坐在门口叹气，它可能是什么心情？', '🔔', '难过', ('开心', '兴奋'), '听听故事中小狗发出了什么声音，再想想它经历了什么。'),
    ('日常自理', '迁移', '小猫擦完桌子，发现湿抹布还团在桌面上，接下来做什么？', '🧽', '把抹布洗好晾起来', ('把它塞进抽屉', '把它留在桌上'), '想想如何让抹布下次还能干净地用。'),
)


def _examples(card):
    task = {**card, 'feedback': '再试一次。' + card['hint']}
    for choice in card['choices']:
        if choice == card['answer']:
            continue
        messages, options = hint_request(task, choice)
        # Synthetic scoring rubric for a first correction, using the known card answer.
        if card['skill'] in ('十以内数数', '十以内加法'):
            activity = int(choice) > int(card['answer'])
        elif card['skill'] == '数量比较':
            activity = choice != '一样多'
        else:
            activity = card['difficulty'] == '基础'
        label = next(key for key, value in options.items() if (value != task['feedback']) == activity)
        yield {'messages': [*messages, {'role': 'assistant', 'content': label}]}


def build(directory):
    rows = {'train': [], 'valid': [], 'challenge': [], 'test': [], 'release': []}
    seen = set()
    for topic in TOPICS:
        for transfer in (False, True):
            for index in range(40):
                card = make_card(topic, index, transfer)
                signature = (card['skill'], card['question'], card['visual'], card['difficulty'])
                if signature in seen:
                    continue
                seen.add(signature)
                # All answer variants of a scene stay in the same split.
                scene = json.dumps(signature[:3], ensure_ascii=False).encode()
                split = 'valid' if hashlib.sha256(scene).digest()[0] % 5 == 0 else 'train'
                rows[split].extend(_examples(card))
    for split, cases in (('challenge', CHALLENGE), ('test', HELD_OUT), ('release', RELEASE_CASES)):
        for skill, difficulty, question, visual, answer, wrong, hint in cases:
            rows[split].extend(_examples(dict(skill=skill, difficulty=difficulty, question=question, visual=visual,
                                             answer=answer, choices=(answer, *wrong), hint=hint)))
    directory.mkdir(parents=True, exist_ok=True)
    for split, examples in rows.items():
        with (directory / f'{split}.jsonl').open('w', encoding='utf-8') as output:
            output.writelines(json.dumps(row, ensure_ascii=False) + '\n' for row in examples)
    print(json.dumps({key: len(value) for key, value in rows.items()}))


def evaluate(data, base, adapter=None, *, decision_only=False):
    from mlx_lm import generate, load
    from mlx_lm.sample_utils import make_logits_processors

    model, tokenizer = load(str(base), adapter_path=str(adapter) if adapter else None)
    cases = [json.loads(line)['messages'] for line in data.read_text(encoding='utf-8').splitlines()]
    decoding = {'max_tokens': 3}
    if decision_only:
        bias = {int(token): weight for token, weight in LOCAL_CHOICES['logit_bias'].items()}
        decoding = {'max_tokens': LOCAL_CHOICES['max_tokens'], 'logits_processors': make_logits_processors(logit_bias=bias)}
    results, elapsed = [], []
    for case in cases:
        prompt = tokenizer.apply_chat_template(case[:-1], tokenize=False, add_generation_prompt=True)
        started = time.perf_counter()
        response = generate(model, tokenizer, prompt=prompt, **decoding).strip()
        elapsed.append((time.perf_counter() - started) * 1000)
        question = json.loads(case[1]['content'])
        label = case[-1]['content']
        results.append({'skill': question['skill'], 'expected': label, 'prediction': response,
                        'valid': selected_hint(question['hints'], response) is not None,
                        'correct': response.upper() == label})
    return {'count': len(results), 'correct': sum(row['correct'] for row in results),
            'valid': sum(row['valid'] for row in results), 'median_ms': round(statistics.median(elapsed), 2),
            'p95_ms': round(sorted(elapsed)[max(0, (len(elapsed) * 95 + 99) // 100 - 1)], 2), 'cases': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    export = commands.add_parser('build')
    export.add_argument('directory', type=Path)
    score = commands.add_parser('evaluate')
    score.add_argument('data', type=Path)
    score.add_argument('base', type=Path)
    score.add_argument('--adapter', type=Path)
    score.add_argument('--decision-only', action='store_true')
    args = parser.parse_args()
    if args.command == 'build':
        build(args.directory)
    else:
        print(json.dumps(evaluate(args.data, args.base, args.adapter, decision_only=args.decision_only),
                         ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
