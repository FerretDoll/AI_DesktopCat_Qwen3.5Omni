"""Original picture book and canonical stroke practice with printable AR markers."""

from base64 import b64encode
from difflib import SequenceMatcher
from functools import lru_cache
from hashlib import sha256
from html import escape
from math import dist
from pathlib import Path
import re
from shutil import which
from subprocess import DEVNULL, SubprocessError, run
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import cv2
import numpy as np

from .aruco_persona import DICTIONARY_ID
from .safety import normalize


BOOK_TITLE = '小猫和蓝风筝'
ART = '/static/materials/kite-story.png'
STROKE_SOURCE = 'https://www.moe.gov.cn/jyb_sjzl/ziliao/A19/202103/W020210318300204215237.pdf'
NARRATION_PACK = Path(__file__).resolve().parent / 'assets' / 'learning-audio' / 'mandarin.zip'
PAGES = {
    10: ('起风了', '起风了。小猫带着蓝风筝，跑到了草地上。', '小猫带着蓝风筝。', '小猫抱着蓝风筝走过草地'),
    11: ('风筝落下来', '风停了一会儿，风筝轻轻落在长椅旁。小猫找了过去。', '风筝落在长椅旁。', '小猫在长椅旁找到风筝'),
    12: ('再飞一次', '小兔来帮忙。它把风筝举起来，蓝风筝又飞上了天。', '小兔帮我放风筝。', '小兔帮小猫把风筝举起来'),
    13: ('一起看天空', '小猫说了声谢谢。它和小兔坐下来，看风筝在天空跳舞。', '我们一起看天空。', '小猫和小兔坐在草地上望着风筝'),
}
GLYPHS = {
    20: ('一', [('横', [[.18, .51], [.82, .51]])]),
    21: ('二', [('横', [[.28, .34], [.72, .34]]), ('横', [[.16, .68], [.84, .68]])]),
    22: ('三', [('横', [[.22, .26], [.78, .26]]), ('横', [[.29, .49], [.71, .49]]),
                ('横', [[.14, .74], [.86, .74]])]),
    23: ('十', [('横', [[.19, .47], [.81, .47]]), ('竖', [[.51, .16], [.51, .85]])]),
    24: ('人', [('撇', [[.53, .16], [.49, .42], [.38, .65], [.21, .81]]),
                ('捺', [[.49, .43], [.61, .64], [.8, .83]])]),
    25: ('木', [('横', [[.2, .38], [.8, .38]]), ('竖', [[.51, .14], [.51, .88]]),
                ('撇', [[.49, .46], [.35, .65], [.16, .78]]), ('捺', [[.56, .48], [.69, .65], [.85, .79]])]),
}


def catalog():
    return {
        'title': BOOK_TITLE, 'art': ART, 'stroke_source': STROKE_SOURCE,
        'pages': [dict(id=marker, title=title, story=story, line=line, alt=alt, panel=index)
                  for index, (marker, (title, story, line, alt)) in enumerate(PAGES.items())],
        'glyphs': [dict(id=marker, glyph=glyph, strokes=[dict(name=name, points=path) for name, path in strokes])
                   for marker, (glyph, strokes) in GLYPHS.items()],
    }


def completion_evidence(rows):
    evidence = []
    for kind, marker, completed_at in rows:
        if kind == 'book' and marker in PAGES:
            activity, title = '绘本跟读', f'《{BOOK_TITLE}》 · {PAGES[marker][0]}'
        elif kind == 'stroke' and marker in GLYPHS:
            activity, title = '笔画练习', GLYPHS[marker][0]
        else:
            continue
        evidence.append(dict(activity=activity, title=title, time=completed_at))
    return evidence


def require_item(collection, key):
    if type(key) is not int or key not in collection:
        raise ValueError('请选择已有的绘本页或练习卡')
    return collection[key]


