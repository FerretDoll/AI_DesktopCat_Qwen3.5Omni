"""Shared report data and local file rendering."""

import asyncio
import os
from dataclasses import dataclass
from datetime import date, timedelta
from html import escape
from io import BytesIO
from pathlib import Path
from threading import Lock

from aiohttp import web


ROOT = Path(__file__).resolve().parents[1]
FONT_FILE = 'NotoSansSC-Regular.ttf'
FONT_PATH = ROOT / 'desktopcat' / 'assets' / 'report-font' / FONT_FILE
PDF_LOCK = Lock()
SUMMARY_COLUMNS = ('完成次数', '首次独立答对', '提示次数', '未听清轮次')
SUMMARY_KEYS = ('completed', 'correct', 'hints', 'unclear')
PDF_COLUMN_RATIOS = {
    3: (.30, .20, .50),
    5: (.40, .15, .15, .15, .15),
    7: (.16, .10, .14, .10, .12, .14, .24),
}


@dataclass(frozen=True)
class ReportTable:
    heading: str
    headers: tuple
    rows: tuple


@dataclass(frozen=True)
class Report:
    title: str
    heading: str
    subtitle: str
    tables: tuple
    note: str = ''
    sources: tuple = ()


def summary_table(heading, column, label_key, rows):
    return ReportTable(heading, (column, *SUMMARY_COLUMNS),
                       tuple((row[label_key], *(row[key] for key in SUMMARY_KEYS)) for row in rows))


def remote_report(state, period):
    summary = state['report']
    finish = date.fromisoformat(summary['end']) - timedelta(days=1)
    window = f"{summary['start']} 至 {finish.isoformat()}"
    title = '学习月报' if period == 'month' else '学习周报'
    role = state['role']
    label = '学习称呼' if role == 'household_guardian' else '匿名档案代号'
    coverage = summary.get('coverage')
    heading = f'{state["label"]} · {title}'
    if coverage and not coverage['available']:
        return Report(title, heading, f'{window} · {coverage["notice"]}', ())
    materials = summary.get('materials')
    task_label = '题卡与辨色 ' if materials else ''
    subtitle = (f'{window} · {task_label}{summary["participated"]}/{len(summary["learners"])} 份档案参与'
                f' · 完成 {summary["completed"]} 次任务')
    if coverage:
        subtitle += f' · {coverage["notice"]}'
    tables = [summary_table('按学习档案', label, 'label', summary['learners']),
              summary_table('按知识点', '知识点', 'label', summary['skills'])]
    note = ''
    if materials:
        rows = tuple((row['label'], row['book'], row['stroke']) for row in materials['learners'])
        tables.append(ReportTable('绘本与笔画', (label, '跟读完成页数', '笔画完成字数'), rows))
        note = (f'绘本与笔画 {materials["participated"]}/{len(rows)} 份档案参与'
                f' · 跟读 {materials["book"]} 页 · 描写 {materials["stroke"]} 字')
        if role == 'household_guardian':
            note += ' · 按关联设备累计'
        if materials['partial']:
            note += ' · 部分设备尚未同步练习统计'
    return Report(title, heading, subtitle, tuple(tables), note)


