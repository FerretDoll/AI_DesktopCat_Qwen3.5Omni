#!/usr/bin/env python3
"""把润色定稿演讲稿导出成 5 份可打印的 A4 逐字稿 Word。

用法（在仓库根目录）::

    .venv-classroom/bin/python scripts/build_speech_docx.py

源稿改完后重跑同一条命令即可覆盖 ``docs/逐字稿/`` 里的 5 份 docx。
依赖 ``python-docx``（已可装在 ``.venv-classroom`` 里，不写入项目 requirements）。
"""

from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor, Twips

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'docs' / '四位工程师现场演讲稿与分屏调度脚本.md'
OUT = ROOT / 'docs' / '逐字稿'

W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'

PAGE_W = 11906
PAGE_H = 16838
MAR_V = 1440
MAR_H = 1800
CONTENT_W = PAGE_W - MAR_H - MAR_H

RED = 'FF0000'
RED_HEAD = 'CC0000'
BLUE = '0052CC'
ORANGE = '9C2F00'
RHYTHM = 'C45911'
GRAY = '595959'
BLACK = '000000'

EMOJI_RE = re.compile(
    '['
    '\U0001F300-\U0001FAFF'
    '\u2600-\u27BF'
    '\u2328'  # ⌨，⌨️ 的主体，不在上面的表情区
    '\uFE0F'
    '\u200D'
    ']+'
)
CUE_RE = re.compile(r'【[^】]+】')
RHYTHM_RE = re.compile(r'（(?:停|重)）')
ITEM_RE = re.compile(r'^(\s*)([-*]|\d+\.)\s+(.*)$')
RELAY_RE = re.compile(r'^\*\*(CH[1-4]|四人齐声)\*\*[：:]\s*>?\s*(.+)$')
HANDOFF_RE = re.compile(r'接棒|交回主讲人')

ROLES = (
    ('00', '', '总控与分屏调度'),
    ('01', 'CH1', '结构工程师'),
    ('02', 'CH2', '嵌入式开发工程师'),
    ('03', 'CH3', '智能体开发工程师（主讲人）'),
    ('04', 'CH4', '软件开发工程师'),
)

LEGACY_DOCX = '03 智能体开发工程师 逐字稿.docx'

# 附录 C 按完整情形分配，共用情形也纳入一致性校验。
ROLE_EMERGENCY = {
    'CH1': ('CH1 耳朵难点 / 模型未加载',),
    'CH2': ('CH2 USB 掉线、串口占用', 'CH2 有状态但实体无响应'),
    'CH3': ('CH3 文本云端超时', 'CH3 已核验与未核验对照不齐 / 假手机号加演'),
    'CH4': ('CH4 噪声、声纹或转写不稳', 'CH4 本机视觉拒识不稳定'),
}
SHARED_EMERGENCY = '终章验收替换句'


def emergency_cases(channel):
    return {*ROLE_EMERGENCY[channel], SHARED_EMERGENCY}


@dataclass
class Block:
    kind: str
    text: str = ''
    items: list = field(default_factory=list)  # (marker, text)
    rows: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    raw: str = ''


@dataclass
class Section:
    title: str
    body: list = field(default_factory=list)
    children: list = field(default_factory=list)


@dataclass
class Leaf:
    part: str
    title: str
    main: str
    body: list


def remove_emoji(text: str) -> str:
    return EMOJI_RE.sub('', text)


def runs_from(text: str):
    """把行内 Markdown 拆成 (kind, piece)。通配符里的 * 不当成斜体。"""
    out = []
    plain = []
    index = 0
    length = len(text)

    def flush():
        if plain:
            out.extend(_split_rhythm('text', ''.join(plain)))
            plain.clear()

    while index < length:
        if text.startswith('**', index):
            end = text.find('**', index + 2)
            if end != -1 and '\n' not in text[index + 2:end]:
                flush()
                out.extend(_split_rhythm('bold', text[index + 2:end]))
                index = end + 2
                continue
        if text[index] == '`':
            end = text.find('`', index + 1)
            if end != -1:
                flush()
                out.append(('code', text[index + 1:end]))
                index = end + 1
                continue
        if text[index] == '*':
            end = text.find('*', index + 1)
            inner = text[index + 1:end] if end != -1 else ''
            if end != -1 and inner and not re.search(r'[./_]', inner):
                flush()
                if '`' in inner:
                    for kind, piece in runs_from(inner):
                        out.append((kind if kind == 'code' else 'italic', piece))
                else:
                    out.extend(_split_rhythm('italic', inner))
                index = end + 1
                continue
        if text[index] == '[':
            match = re.match(r'\[([^\]]+)\]\([^)]+\)', text[index:])
            if match:
                flush()
                out.extend(_split_rhythm('text', match.group(1)))
                index += match.end()
                continue
        plain.append(text[index])
        index += 1
    flush()
    return [(kind, piece) for kind, piece in out if piece]


def _split_rhythm(kind, text):
    parts = []
    pos = 0
    for match in RHYTHM_RE.finditer(text):
        if match.start() > pos:
            parts.append((kind, text[pos:match.start()]))
        parts.append(('rhythm', match.group(0)))
        pos = match.end()
    if pos < len(text):
        parts.append((kind, text[pos:]))
    return parts


def flatten(text: str) -> str:
    return ''.join(piece for _, piece in runs_from(remove_emoji(text)))


def visible(text: str) -> str:
    return re.sub(r'\s+', '', flatten(text))


def split_row(line: str) -> list[str]:
    raw = line.strip()
    if raw.startswith('|'):
        raw = raw[1:]
    if raw.endswith('|'):
        raw = raw[:-1]
    return [cell.strip() for cell in raw.split('|')]


def is_sep_row(line: str) -> bool:
    if not line.strip().startswith('|'):
        return False
    cells = split_row(line)
    return bool(cells) and all(re.fullmatch(r':?-{3,}:?', cell.strip()) for cell in cells)


