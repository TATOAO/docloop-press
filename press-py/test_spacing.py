"""Paragraph spacing checks independent of the advisory documents."""

import unittest
from types import SimpleNamespace

from pypdf import PdfReader

import test_press
from fontset import line_metrics
from layout import line_box


class SpacingTests(unittest.TestCase):
    def test_external_leading(self):
        # The two line boxes have different ascents but share some leading.
        font = {"head": SimpleNamespace(unitsPerEm=1000),
                "OS/2": SimpleNamespace(fsSelection=0, usWinAscent=910, usWinDescent=240, sCapHeight=720),
                "hhea": SimpleNamespace(ascent=800, descent=-200, lineGap=200)}
        self.assertEqual(line_metrics(font), (0.96, 1.2))
        font["hhea"].lineGap = 100
        self.assertEqual(line_metrics(font), (0.91, 1.15))

    def test_typographic_metrics(self):
        font = {"head": SimpleNamespace(unitsPerEm=1000),
                "OS/2": SimpleNamespace(fsSelection=128, sTypoAscender=810, sTypoDescender=-210,
                                        sTypoLineGap=100, sCapHeight=730), "hhea": None}
        self.assertEqual(line_metrics(font), (0.91, 1.12))

    def test_mixed_runs(self):
        fonts = SimpleNamespace(metrics={"a": (0.9, 1.0), "b": (0.8, 1.2)})
        line = [("A", "a", 20, 5), ("B", "b", 15, 4)]
        # Tallest ascent comes from a, deepest descent from b.
        self.assertEqual(line_box(line, fonts, "auto", 300), (18, 30))
        self.assertEqual(line_box(line, fonts, "atLeast", 400), (18, 24))
        self.assertEqual(line_box(line, fonts, "atLeast", 600), (24, 30))
        self.assertEqual(line_box(line, fonts, "exact", 200), (8, 10))

    def positions(self, *settings):
        body = "".join(f'<w:p><w:pPr><w:spacing {attrs}/></w:pPr><w:r><w:rPr><w:sz w:val="20"/>'
                       '</w:rPr><w:t>Across</w:t><w:br/><w:t>Below</w:t></w:r></w:p>' for attrs in settings)
        response = test_press.RenderTest().render("intervals", body)
        self.assertEqual(response["status"], "ok")
        page = PdfReader(test_press.WORK / "intervals/out/document.pdf").pages[0]
        result = []
        page.extract_text(visitor_text=lambda s, cm, tm, font, size:
                          result.append(float(page.mediabox.height) - tm[5]) if s.strip() else None)
        return result

    def test_auto_and_adjacent_paragraphs(self):
        a, b, c, d, e, f = self.positions('w:after="140" w:line="240" w:lineRule="auto"',
                                           'w:before="80" w:after="20" w:line="300" w:lineRule="auto"',
                                           'w:before="120"')
        single = b - a
        self.assertAlmostEqual(c - b, single + 7, places=3)
        self.assertAlmostEqual(d - c, single * 1.25, places=3)
        self.assertAlmostEqual(e - d, single * 1.25 + 6, places=3)
        self.assertAlmostEqual(f - e, single * 278 / 240, places=3)

    def test_fixed_spacing(self):
        a, b, c, d = self.positions('w:lineRule="exact" w:line="160"',
                                    'w:lineRule="atLeast" w:line="400"')
        self.assertAlmostEqual(b - a, 8)
        self.assertAlmostEqual(d - c, 20)

    def test_blank_lines(self):
        def paragraph(text, mark=""):
            return ('<w:p><w:pPr><w:spacing w:after="0" w:line="240"/>'
                    f'{mark}</w:pPr><w:r><w:rPr><w:sz w:val="48"/></w:rPr>{text}</w:r></w:p>')

        body = (paragraph('<w:br/><w:t>One</w:t><w:br/><w:t>Two</w:t><w:br/><w:cr/><w:t>Four</w:t>')
                + paragraph('<w:t>Five</w:t><w:br/>')
                + paragraph('<w:t>Six</w:t><w:br/>', '<w:rPr><w:sz w:val="24"/></w:rPr>')
                + paragraph('<w:t>Seven</w:t>'))
        response = test_press.RenderTest().render("blank-lines", body)
        self.assertEqual(response["status"], "ok")
        page = PdfReader(test_press.WORK / "blank-lines/out/document.pdf").pages[0]
        y = []
        text = page.extract_text(visitor_text=lambda s, cm, tm, font, size:
                                 y.append(float(page.mediabox.height) - tm[5]) if s.strip() else None)
        self.assertEqual(text.split(), ["One", "Two", "Four", "Five", "Six", "Seven"])
        step = y[1] - y[0]
        self.assertAlmostEqual(y[0] - 72 - 24, step, places=3)
        self.assertAlmostEqual(y[2] - y[1], step * 2, places=3)
        self.assertAlmostEqual(y[4] - y[3], step + 14.64, places=3)
        self.assertAlmostEqual(y[5] - y[4], step * 1.5, places=3)
