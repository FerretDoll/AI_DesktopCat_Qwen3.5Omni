#!/usr/bin/env python3
"""Export and verify the five body-only rehearsal scripts with python-docx."""

import re
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor, Twips

DOCS = Path(__file__).resolve().parents[1] / "docs"
SOURCE = DOCS / "四位工程师现场演讲稿与分屏调度脚本.md"
MIRROR = DOCS / "纯讲稿文本.md"
OUT = DOCS / "纯讲稿"
ROLES = {
    "CH1": "结构工程师",
    "CH2": "嵌入式开发工程师",
    "CH3": "智能体开发工程师（主讲人）",
    "CH4": "软件开发工程师",
    "四人齐声": "四人齐声",
    "三人齐声": "结构工程师 / 嵌入式开发工程师 / 软件开发工程师（齐声）",
}
CUE_NAMES = {"CH1": "结构", "CH2": "嵌入式", "CH3": "主讲人", "CH4": "软件", "三人齐声": "三人齐声"}
SCENES = ("序幕一", "序幕二", "第 1 棒", "第 2 棒", "第 3 棒", "第 4 棒", "终章一", "终章二")
RELAY = re.compile(r"^- \*\*(CH[1-4]|四人齐声)\*\*：> (.+)$")
FORBIDDEN = re.compile(
    r"[0-9]{1,2}:[0-9]{2}|\bP(?:1[0-4]|[1-9])\b|握拳|压掌|分屏指令|手部实操|赛前清单|红线表|附录"
    r"|\*\*|\x60|>|[\U0001F000-\U0001FAFF\u2600-\u27BF\u2328\uFE0F\u200D]"
)
BLACK, BLUE = "000000", "0000FF"
FONT = "宋体"
PAGE = {"w": 11906, "h": 16838}
MARGINS = {"top": 1440, "bottom": 1440, "left": 1800, "right": 1800}


def spoken_scenes():
    stage = SOURCE.read_text(encoding="utf-8").split("## 四、全场分镜", 1)[1].split("\n## ", 1)[0]
    parts = re.split(r"^### (.+)$", stage, flags=re.M)
    assert tuple(title.split("｜")[0] for title in parts[1::2]) == SCENES
    scenes = []
    for i, body in enumerate(parts[2::2]):
        if 2 <= i <= 5:
            scene = [(f"CH{i - 1}", line[2:]) for line in body.splitlines() if line.startswith("> ")]
        else:
            scene = [match.groups() for line in body.splitlines() if (match := RELAY.fullmatch(line))]
        assert scene, SCENES[i]
        if i in (0, 7):
            # 原稿三行是同一拍，每位队员实际只念一次。
            assert scene[-3:] == [(r, "收到！") for r in ("CH1", "CH2", "CH4")]
            scene[-3:] = [("三人齐声", scene[-1][1])]
        scenes.append(scene)
    return scenes


def full_runs(scenes):
    previous = None
    for i, scene in enumerate(scenes):
        for role, line in scene:
            prefix = f"{ROLES[role]}：" if role != previous else ""
            if i == 0 and role == "CH3" and "现在，请团队成员归位" in line:
                head, command = line.split("现在，请团队成员归位", 1)
                yield [(prefix + head, BLACK), ("现在，请团队成员归位" + command, BLUE)]
            else:
                blue = role in ("四人齐声", "三人齐声") or (i == 7 and line.startswith("现在，请各位工程师回到工位"))
                yield [(prefix + line, BLUE if blue else BLACK)]
            previous = role


def role_runs(scenes, owner):
    opening, overview, *main, reports, closing = scenes

    def render(lines):
        for role, line in lines:
            if role in (owner, "四人齐声") or (role == "三人齐声" and owner != "CH3"):
                yield [(line, BLACK)]
            else:
                yield [(f"{CUE_NAMES[role]}：{line}", BLUE)]

    yield from render(opening)
    if owner == "CH3":
        yield from render(overview)
    yield from render(main[int(owner[-1]) - 1])
    if owner == "CH3":
        yield from render(reports)
    else:
        index = next(i for i, (role, _) in enumerate(reports) if role == owner)
        prior_role, prior_line = reports[index - 1]
        cue = prior_line.rstrip("！。").rsplit("。", 1)[-1]
        yield from render([(prior_role, cue + prior_line[-1]), reports[index]])
    yield from render(closing)