def render_html(report):
    sections = []
    for table in report.tables:
        if table.heading:
            sections.append(f'<h2>{escape(table.heading)}</h2>')
        if table.heading and not table.rows:
            sections.append('<p>暂无记录</p>')
            continue
        header = ''.join(f'<th scope="col">{escape(label)}</th>' for label in table.headers)
        body = ''.join('<tr><th scope="row">' + escape(str(row[0])) + '</th>'
                       + ''.join(f'<td>{escape(str(cell))}</td>' for cell in row[1:]) + '</tr>' for row in table.rows)
        sections.append(f'<div class="report-table"><table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>')
    if report.note:
        sections.append(f'<p>{escape(report.note)}</p>')
    if report.sources:
        references = ''.join(f'<li>{escape(label)} <a href="{escape(url)}">{escape(name)}</a></li>'
                             for label, name, url in report.sources)
        sections.append(f'<h2>课程依据</h2><ul>{references}</ul>')
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{escape(report.title)}</title>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>body{{font:16px/1.6 sans-serif;max-width:60rem;margin:3rem auto;padding:1rem}}
        .report-table{{overflow-x:auto}}table{{border-collapse:collapse;width:100%}}
        td,th{{padding:.6em;border:1px solid #aaa}}thead{{background:#edf4ef}}
        @media print{{body{{margin:0;padding:0}}tr{{break-inside:avoid}}}}</style>
        <h1>{escape(report.heading)}</h1><p>{escape(report.subtitle)}</p>{''.join(sections)}</html>"""


class PDFUnavailable(RuntimeError):
    pass


def _font_candidates():
    if value := os.environ.get('DESKTOPCAT_REPORT_FONT'):
        yield Path(value).expanduser()
        return
    yield FONT_PATH
    yield ROOT / '.models' / 'reports' / FONT_FILE
    yield Path('/Library/Fonts/Arial Unicode.ttf')
    yield Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'msyh.ttc'
    yield Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc')


def _pdf_font(pdfmetrics, TTFont, TTFError):
    name = 'DesktopCatReport'
    if name in pdfmetrics.getRegisteredFontNames():
        return name
    for path in _font_candidates():
        if path.is_file():
            try:
                font = TTFont(name, str(path))
            except (TTFError, OSError, ValueError):
                continue
            if all(ord(char) in font.face.charToGlyph for char in '启蒙成长周报班级汇总'):
                pdfmetrics.registerFont(font)
                return name
    raise PDFUnavailable('找不到可嵌入的中文字体，请按本地配置说明安装报告字体')


def render_pdf(report):
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont, TTFError
        from reportlab.platypus import CondPageBreak, LongTable, Paragraph, SimpleDocTemplate, TableStyle
    except ImportError as exc:
        raise PDFUnavailable('请安装 requirements.txt 中的 ReportLab 以导出 PDF') from exc

    with PDF_LOCK:
        font = _pdf_font(pdfmetrics, TTFont, TTFError)
        ink, green = colors.HexColor('#213B36'), colors.HexColor('#2A6353')

        def style(name, size, leading, **kwargs):
            return ParagraphStyle(name, fontName=font, fontSize=size, leading=leading, wordWrap='CJK',
                                  textColor=ink, **kwargs)

        title = style('title', 22, 31, spaceAfter=9)
        subtitle = style('subtitle', 10, 16, spaceAfter=18)
        section = style('section', 14, 21, spaceBefore=11, spaceAfter=7)
        normal = style('body', 10, 16, spaceAfter=7)
        header = style('cell-header', 9, 14, alignment=1)
        text_cell = style('cell-text', 9, 14)
        number = style('cell-number', 9, 14, alignment=1)

        def paragraph(value, formatting):
            return Paragraph(escape(str(value)), formatting)

        data = BytesIO()
        document = SimpleDocTemplate(data, title=report.title, author='知途慧伴', pagesize=A4,
                                     leftMargin=42, rightMargin=42, topMargin=65, bottomMargin=55)
        usable_width = document.width - 12  # Platypus frame padding.
        story = [paragraph(report.heading, title), paragraph(report.subtitle, subtitle)]
        for table in report.tables:
            if table.heading:
                story.extend((CondPageBreak(90), paragraph(table.heading, section)))
            if not table.rows:
                if table.heading:
                    story.append(paragraph('暂无记录', normal))
                continue
            column_count = len(table.headers)
            ratios = PDF_COLUMN_RATIOS.get(column_count, (1 / column_count,) * column_count)
            table_rows = [[paragraph(label, header) for label in table.headers]]
            for row in table.rows:
                table_rows.append([
                    paragraph(cell, text_cell if index in (0, 6) or (column_count == 3 and isinstance(cell, str))
                              else number)
                    for index, cell in enumerate(row)
                ])
            flow = LongTable(table_rows, colWidths=[usable_width * item for item in ratios], repeatRows=1, hAlign='LEFT')
            flow.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#DFEBE5')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), (colors.white, colors.HexColor('#F4F7F5'))),
                ('LINEBELOW', (0, 0), (-1, 0), .8, green),
                ('LINEBELOW', (0, -1), (-1, -1), .6, colors.HexColor('#B8C8C0')),
                ('TOPPADDING', (0, 0), (-1, -1), 5), ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ]))
            story.append(flow)
        if report.note:
            story.append(Paragraph(escape(report.note), style('note', 9, 15, spaceBefore=10)))
        if report.sources:
            story.extend((CondPageBreak(70), paragraph('课程依据', section)))
            for label, name, url in report.sources:
                story.append(Paragraph(f'{escape(label)} <link href="{escape(url)}" color="#2A6353">'
                                       f'{escape(name)}</link>', normal))

        def decoration(canvas, doc):
            width, height = doc.pagesize
            canvas.setFont(font, 10)
            canvas.setFillColor(green)
            canvas.drawString(42, height - 36, '知途慧伴')
            canvas.setStrokeColor(colors.HexColor('#B8C8C0'))
            canvas.line(42, height - 46, width - 42, height - 46)
            canvas.setFont(font, 9)
            canvas.drawRightString(width - 42, 31, f'第 {doc.page} 页')

        document.build(story, onFirstPage=decoration, onLaterPages=decoration)
        return data.getvalue()


async def report_attachment(report, stem, media='html'):
    headers = {'Content-Disposition': f'attachment; filename="{stem}.{media}"', 'Cache-Control': 'no-store',
               'X-Content-Type-Options': 'nosniff'}
    if media == 'html':
        return web.Response(text=render_html(report), content_type='text/html', headers=headers)
    try:
        data = await asyncio.to_thread(render_pdf, report)
    except PDFUnavailable as exc:
        raise web.HTTPServiceUnavailable(text=str(exc), headers={'Cache-Control': 'no-store'}) from exc
    return web.Response(body=data, content_type='application/pdf', headers=headers)