def reading_feedback(expected, transcript):
    target = re.sub(r'[^\u3400-\u9fff]', '', normalize(expected))
    heard = re.sub(r'[^\u3400-\u9fff]', '', normalize(transcript))
    if len(heard) < 3:
        return 'unclear', '没有听清这句话，可以慢一点再读。'
    if target in heard or (len(heard) >= len(target) - 1 and
                           SequenceMatcher(None, target, heard, autojunk=False).ratio() >= .86):
        return 'matched', '这一句跟读完成了。'
    return 'retry', '还有几个字没有对上。再听一遍，跟着读这句话。'


def narration_key(text):
    return sha256(text.encode('utf-8')).hexdigest() + '.wav'


@lru_cache(maxsize=8)
def local_narration(text):
    """Play reviewed lessons from the package, with the installed Mac voice as a fallback."""
    try:
        with ZipFile(NARRATION_PACK) as archive:
            return archive.read(narration_key(text))
    except (KeyError, OSError, BadZipFile):
        pass
    say, convert = which('say'), which('afconvert')
    if not say or not convert:
        return b''
    with TemporaryDirectory(prefix='desktopcat-narration-') as tmp:
        source, output = Path(tmp) / 'voice.aiff', Path(tmp) / 'voice.wav'
        try:
            run([say, '-v', 'Tingting', '-r', '151', '-o', str(source), text],
                check=True, timeout=8, stdout=DEVNULL, stderr=DEVNULL)
            run([convert, '-f', 'WAVE', '-d', 'LEI16@16000', '-c', '1', str(source), str(output)],
                check=True, timeout=5, stdout=DEVNULL, stderr=DEVNULL)
            return output.read_bytes()
        except (OSError, SubprocessError):
            return b''


def _distance_to_segment(point, start, end):
    vx, vy = end[0] - start[0], end[1] - start[1]
    dot = (point[0] - start[0]) * vx + (point[1] - start[1]) * vy
    fraction = max(0, min(1, dot / (vx * vx + vy * vy)))
    return dist(point, (start[0] + fraction * vx, start[1] + fraction * vy))


def _valid_trace(points, guide):
    if not isinstance(points, list) or not 2 <= len(points) <= 160:
        raise ValueError('每一笔需要 2 至 160 个有效点')
    for pair in points:
        if (not isinstance(pair, list) or len(pair) != 2 or not all(
                type(value) in (float, int) and 0 <= value <= 1 for value in pair)):
            raise ValueError('描写坐标超出田字格')
    segments = list(zip(guide, guide[1:]))
    guide_length = sum(dist(start, end) for start, end in segments)
    travel = sum(dist(start, end) for start, end in zip(points, points[1:]))
    if dist(points[0], guide[0]) > .14 or dist(points[-1], guide[-1]) > .14 or not .6 <= travel / guide_length <= 1.65:
        return False
    return all(min(_distance_to_segment(point, start, end) for start, end in segments) <= .13
               for point in points)


def grade_strokes(marker, traces):
    _, guide = require_item(GLYPHS, marker)
    if not isinstance(traces, list) or not 1 <= len(traces) <= len(guide):
        raise ValueError('请按顺序提交已描写的笔画')
    for index, points in enumerate(traces):
        name, path = guide[index]
        if not _valid_trace(points, path):
            return index, False, f'第 {index + 1} 笔「{name}」再试一次。请从圆点出发，沿提示方向描写。'
    completed = len(traces) == len(guide)
    return len(traces), completed, '笔顺练习完成。' if completed else '这一笔完成，继续下一笔。'


def visible_marker(markers, kind):
    expected = PAGES if kind == 'book' else GLYPHS
    matching = [item for item in markers if item['id'] in expected]
    if len(matching) != 1:
        return {'status': 'multiple' if matching else 'waiting'}
    marker = matching[0]
    if kind == 'book':
        return {'status': 'found', 'id': marker['id']}
    unit = [[0, 0], [1, 0], [1, 1], [0, 1]]
    transform = cv2.getPerspectiveTransform(np.float32(unit), np.float32(marker['corners']))

    def project(points):
        # On the printed card a 32 mm marker starts 48 mm left of a 64 mm grid.
        coordinates = np.float32([[1.5 + 2*x, 2*y] for x, y in points])
        return cv2.perspectiveTransform(coordinates[None], transform)[0].tolist()

    grid = project(unit)
    if not all(.015 <= v <= .985 for point in grid for v in point):
        return {'status': 'frame_board', 'id': marker['id']}
    _, strokes = GLYPHS[marker['id']]
    return dict(status='found', id=marker['id'], grid=grid, paths=[project(path) for _, path in strokes])