def write_docx(path, paragraphs, closing_count):
    doc = Document()
    doc.core_properties.title = path.stem
    doc.core_properties.author = ""
    section = doc.sections[0]
    section.page_width, section.page_height = Twips(PAGE["w"]), Twips(PAGE["h"])
    for side, value in MARGINS.items():
        setattr(section, f"{side}_margin", Twips(value))

    for index, parts in enumerate(paragraphs):
        paragraph = doc.add_paragraph()
        paragraph.paragraph_format.line_spacing = 1.5
        paragraph.paragraph_format.space_after = Pt(3)
        # 不在齐站谢幕的接力过程中翻页。
        if len(paragraphs) - closing_count <= index < len(paragraphs) - 1:
            paragraph.paragraph_format.keep_with_next = True
        for word, color in parts:
            run = paragraph.add_run(word)
            run.font.name = FONT
            run.font.size = Pt(14)
            props = run._element.rPr
            for script in ("ascii", "hAnsi", "eastAsia", "cs"):
                props.rFonts.set(qn(f"w:{script}"), FONT)
            run.font.color.rgb = RGBColor.from_string(color)
            size_cs = OxmlElement("w:szCs")
            size_cs.set(qn("w:val"), "28")
            props.append(size_cs)
    doc.save(path)


def verify_docx(path, paragraphs):
    with ZipFile(path) as package:
        xml = ET.fromstring(package.read("word/document.xml"))
        assert not any(name.startswith(("word/header", "word/footer", "word/media/")) for name in package.namelist())
    ns = {"w": qn("w:p").split("}")[0][1:]}

    def fields(element, child, expected):
        node = element.find(f"w:{child}", ns)
        assert node is not None and all(node.get(qn(f"w:{key}")) == str(value) for key, value in expected.items()), child

    body = xml.find("w:body", ns)
    assert [element.tag for element in body] == [qn("w:p")] * len(paragraphs) + [qn("w:sectPr")]
    section = body[-1]
    fields(section, "pgSz", PAGE)
    fields(section, "pgMar", MARGINS)
    total = 0
    for paragraph, expected in zip(body[:-1], paragraphs):
        fields(paragraph.find("w:pPr", ns), "spacing", {"line": 360, "lineRule": "auto", "after": 60})
        actual = []
        for run in paragraph.findall("w:r", ns):
            props = run.find("w:rPr", ns)
            fields(props, "rFonts", dict.fromkeys(("ascii", "hAnsi", "eastAsia", "cs"), FONT))
            fields(props, "sz", {"val": 28})
            fields(props, "szCs", {"val": 28})
            actual.append((run.findtext("w:t", namespaces=ns), props.find("w:color", ns).get(qn("w:val"))))
        assert actual == expected
        line = "".join(word for word, _ in actual)
        assert not FORBIDDEN.search(line), line
        total += len(re.sub(r"\s", "", line))
    return total


def main():
    scenes = spoken_scenes()
    full = list(full_runs(scenes))
    mirror = [line for line in MIRROR.read_text(encoding="utf-8").splitlines() if line]
    assert ["".join(word for word, _ in paragraph) for paragraph in full] == mirror, "全场源稿与纯讲稿文本不一致"

    OUT.mkdir(exist_ok=True)
    files = {"00 全场完整纯讲稿.docx": full}
    files.update({f"0{i} {ROLES[role]} 逐字稿.docx": list(role_runs(scenes, role))
                  for i, role in enumerate(("CH1", "CH2", "CH3", "CH4"), 1)})
    for name, paragraphs in files.items():
        path = OUT / name
        write_docx(path, paragraphs, len(scenes[-1]))
        count = verify_docx(path, paragraphs)
        print(f"{name}\t{len(paragraphs)} 段\t{count} 字符\tOOXML / 文本 / 配色通过")


if __name__ == "__main__":
    main()