def is_structural(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped == '---':
        return bool(stripped)
    return stripped.startswith(('#', '>', '|', '```'))


def parse_blocks(markdown: str) -> list[Block]:
    lines = markdown.splitlines()
    count = len(lines)
    index = 0
    blocks = []
    while index < count:
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            index += 1
            continue
        if stripped == '---':
            blocks.append(Block('hr'))
            index += 1
            continue
        if stripped.startswith('```'):
            indent = len(line) - len(line.lstrip(' '))
            index += 1
            buf = []
            while index < count and not lines[index].strip().startswith('```'):
                raw = lines[index]
                if raw.startswith(' ' * indent):
                    raw = raw[indent:]
                buf.append(raw.rstrip())
                index += 1
            if index < count:
                index += 1
            blocks.append(Block('code', raw='\n'.join(buf)))
            continue
        if stripped.startswith('|') and index + 1 < count and is_sep_row(lines[index + 1]):
            rows = []
            while index < count and lines[index].strip().startswith('|'):
                if not is_sep_row(lines[index]):
                    rows.append(split_row(lines[index]))
                index += 1
            blocks.append(Block('table', rows=rows))
            continue
        if stripped.startswith('#### '):
            blocks.append(Block('h4', text=stripped[5:].strip()))
            index += 1
            continue
        if stripped.startswith('### '):
            blocks.append(Block('h3', text=stripped[4:].strip()))
            index += 1
            continue
        if stripped.startswith('## '):
            blocks.append(Block('h2', text=stripped[3:].strip()))
            index += 1
            continue
        if stripped.startswith('# '):
            blocks.append(Block('h1', text=stripped[2:].strip()))
            index += 1
            continue
        if stripped.startswith('>'):
            quoted = []
            while index < count and lines[index].strip().startswith('>'):
                content = lines[index].strip()[1:]
                if content.startswith(' '):
                    content = content[1:]
                quoted.append(content)
                index += 1
            blocks.append(Block('quote', lines=quoted))
            continue
        item_match = ITEM_RE.match(line)
        if item_match and not stripped.startswith('*(') and not stripped.startswith('*（'):
            ordered = item_match.group(2)[0].isdigit()
            items = []
            while index < count:
                current = ITEM_RE.match(lines[index])
                if not current or current.group(2)[0].isdigit() != ordered:
                    break
                piece = current.group(3).strip()
                marker = current.group(2)
                index += 1
                while index < count and lines[index].strip() and not ITEM_RE.match(lines[index]) and not is_structural(lines[index]):
                    piece = f'{piece} {lines[index].strip()}'
                    index += 1
                items.append((marker, piece))
            blocks.append(Block('ol' if ordered else 'ul', items=items))
            continue
        paragraph = [stripped]
        index += 1
        while index < count and lines[index].strip() and not is_structural(lines[index]) and not ITEM_RE.match(lines[index]):
            # 连续两行各自以加粗开头时，是两句独立口令，不能并成一段。
            if lines[index].strip().startswith('**') or paragraph[-1].startswith('**'):
                break
            paragraph.append(lines[index].strip())
            index += 1
        blocks.append(Block('p', text=' '.join(paragraph)))
    return blocks


def build_tree(blocks: list[Block]):
    preamble = []
    sections = []
    index = 0
    while index < len(blocks) and blocks[index].kind != 'h2':
        preamble.append(blocks[index])
        index += 1
    while index < len(blocks):
        section = Section(blocks[index].text)
        index += 1
        while index < len(blocks) and blocks[index].kind != 'h2':
            if blocks[index].kind == 'h3':
                child = Section(blocks[index].text)
                index += 1
                while index < len(blocks) and blocks[index].kind not in ('h2', 'h3'):
                    if blocks[index].kind == 'h4':
                        grandchild = Section(blocks[index].text)
                        index += 1
                        while index < len(blocks) and blocks[index].kind not in ('h2', 'h3', 'h4'):
                            grandchild.body.append(blocks[index])
                            index += 1
                        child.children.append(grandchild)
                    else:
                        child.body.append(blocks[index])
                        index += 1
                section.children.append(child)
            else:
                section.body.append(blocks[index])
                index += 1
        sections.append(section)
    return preamble, sections


def infer_main(title: str) -> str:
    if title.startswith(('序幕', '终章')):
        return 'CH3'
    match = re.search(r'第\s*([1-4])\s*棒', title)
    if match:
        return f'CH{match.group(1)}'
    return ''


def collect_leaves(section: Section) -> list[Leaf]:
    leaves = []
    for part in section.children:
        main = infer_main(part.title) or infer_main(section.title)
        if part.children:
            if part.body:
                leaves.append(Leaf(part.title, part.title, main, list(part.body)))
            for child in part.children:
                leaves.append(Leaf(part.title, child.title, main or infer_main(child.title), list(child.body)))
        else:
            leaves.append(Leaf(part.title, part.title, main or infer_main(part.title), list(part.body)))
    return leaves


SCENE_LABELS = {
    '时间': ('cue', 'lead'),
    '舞台站位': ('cue', 'lead'),
    '全员/接力口播': ('label', 'relay'),
    '主讲逐字口播': ('label', 'speech'),
    '主讲手部实操': ('action', 'action'),
    '其余三台「手不停」同步动作': ('sync', 'sync'),
    '卡点与应急兜底': ('aside', 'aside'),
}


def iter_events(blocks: list[Block]):
    mode = 'body'
    for block in blocks:
        if block.kind in ('hr', 'code', 'table'):
            if block.kind == 'code':
                yield 'code', block.raw
            elif block.kind == 'table':
                yield 'table', block.rows
        elif block.kind == 'quote':
            for line in block.lines:
                if line.strip():
                    yield mode, line
        elif block.kind in ('ul', 'ol'):
            for marker, line in block.items:
                if line.startswith(('**【大屏 A ', '**【大屏 B ')):
                    yield 'cue', line
                elif mode == 'relay':
                    match = RELAY_RE.fullmatch(line)
                    if not match:
                        raise ValueError(f'无法识别接力台词：{line}')
                    yield 'relay', match.groups()
                else:
                    yield mode, f'{marker} {line}'
        elif block.kind == 'p':
            label = re.match(r'^\*\*【([^】]+)】\*\*', block.text)
            if label and label[1] in SCENE_LABELS:
                kind, mode = SCENE_LABELS[label[1]]
                yield kind, block.text
            elif block.text == '**四人接力口播**':
                mode = 'relay'
                yield 'label', block.text
            else:
                yield mode, block.text


def channel_of(text: str) -> str:
    flat = flatten(text).lstrip('-*').strip()
    match = re.match(r'(?:\d+\.\s*)?CH([1-4])\s*[：:]', flat)
    if match:
        return f'CH{match.group(1)}'
    return ''


def find_section(sections, prefix: str) -> Section:
    for section in sections:
        if section.title.startswith(prefix) or prefix in section.title:
            return section
    raise SystemExit(f'源稿缺少章节：{prefix}')


def chunk_texts(block: Block) -> list[str]:
    if block.kind == 'hr':
        return []
    if block.kind == 'code':
        return [line for line in block.raw.split('\n') if line.strip()]
    if block.kind == 'table':
        return [cell for row in block.rows for cell in row if cell.strip()]
    if block.kind == 'quote':
        return [line for line in block.lines if line.strip()]
    if block.kind in ('ul', 'ol'):
        return [text for _, text in block.items if text.strip()]
    if block.kind in ('h1', 'h2', 'h3', 'h4', 'p'):
        return [block.text] if block.text.strip() else []
    return []


def needed_strings(preamble, sections) -> list[str]:
    found = []

    def take(blocks):
        for block in blocks:
            found.extend(chunk_texts(block))

    take(preamble)
    for section in sections:
        found.append(section.title)
        take(section.body)
        for child in section.children:
            found.append(child.title)
            take(child.body)
            for grandchild in child.children:
                found.append(grandchild.title)
                take(grandchild.body)
    return found


def parser_covers_source(markdown: str, preamble, sections) -> list[str]:
    blob = ''.join(visible(text) for text in needed_strings(preamble, sections))
    missing = []
    lines = markdown.splitlines()
    index = 0
    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped or stripped == '---' or stripped.startswith('```') or is_sep_row(raw):
            index += 1
            continue
        if stripped.startswith('|') and index + 1 < len(lines) and is_sep_row(lines[index + 1]):
            while index < len(lines) and lines[index].strip().startswith('|'):
                if not is_sep_row(lines[index]):
                    for cell in split_row(lines[index]):
                        token = visible(cell)
                        if token and token not in blob:
                            missing.append(cell)
                index += 1
            continue
        if stripped.startswith('#'):
            payload = stripped.lstrip('#').strip()
        elif stripped.startswith('>'):
            payload = stripped[1:].lstrip()
        elif ITEM_RE.match(raw):
            payload = ITEM_RE.match(raw).group(3).strip()
        else:
            payload = stripped
        token = visible(payload)
        if token and token not in blob:
            missing.append(payload)
        index += 1
    return missing


def _rgb(hex_color: str) -> RGBColor:
    return RGBColor(int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16))