@lru_cache(maxsize=10)
def _marker(marker):
    dictionary = cv2.aruco.getPredefinedDictionary(DICTIONARY_ID)
    image = cv2.aruco.generateImageMarker(dictionary, marker, 192)
    _, png = cv2.imencode('.png', image)
    return 'data:image/png;base64,' + b64encode(png.tobytes()).decode('ascii')


def printable(kind):
    if kind == 'book':
        title = BOOK_TITLE
        sheets = []
        for page in catalog()['pages']:
            marker, panel = page['id'], page['panel']
            sheets.append(f'<article><h1>{escape(title)} · {panel + 1}</h1><h2>{escape(page["title"])}</h2>'
                          f'<div class="illustration"><img class="art panel{panel}" src="{ART}" alt="{escape(page["alt"])}"></div>'
                          f'<p>{escape(page["story"])}</p><p>跟读 · {escape(page["line"])}</p>'
                          f'<img class="marker" src="{_marker(marker)}" alt="第 {panel + 1} 页的识别标记"></article>')
    elif kind == 'stroke':
        title = 'AR 笔画练习卡'
        sheets = [f'<article><h1>{escape(title)} · {glyph}</h1><p>让标记和整个田字格同时进入镜头。</p>'
                  f'<div class="board"><img class="marker" src="{_marker(marker)}" alt="{glyph}字的识别标记">'
                  '<div class="grid"></div></div><p>在「启蒙任务 → 笔画练习」打开摄像头查看笔顺。</p></article>'
                  for marker, (glyph, _) in GLYPHS.items()]
    else:
        raise ValueError('请选择绘本或笔画练习卡')
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)}</title>
      <style>@font-face{{font-family:PrintChinese;src:url('/api/embodied/learning/material-font') format('truetype')}}
      @page{{margin:10mm}}
      body{{max-width:175mm;margin:1rem auto;font:18px/1.5 PrintChinese,system-ui,sans-serif}}
      .print-options{{padding:0 10mm}}.print-options button{{font:inherit;padding:.4em .8em}}
      article{{break-after:page;padding:10mm;border-bottom:1px solid #ddd}}article:last-child{{break-after:auto}}
      .marker{{width:32mm;height:32mm;image-rendering:pixelated;display:block}}
      .board{{display:flex;gap:16mm;align-items:flex-start;padding:8mm;overflow:auto}}
      .marker,.grid{{flex-shrink:0}}
      .grid{{position:relative;width:64mm;height:64mm;box-sizing:border-box;border:1px solid #777}}
      .grid:before,.grid:after{{content:'';position:absolute}}.grid:before{{left:50%;height:100%;border-left:1px dashed #aaa}}
      .grid:after{{top:50%;width:100%;border-top:1px dashed #aaa}}
      .illustration{{position:relative;overflow:hidden;width:min(100mm,100%);aspect-ratio:1}}
      .art{{position:absolute;width:200%;height:200%;left:0;top:0}}
      .panel1,.panel3{{left:-100%}}.panel2,.panel3{{top:-100%}}
      @media print{{body{{margin:0 auto}}.print-options{{display:none}}article{{border:0;break-inside:avoid}}}}</style>
      <script src="/static/learning-print.js" defer></script></head><body>
      <div class="print-options"><button id="print-material" type="button" disabled>打印</button>
      <p>使用 A4 或 Letter 纸，选择实际尺寸（100%），并关闭页眉和页脚。</p></div>
      {''.join(sheets)}</body></html>"""
