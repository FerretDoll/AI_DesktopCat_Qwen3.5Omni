from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from reportlab.pdfbase import pdfmetrics

from desktopcat import reports


class ReportFontTests(TestCase):
    def test_project_font_embeds_chinese_without_download_or_system_fonts(self):
        heading = '知途慧伴 · 学习周报'
        names = '喆堃頔珩'
        table = reports.ReportTable('按学习档案', ('学习称呼', *reports.SUMMARY_COLUMNS), ((names, 1, 1, 0, 0),))
        report = reports.Report('学习周报', heading, '本机独立安装验收', (table,))
        is_file = Path.is_file
        with patch.dict('os.environ', DESKTOPCAT_REPORT_FONT=''), patch.object(
                Path, 'is_file', lambda path: path == reports.FONT_PATH and is_file(path)):
            pdf = reports.render_pdf(report)
        font = pdfmetrics.getFont('DesktopCatReport')
        self.assertEqual(Path(font.face.filename), reports.FONT_PATH)
        self.assertTrue(all(ord(char) in font.face.charToGlyph for char in heading + names))
        self.assertTrue(pdf.startswith(b'%PDF-'))
        self.assertIn(b'/FontFile2', pdf)
        self.assertIn(b'/ToUnicode', pdf)