def _set_run_font(run, size, bold, color, ascii_font, east_font, highlight, italic):
    run.bold = bold
    run.italic = italic
    run.font.size = Pt(size)
    run.font.name = ascii_font
    if color:
        run.font.color.rgb = _rgb(color)
    if highlight:
        run.font.highlight_color = WD_COLOR_INDEX.YELLOW
    rpr = run._element.get_or_add_rPr()
    fonts = rpr.find(qn('w:rFonts'))
    if fonts is None:
        fonts = OxmlElement('w:rFonts')
        rpr.insert(0, fonts)
    fonts.set(qn('w:ascii'), ascii_font)
    fonts.set(qn('w:hAnsi'), ascii_font)
    fonts.set(qn('w:cs'), ascii_font)
    fonts.set(qn('w:eastAsia'), east_font)
    size_cs = rpr.find(qn('w:szCs'))
    if size_cs is None:
        size_cs = OxmlElement('w:szCs')
        rpr.append(size_cs)
    size_cs.set(qn('w:val'), str(int(round(size * 2))))


def _snap_off(paragraph):
    ppr = paragraph._p.get_or_add_pPr()
    snap = ppr.find(qn('w:snapToGrid'))
    if snap is None:
        snap = OxmlElement('w:snapToGrid')
        ppr.insert_element_before(snap, 'w:spacing', 'w:ind', 'w:jc', 'w:outlineLvl')
    snap.set(qn('w:val'), '0')


def _shade_paragraph(paragraph, fill: str):
    ppr = paragraph._p.get_or_add_pPr()
    shade = ppr.find(qn('w:shd'))
    if shade is None:
        shade = OxmlElement('w:shd')
        ppr.insert_element_before(shade, 'w:snapToGrid', 'w:spacing', 'w:ind', 'w:jc')
    shade.set(qn('w:val'), 'clear')
    shade.set(qn('w:color'), 'auto')
    shade.set(qn('w:fill'), fill)


def _outline(paragraph, level: int):
    ppr = paragraph._p.get_or_add_pPr()
    outline = OxmlElement('w:outlineLvl')
    outline.set(qn('w:val'), str(level))
    ppr.append(outline)


def _apply_paragraph(paragraph, *, align, before, after, line, first, left, keep_next):
    fmt = paragraph.paragraph_format
    fmt.alignment = {
        'justify': WD_ALIGN_PARAGRAPH.JUSTIFY,
        'center': WD_ALIGN_PARAGRAPH.CENTER,
        'left': WD_ALIGN_PARAGRAPH.LEFT,
        'right': WD_ALIGN_PARAGRAPH.RIGHT,
    }[align]
    fmt.space_before = Pt(before)
    fmt.space_after = Pt(after)
    fmt.line_spacing = line
    fmt.line_spacing_rule = WD_LINE_SPACING.MULTIPLE
    if first:
        fmt.first_line_indent = Twips(first)
    if left:
        fmt.left_indent = Twips(left)
    fmt.keep_with_next = keep_next
    _snap_off(paragraph)


def _emit_run(paragraph, piece, *, size, bold, color, ascii_font, east_font, highlight, italic):
    run = paragraph.add_run(piece)
    _set_run_font(run, size, bold, color, ascii_font, east_font, highlight, italic)


def _paint(paragraph, text, *, size, bold, color, ascii_font, east_font, highlight, italic, code_size):
    cleaned = remove_emoji(text).strip()
    # 只去掉表情被删掉后、加粗记号内侧多出来的空格，保留「- **」前面的空格。
    cleaned = re.sub(r'\*\*[ \t]+', '**', cleaned)
    for kind, piece in runs_from(cleaned):
        if not piece:
            continue
        if kind == 'code':
            if piece.startswith('【') and piece.endswith('】'):
                _emit_run(paragraph, piece, size=size, bold=True, color=RED if color != RED_HEAD else RED_HEAD,
                          ascii_font=ascii_font, east_font=east_font, highlight=highlight, italic=False)
            else:
                _emit_run(paragraph, piece, size=code_size, bold=True, color=color, ascii_font='Consolas',
                          east_font='宋体', highlight=highlight or color in (RED, RED_HEAD), italic=False)
            continue
        if kind == 'rhythm':
            _emit_run(paragraph, piece, size=size, bold=True, color=RHYTHM, ascii_font=ascii_font,
                      east_font=east_font, highlight=highlight, italic=False)
            continue
        if kind == 'italic':
            _emit_run(paragraph, piece, size=max(size - 1, 11), bold=True, color=ORANGE, ascii_font=ascii_font,
                      east_font=east_font, highlight=False, italic=False)
            continue
        if color not in (RED, RED_HEAD, BLUE) and '【' in piece:
            pos = 0
            for match in CUE_RE.finditer(piece):
                if match.start() > pos:
                    _emit_run(paragraph, piece[pos:match.start()], size=size, bold=bold or kind == 'bold',
                              color=color, ascii_font=ascii_font, east_font=east_font, highlight=highlight, italic=italic)
                _emit_run(paragraph, match.group(0), size=size, bold=True, color=RED, ascii_font=ascii_font,
                          east_font=east_font, highlight=highlight, italic=False)
                pos = match.end()
            if pos < len(piece):
                _emit_run(paragraph, piece[pos:], size=size, bold=bold or kind == 'bold', color=color,
                          ascii_font=ascii_font, east_font=east_font, highlight=highlight, italic=italic)
            continue
        _emit_run(paragraph, piece, size=size, bold=bold or kind == 'bold', color=color, ascii_font=ascii_font,
                  east_font=east_font, highlight=highlight, italic=italic)


def add_text(doc, text, *, size=14, bold=False, color=None, align='justify', highlight=False,
             first=0, left=0, before=0, after=6, line=1.5, keep_next=False, ascii_font='Times New Roman',
             east_font='宋体', italic=False, code_size=11, shade=None, outline=None):
    if not remove_emoji(text).strip():
        return None
    paragraph = doc.add_paragraph()
    _apply_paragraph(
        paragraph,
        align=align,
        before=before,
        after=after,
        line=line,
        first=first,
        left=left,
        keep_next=keep_next,
    )
    if shade:
        _shade_paragraph(paragraph, shade)
    if outline is not None:
        _outline(paragraph, outline)
    _paint(
        paragraph,
        text,
        size=size,
        bold=bold,
        color=color,
        ascii_font=ascii_font,
        east_font=east_font,
        highlight=highlight,
        italic=italic,
        code_size=code_size,
    )
    return paragraph


def add_code_block(doc, raw: str):
    lines = raw.split('\n')
    usable = [line for line in lines if line.strip()]
    if not usable:
        return
    for offset, line in enumerate(usable):
        paragraph = doc.add_paragraph()
        _apply_paragraph(
            paragraph,
            align='left',
            before=4 if offset == 0 else 0,
            after=4 if offset == len(usable) - 1 else 0,
            line=1.08,
            first=0,
            left=160,
            keep_next=offset != len(usable) - 1,
        )
        _shade_paragraph(paragraph, 'F4F4F4')
        _snap_off(paragraph)
        # 按空格软换行，不插入可见字符，校验时文本仍然连续。
        width = 0
        buffer = []

        def flush(break_before=False):
            if not buffer:
                return
            if break_before:
                run = paragraph.add_run()
                run._r.append(OxmlElement('w:br'))
            run = paragraph.add_run(''.join(buffer))
            _set_run_font(run, 11, True, None, 'Consolas', '宋体', False, False)
            buffer.clear()

        for char in line:
            weight = 2 if ord(char) > 127 else 1
            if buffer and width + weight > 78 and char == ' ':
                buffer.append(char)
                flush()
                width = 0
                continue
            if buffer and width + weight > 86:
                flush(break_before=True)
                width = 0
            buffer.append(char)
            width += weight
        flush()


def add_styled(doc, kind: str, text: str, *, compact_cue=False):
    if kind == 'code':
        add_code_block(doc, text)
        return
    if kind == 'speech':
        add_text(doc, text, size=14, color=BLACK, align='justify', first=560, before=2, after=8, line=1.5)
    elif kind == 'body':
        add_text(doc, text, size=14, align='justify', first=560, before=0, after=6, line=1.5)
    elif kind == 'bullet':
        add_text(doc, text, size=14, align='justify', left=280, before=0, after=4, line=1.5)
    elif kind == 'cue':
        add_text(doc, text, size=14, bold=True, color=RED, align='left', before=2, after=2,
                 line=1.15 if compact_cue else 1.5, keep_next=True)
    elif kind == 'action':
        add_text(
            doc, text, size=12, bold=True, highlight=True, align='left', left=220,
            before=1, after=4, line=1.5, code_size=11,
        )
    elif kind == 'sync':
        add_text(doc, text, size=14, bold=True, color=BLUE, align='justify', left=220, before=1, after=4, line=1.5)
    elif kind == 'aside':
        add_text(doc, text, size=12, bold=True, color=ORANGE, align='left', left=220, before=1, after=4, line=1.5)
    elif kind == 'label':
        add_text(doc, text, size=11, bold=True, color=GRAY, align='left', before=8, after=2, line=1.08, keep_next=True)
    elif kind == 'h2':
        add_text(
            doc, f'【{text}】', size=14, bold=True, color=RED_HEAD, align='left',
            before=14, after=6, line=1.15, keep_next=True, outline=1,
        )
    elif kind == 'h3':
        add_text(
            doc, f'【{text}】', size=14, bold=True, color=RED, align='left',
            before=12, after=4, line=1.15, keep_next=True, outline=2,
        )
    elif kind == 'title':
        add_text(
            doc, text, size=18, bold=True, color=BLACK, align='center',
            before=0, after=4, line=1.15, ascii_font='宋体', east_font='宋体', outline=0,
        )
    elif kind == 'subtitle':
        add_text(doc, text, size=14, bold=True, align='center', before=0, after=8, line=1.15, ascii_font='宋体', east_font='宋体')
    else:
        add_text(doc, text, size=14, align='justify', before=0, after=6, line=1.5)


def add_relay(doc, who: str, line: str, viewer: str, keep_next: bool):
    spoken = viewer and who in (viewer, '四人齐声')
    paragraph = doc.add_paragraph()
    _apply_paragraph(paragraph, align='justify', before=0, after=2, line=1.5,
                     first=560 if spoken else 0, left=0 if spoken else 220, keep_next=keep_next)
    paragraph.paragraph_format.keep_together = True
    _emit_run(paragraph, f'{who}：', size=11, bold=True, color=GRAY if spoken else BLUE,
              ascii_font='Times New Roman', east_font='宋体', highlight=False, italic=False)
    _emit_run(paragraph, flatten(line), size=14, bold=False, color=BLACK if spoken else BLUE,
              ascii_font='Times New Roman', east_font='宋体', highlight=False, italic=False)


def _set_cell_shading(cell, fill: str):
    tcpr = cell._tc.get_or_add_tcPr()
    shade = tcpr.find(qn('w:shd'))
    if shade is None:
        shade = OxmlElement('w:shd')
        tcpr.append(shade)
    shade.set(qn('w:val'), 'clear')
    shade.set(qn('w:color'), 'auto')
    shade.set(qn('w:fill'), fill)


def _set_table_borders(table):
    tblpr = table._tbl.tblPr
    borders = tblpr.find(qn('w:tblBorders'))
    if borders is None:
        borders = OxmlElement('w:tblBorders')
        tblpr.insert_element_before(borders, 'w:tblLayout', 'w:tblLook')
    for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
        element = borders.find(qn(f'w:{edge}'))
        if element is None:
            element = OxmlElement(f'w:{edge}')
            borders.append(element)
        element.set(qn('w:val'), 'single')
        element.set(qn('w:sz'), '4')
        element.set(qn('w:space'), '0')
        element.set(qn('w:color'), 'B0B0B0')


def _set_table_width(table, widths: list[int]):
    tblpr = table._tbl.tblPr
    total = sum(widths)
    tblw = tblpr.find(qn('w:tblW'))
    if tblw is None:
        tblw = OxmlElement('w:tblW')
        tblpr.append(tblw)
    tblw.set(qn('w:w'), str(total))
    tblw.set(qn('w:type'), 'dxa')
    layout = tblpr.find(qn('w:tblLayout'))
    if layout is None:
        layout = OxmlElement('w:tblLayout')
        tblpr.append(layout)
    layout.set(qn('w:type'), 'fixed')
    grid = table._tbl.find(qn('w:tblGrid'))
    cols = list(grid)
    for col, width in zip(cols, widths):
        col.set(qn('w:w'), str(width))
    for row in table.rows:
        for cell, width in zip(row.cells, widths):
            tcpr = cell._tc.get_or_add_tcPr()
            tcw = tcpr.find(qn('w:tcW'))
            if tcw is None:
                tcw = OxmlElement('w:tcW')
                tcpr.append(tcw)
            tcw.set(qn('w:w'), str(width))
            tcw.set(qn('w:type'), 'dxa')


def _column_widths(rows: list[list[str]]) -> list[int]:
    columns = max(len(row) for row in rows)
    weights = [4] * columns
    for row in rows:
        for index, cell in enumerate(row):
            width = min(max(len(flatten(cell)), 4), 36)
            weights[index] = max(weights[index], width)
    total = sum(weights) or 1
    widths = [max(700, int(CONTENT_W * weight / total)) for weight in weights]
    drift = CONTENT_W - sum(widths)
    widths[-1] += drift
    return widths


def add_table(doc, rows: list[list[str]]):
    if not rows:
        return
    columns = max(len(row) for row in rows)
    normalized = [row + [''] * (columns - len(row)) for row in rows]
    table = doc.add_table(rows=len(normalized), cols=columns)
    table.autofit = False
    _set_table_borders(table)
    widths = _column_widths(normalized)
    for r_index, row in enumerate(normalized):
        for c_index, text in enumerate(row):
            cell = table.cell(r_index, c_index)
            paragraph = cell.paragraphs[0]
            for run in list(paragraph.runs):
                run._element.getparent().remove(run._element)
            _apply_paragraph(paragraph, align='left', before=1, after=1, line=1.05, first=0, left=0, keep_next=False)
            _paint(
                paragraph,
                text,
                size=10.5,
                bold=r_index == 0,
                color=BLACK,
                ascii_font='Times New Roman',
                east_font='宋体',
                highlight=False,
                italic=False,
                code_size=10.5,
            )
            if r_index == 0:
                _set_cell_shading(cell, 'F2F2F2')
        if r_index == 0:
            trpr = table.rows[0]._tr.get_or_add_trPr()
            header = OxmlElement('w:tblHeader')
            header.set(qn('w:val'), 'true')
            trpr.append(header)
    _set_table_width(table, widths)
    spacer = doc.add_paragraph()
    _apply_paragraph(spacer, align='left', before=0, after=4, line=1.0, first=0, left=0, keep_next=False)


def configure_document(doc: Document, footer_left: str):
    zoom = doc.settings.element.find(qn('w:zoom'))
    if zoom is not None and zoom.get(qn('w:percent')) is None:
        zoom.set(qn('w:percent'), '100')
    section = doc.sections[0]
    section.page_width = Twips(PAGE_W)
    section.page_height = Twips(PAGE_H)
    section.top_margin = Twips(MAR_V)
    section.bottom_margin = Twips(MAR_V)
    section.left_margin = Twips(MAR_H)
    section.right_margin = Twips(MAR_H)
    section.header_distance = Twips(851)
    section.footer_distance = Twips(992)
    section.gutter = Twips(0)
    sectpr = section._sectPr
    grid = sectpr.find(qn('w:docGrid'))
    if grid is None:
        grid = OxmlElement('w:docGrid')
        sectpr.append(grid)
    grid.set(qn('w:type'), 'lines')
    grid.set(qn('w:linePitch'), '312')
    grid.set(qn('w:charSpace'), '0')
    cols = sectpr.find(qn('w:cols'))
    if cols is None:
        cols = OxmlElement('w:cols')
        sectpr.append(cols)
    cols.set(qn('w:num'), '1')
    cols.set(qn('w:space'), '425')
    if doc.paragraphs and not doc.paragraphs[0].text:
        doc.paragraphs[0]._element.getparent().remove(doc.paragraphs[0]._element)

    normal = doc.styles['Normal']
    normal.font.name = 'Times New Roman'
    normal.font.size = Pt(14)
    normal.font.color.rgb = _rgb(BLACK)
    rpr = normal.element.get_or_add_rPr()
    fonts = rpr.find(qn('w:rFonts'))
    if fonts is None:
        fonts = OxmlElement('w:rFonts')
        rpr.append(fonts)
    fonts.set(qn('w:ascii'), 'Times New Roman')
    fonts.set(qn('w:hAnsi'), 'Times New Roman')
    fonts.set(qn('w:eastAsia'), '宋体')
    fonts.set(qn('w:cs'), 'Times New Roman')
    lang = rpr.find(qn('w:lang'))
    if lang is None:
        lang = OxmlElement('w:lang')
        rpr.append(lang)
    lang.set(qn('w:val'), 'en-US')
    lang.set(qn('w:eastAsia'), 'zh-CN')
    normal.paragraph_format.line_spacing = 1.5

    footer = section.footer
    footer.is_linked_to_previous = False
    paragraph = footer.paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
    _snap_off(paragraph)
    left = paragraph.add_run(footer_left + '    ')
    _set_run_font(left, 9, False, GRAY, 'Times New Roman', '宋体', False, False)
    _add_page_field(paragraph)
    doc.core_properties.title = footer_left
    doc.core_properties.subject = '知途慧伴 · 楚灵智造 现场逐字稿'
    doc.core_properties.category = '逐字稿'


def _add_page_field(paragraph):
    run = paragraph.add_run()
    begin = OxmlElement('w:fldChar')
    begin.set(qn('w:fldCharType'), 'begin')
    run._r.append(begin)
    shown = paragraph.add_run()
    text = OxmlElement('w:instrText')
    text.set(qn('xml:space'), 'preserve')
    text.text = ' PAGE '
    shown._r.append(text)
    end_run = paragraph.add_run()
    end = OxmlElement('w:fldChar')
    end.set(qn('w:fldCharType'), 'end')
    end_run._r.append(end)
    for item in (run, shown, end_run):
        _set_run_font(item, 9, False, GRAY, 'Times New Roman', '宋体', False, False)


def render_blocks_flow(doc, blocks, tables=True):
    for block in blocks:
        if block.kind == 'hr':
            continue
        if block.kind == 'h1':
            add_styled(doc, 'subtitle', block.text)
        elif block.kind == 'h2':
            add_styled(doc, 'h2', block.text)
        elif block.kind == 'h3':
            add_styled(doc, 'h3', block.text)
        elif block.kind == 'h4':
            add_styled(doc, 'h3', block.text)
        elif block.kind == 'p':
            add_styled(doc, 'body', block.text)
        elif block.kind == 'quote':
            for line in block.lines:
                add_styled(doc, 'body', line)
        elif block.kind in ('ul', 'ol'):
            for marker, text in block.items:
                add_styled(doc, 'bullet', f'{marker} {text}')
        elif block.kind == 'code':
            add_code_block(doc, block.raw)
        elif block.kind == 'table':
            if tables:
                add_table(doc, block.rows)
            else:
                for row in block.rows:
                    add_styled(doc, 'bullet', '｜'.join(cell for cell in row if cell))


def render_section_flow(doc, section: Section, tables=True, page_break=False):
    if page_break:
        doc.add_page_break()
    add_styled(doc, 'h2', section.title)
    render_blocks_flow(doc, section.body, tables=tables)
    for child in section.children:
        add_styled(doc, 'h3', child.title)
        render_blocks_flow(doc, child.body, tables=tables)
        for grandchild in child.children:
            add_styled(doc, 'h3', grandchild.title)
            render_blocks_flow(doc, grandchild.body, tables=tables)


def scene_events(leaf: Leaf, viewer: str):
    support = viewer and viewer != leaf.main
    shared = leaf.part.startswith(('序幕一', '终章'))
    for kind, payload in iter_events(leaf.body):
        if kind == 'sync' and viewer:
            if viewer == leaf.main or channel_of(payload) not in ('', viewer):
                continue
        if support and kind not in ('cue', 'sync', 'relay'):
            if kind == 'speech' and HANDOFF_RE.search(payload):
                kind = 'sync'
            elif kind == 'label' and payload in ('**【全员/接力口播】**', '**四人接力口播**'):
                pass
            elif shared and kind in ('action', 'aside'):
                pass
            elif kind != 'aside' or viewer not in flatten(payload):
                continue
        yield kind, payload


def render_scene(doc, leaf: Leaf, viewer: str = ''):
    add_styled(doc, 'h3', leaf.title)
    events = list(scene_events(leaf, viewer))
    has_relay = any(kind == 'relay' for kind, _ in events)
    for index, (kind, payload) in enumerate(events):
        if kind == 'relay':
            keep_next = index + 1 < len(events) and events[index + 1][0] == 'relay'
            add_relay(doc, *payload, viewer, keep_next)
        elif kind == 'table':
            add_table(doc, payload)
        else:
            add_styled(doc, kind, payload, compact_cue=has_relay)


def add_legend(doc):
    add_styled(doc, 'h3', '手持稿体例（灰字不念）')
    add_text(doc, '黑字四号：嘴里要念的口播。', size=14, first=0, after=2, line=1.15)
    add_text(doc, '红字加粗：分镜、舞台站位、大屏 PPT 与导播分屏口令。', size=14, bold=True, color=RED, first=0, after=2, line=1.15)
    add_text(doc, '蓝字：手上要做的同步动作，以及要听别人说的句子，不要跟念。', size=14, bold=True, color=BLUE, first=0, after=2, line=1.15)
    add_text(doc, '黄底：现场步骤、按钮和要发出的口令原文，照做不念。', size=12, bold=True, highlight=True, first=0, after=2, line=1.15)
    add_text(doc, '橙红小字：卡点、可剪步骤和严禁事项，只看不念。', size=12, bold=True, color=ORANGE, first=0, after=2, line=1.15)
    add_text(doc, '灰字：栏目标题。等宽小字：终端命令，照原样敲。', size=11, bold=True, color=GRAY, first=0, after=6, line=1.15)


def find_child(section: Section, prefix: str) -> Section | None:
    for child in section.children:
        if child.title.startswith(prefix) or prefix in child.title:
            return child
    return None


def render_person(path: Path, role_name: str, channel: str, preamble, sections, leaves):
    doc = Document()
    configure_document(doc, f'{path.stem}  只念黑字  蓝字动手  红字导播  黄底照做  橙字不念')
    add_styled(doc, 'title', f'{role_name} 逐字稿')
    for block in preamble:
        if block.kind == 'h1':
            add_styled(doc, 'subtitle', block.text)
        elif block.kind == 'quote' and any(key in flatten('\n'.join(block.lines)) for key in ('总时长', '双大屏', '定位')):
            for line in block.lines:
                add_styled(doc, 'body', line)
    add_text(
        doc,
        f'本册是 {channel} 上台手持稿。你主讲的段落是完整口播；别人主讲时只保留你的「手不停」和需要听的句子。',
        size=14, first=0, after=6, line=1.5,
    )
    add_legend(doc)

    rules = find_section(sections, '一、')
    rhythm = find_child(rules, '1.3')
    if rhythm:
        add_styled(doc, 'h3', rhythm.title)
        render_blocks_flow(doc, rhythm.body, tables=False)

    current_part = None
    for leaf in leaves:
        if leaf.part != leaf.title and leaf.part != current_part:
            current_part = leaf.part
            add_styled(doc, 'h2', leaf.part if leaf.main == channel else f'{leaf.part}｜{channel} 手不停，不念别人的稿')
        render_scene(doc, leaf, channel)

    doc.add_page_break()
    add_styled(doc, 'h2', f'{channel} 赛前窗口、核对、应急与不许说错的事实')
    layout = find_section(sections, '附录 A')
    add_styled(doc, 'h3', layout.title)
    render_blocks_flow(doc, [block for block in layout.body if block.kind != 'table'], tables=False)
    for block in layout.body:
        if block.kind != 'table':
            continue
        header = block.rows[0]
        for row in block.rows[1:]:
            if channel in row[0]:
                for name, cell in zip(header, row):
                    add_styled(doc, 'bullet', f'{flatten(name)}：{cell}')

    checklist = find_section(sections, '三、')
    add_styled(doc, 'h3', checklist.title)
    render_blocks_flow(doc, checklist.body, tables=False)

    emergency = find_section(sections, '附录 C')
    add_styled(doc, 'h3', emergency.title)
    render_blocks_flow(doc, [block for block in emergency.body if block.kind != 'table'], tables=False)
    cases = emergency_cases(channel)
    for block in emergency.body:
        if block.kind != 'table':
            continue
        header = block.rows[0]
        for row in block.rows[1:]:
            if flatten(row[0]) in cases:
                add_styled(doc, 'aside', flatten(row[0]))
                for name, cell in zip(header[1:], row[1:]):
                    add_styled(doc, 'bullet', f'{flatten(name)}：{cell}')

    facts = find_child(rules, '1.2')
    if facts:
        add_styled(doc, 'h3', facts.title)
        render_blocks_flow(doc, facts.body, tables=False)

    if channel == 'CH4':
        appendix_d = find_section(sections, '附录 D')
        add_styled(doc, 'h3', appendix_d.title)
        render_blocks_flow(doc, appendix_d.body, tables=False)

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)


def render_index(doc, leaves: list[Leaf]):
    doc.add_page_break()
    add_styled(doc, 'h2', '四、全场分镜逐字演讲稿与同步实操脚本')
    add_text(
        doc,
        '先按索引找当前分镜。各段保留完整口播供导播对点，红字是站位与大屏口令，黄底是主讲实操，蓝字是非主讲同步和全员接力。导播不跟念工程师台词。',
        size=14, first=560, after=8, line=1.5,
    )
    rows = [['时间', '段落', '主讲', '手持稿']]
    file_of = {code: f'{number} {name} 逐字稿' for number, code, name in ROLES if code}
    for leaf in leaves:
        match = re.search(r'\d{2}:\d{2}\s*[–—-]\s*\d{2}:\d{2}', leaf.title)
        when = match.group(0) if match else ''
        rows.append([when, leaf.title, leaf.main, file_of.get(leaf.main, '')])
    add_table(doc, rows)
    current = None
    for leaf in leaves:
        if leaf.part != current:
            current = leaf.part
            if leaf.part != leaf.title:
                add_styled(doc, 'h3', leaf.part)
        render_scene(doc, leaf)


def render_control(path: Path, preamble, sections, leaves):
    doc = Document()
    configure_document(doc, f'{path.stem}  导播场控  红字口令  蓝字协同  橙字应急')
    add_styled(doc, 'title', '总控与分屏调度 逐字稿')
    render_blocks_flow(doc, preamble, tables=True)
    add_legend(doc)
    for section in sections:
        if section.title.startswith('四、'):
            render_index(doc, leaves)
        else:
            render_section_flow(doc, section, tables=True, page_break=not section.title.startswith('一、'))
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)


def xml_text(element) -> str:
    return ''.join(node.text or '' for node in element.iter(qn('w:t')))


def compact(text: str) -> str:
    return re.sub(r'\s+', '', text)


def validate_output(path, viewer, leaves, emergency_rows):
    def require(ok, detail):
        if not ok:
            raise SystemExit(f'{path.name}：{detail}')

    with zipfile.ZipFile(path) as package:
        require(package.testzip() is None, 'ZIP 校验失败')
        root = ET.fromstring(package.read('word/document.xml'))
        styles = ET.fromstring(package.read('word/styles.xml'))
        footer = ET.fromstring(package.read('word/footer1.xml'))
        metadata = package.read('docProps/core.xml').decode('utf-8')
    ns = {'w': W_NS}
    normal = styles.find("w:style[@w:styleId='Normal']", ns)

    def attr(node, tag, name='val'):
        element = node.find(tag, ns)
        return element.get(qn(f'w:{name}')) if element is not None else None

    def body_font(node):
        return (attr(node, 'w:rPr/w:rFonts', 'ascii') == 'Times New Roman'
                and attr(node, 'w:rPr/w:rFonts', 'eastAsia') == '宋体'
                and attr(node, 'w:rPr/w:sz') == '28')

    def body_spacing(node):
        return (attr(node, 'w:pPr/w:spacing', 'line') == '360'
                and attr(node, 'w:pPr/w:spacing', 'lineRule') == 'auto')

    require(body_font(normal) and body_spacing(normal), '正文默认字体、字号或行距不符')
    require(any((node.text or '').strip() == 'PAGE' for node in footer.iter(qn('w:instrText'))), '页脚缺少页码')
    require(bool(root.findall('.//w:tbl', ns)) == (not viewer), '总控与手持稿的表格布局不符')
    for part in (root, footer):
        for paragraph in part.iter(qn('w:p')):
            line = xml_text(paragraph)
            require(not re.search(r'\*\*|`|^\s*>|\ufffd', line) and not EMOJI_RE.search(line),
                    f'发现原始 Markdown、emoji 或乱码：{line[:80]}')
    blob = compact(xml_text(root))
    for forbidden in (Path(LEGACY_DOCX).stem, '知学侠'):
        require(compact(forbidden) not in blob + compact(xml_text(footer) + metadata), f'发现旧名：{forbidden}')
    for row in emergency_rows:
        if not viewer or flatten(row[0]) in emergency_cases(viewer):
            require(all(visible(cell) in blob for cell in row), f'缺少附录 C 情形：{row[0]}')

    paragraphs = root.findall('w:body/w:p', ns)
    texts = [compact(xml_text(p)) for p in paragraphs]
    starts = [texts.index(visible(f'【{leaf.title}】')) for leaf in leaves]
    require(starts == sorted(set(starts)), '分镜顺序错误')
    for leaf, start, end in zip(leaves, starts, starts[1:] + [len(texts)]):
        require(attr(paragraphs[start], 'w:r/w:rPr/w:color') == RED, f'分镜标题不是红字：{leaf.title}')
        cursor = start + 1
        for kind, payload in scene_events(leaf, viewer):
            if kind in ('table', 'code'):
                continue
            if kind == 'relay':
                who, line = payload
                token = visible(f'{who}：{line}')
            else:
                token = visible(payload)
            require(token in texts[cursor:end], f'{leaf.title} 缺少或错序：{token[:80]}')
            cursor = texts.index(token, cursor, end) + 1
            paragraph = paragraphs[cursor - 1]
            runs = [run for run in paragraph.findall('w:r', ns) if xml_text(run)]
            if kind == 'relay':
                spoken = viewer and who in (viewer, '四人齐声')
                require(len(runs) == 2 and body_font(runs[1]) and body_spacing(paragraph)
                        and attr(runs[1], 'w:rPr/w:i') == '0' and attr(runs[1], 'w:rPr/w:b') == '0'
                        and attr(runs[1], 'w:rPr/w:color') == (BLACK if spoken else BLUE),
                        f'接力台词字体或颜色不符：{token[:80]}')
            elif kind in ('cue', 'sync', 'speech'):
                color = {'cue': RED, 'sync': BLUE, 'speech': BLACK}[kind]
                require(all(attr(run, 'w:rPr/w:color') == color for run in runs),
                        f'口播或提示颜色不符：{token[:80]}')
                if kind == 'speech':
                    require(body_spacing(paragraph) and all(body_font(run) for run in runs),
                            f'主讲口播字体或行距不符：{token[:80]}')
            elif kind == 'action':
                require(all(attr(run, 'w:rPr/w:highlight') == 'yellow' for run in runs),
                        f'实操缺少黄底：{token[:80]}')
    return blob


def sectpr_ok(path: Path) -> tuple[bool, str]:
    with zipfile.ZipFile(path) as package:
        root = ET.fromstring(package.read('word/document.xml'))
    sect = root.find(f'.//{{{W_NS}}}sectPr')
    size = sect.find(f'{{{W_NS}}}pgSz')
    margin = sect.find(f'{{{W_NS}}}pgMar')
    ok = (
        size.get(f'{{{W_NS}}}w') == str(PAGE_W)
        and size.get(f'{{{W_NS}}}h') == str(PAGE_H)
        and margin.get(f'{{{W_NS}}}top') == str(MAR_V)
        and margin.get(f'{{{W_NS}}}bottom') == str(MAR_V)
        and margin.get(f'{{{W_NS}}}left') == str(MAR_H)
        and margin.get(f'{{{W_NS}}}right') == str(MAR_H)
    )
    detail = (
        f"pgSz={size.get(f'{{{W_NS}}}w')}x{size.get(f'{{{W_NS}}}h')} "
        f"mar={margin.get(f'{{{W_NS}}}top')}/{margin.get(f'{{{W_NS}}}right')}/"
        f"{margin.get(f'{{{W_NS}}}bottom')}/{margin.get(f'{{{W_NS}}}left')}"
    )
    return ok, detail


def document_stats(path: Path) -> dict:
    with zipfile.ZipFile(path) as package:
        xml = package.read('word/document.xml')
        root = ET.fromstring(xml)
    paragraphs = list(root.iter(f'{{{W_NS}}}p'))
    tables = list(root.iter(f'{{{W_NS}}}tbl'))
    text = ''.join(node.text or '' for node in root.iter(f'{{{W_NS}}}t'))
    # 按四号 1.5 倍、版心约 29 个汉字一行、约 32 行一页估算。
    units = 0
    for char in text:
        units += 2 if ord(char) > 127 else 1
    lines = max(1, units / 58)
    pages = max(1, round(lines / 32 + len(tables) * 0.35))
    return {
        'paragraphs': len(paragraphs),
        'tables': len(tables),
        'chars': len(text),
        'bytes': path.stat().st_size,
        'pages': pages,
        'xml': len(xml),
    }


def self_check_tokens():
    assert flatten('**加粗**`代码`*斜体*') == '加粗代码斜体'
    assert flatten('[系统功能说明文档.md](./系统功能说明文档.md)') == '系统功能说明文档.md'
    assert flatten('node --test tests/test_*.js tests/test_*.mjs') == 'node --test tests/test_*.js tests/test_*.mjs'
    assert '（停）' in flatten('大家好（停）继续')
    sample = '**🎙️ CH1 主讲口播**'
    assert 'CH1 主讲口播' in flatten(sample)


def main():
    self_check_tokens()
    if not SRC.is_file():
        raise SystemExit(f'找不到源稿：{SRC}')
    markdown = SRC.read_text(encoding='utf-8')
    preamble, sections = build_tree(parse_blocks(markdown))
    script = find_section(sections, '四、')
    leaves = collect_leaves(script)
    if len(leaves) != 15 or any(not leaf.main for leaf in leaves):
        raise SystemExit(f'预期 15 段分镜且段段有主讲，实际解析到 {len(leaves)} 段。')
    relay_counts = {'序幕一': 10, '序幕二': 3, '终章一': 5, '终章二': 10}
    actual_relays = {
        leaf.part.split('｜', 1)[0]: sum(kind == 'relay' for kind, _ in iter_events(leaf.body))
        for leaf in leaves if leaf.part.startswith(('序幕', '终章')) and leaf.main == 'CH3'
    }
    if actual_relays != relay_counts:
        raise SystemExit(f'序幕或终章的主讲归属或接力句数不符：{actual_relays}')
    emergency = find_section(sections, '附录 C')
    emergency_rows = [row for block in emergency.body if block.kind == 'table' for row in block.rows[1:]]
    expected_cases = set().union(*(emergency_cases(channel) for channel in ROLE_EMERGENCY))
    actual_cases = {flatten(row[0]) for row in emergency_rows}
    if actual_cases != expected_cases or len(emergency_rows) != len(expected_cases):
        raise SystemExit('附录 C 的情形与手持稿分配不一致。')
    parser_missing = parser_covers_source(markdown, preamble, sections)
    if parser_missing:
        preview = '\n'.join(parser_missing[:12])
        raise SystemExit(f'解析器漏了 {len(parser_missing)} 处源稿文字，例如：\n{preview}')

    OUT.mkdir(parents=True, exist_ok=True)
    outputs = [(OUT / f'{number} {name} 逐字稿.docx', channel, name) for number, channel, name in ROLES]
    (OUT / LEGACY_DOCX).unlink(missing_ok=True)
    unexpected = set(OUT.iterdir()) - {path for path, _, _ in outputs}
    if unexpected:
        raise SystemExit(f'逐字稿目录有额外文件：{", ".join(path.name for path in sorted(unexpected))}')
    for path, channel, name in outputs:
        if channel:
            render_person(path, name, channel, preamble, sections, leaves)
        else:
            render_control(path, preamble, sections, leaves)

    control_blob = ''
    print('生成完成')
    for path, channel, _ in outputs:
        ok, detail = sectpr_ok(path)
        if not ok:
            raise SystemExit(f'{path.name} 页面不符：{detail}')
        stats = document_stats(path)
        blob = validate_output(path, channel, leaves, emergency_rows)
        if not channel:
            control_blob = blob
        print(
            f"{path.name}  OOXML OK  {detail}  "
            f"段落 {stats['paragraphs']}  表格 {stats['tables']}  "
            f"字符 {stats['chars']}  估算 {stats['pages']} 页  "
            f"{stats['bytes']} 字节"
        )
    missing = []
    source_texts = needed_strings(preamble, sections)
    for text in source_texts:
        match = RELAY_RE.fullmatch(text)
        token = visible(f'{match[1]}：{match[2]}' if match else text)
        if token and token not in control_blob:
            missing.append(text.replace('\n', ' ')[:180])
    if missing:
        print(f'有 {len(missing)} 处源稿文字没有进入总控稿，前 15 条：')
        for item in missing[:15]:
            print(' -', item)
        raise SystemExit(1)
    print(f'源稿文字覆盖率 100%：总控稿包含全部 {len(source_texts)} 个文本块，手持稿逐场验证台词与提示。')


if __name__ == '__main__':
    main()
