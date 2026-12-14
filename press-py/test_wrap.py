"""Line breaking at the right margin, independent of the advisory documents."""

import unittest
from pathlib import Path

import reportlab
from pypdf import PdfReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

import test_press
from layout import lines


def glyphs(text):
    # One point per character, so widths equal character counts.
    return iter([(char, "f", 10, 1.0) for char in text])


class WrapTests(unittest.TestCase):
    def test_trailing_space_hangs_past_the_margin(self):
        # "aaa bbb" fills the line exactly. The space after it must not push "bbb" down.
        wrapped = ["".join(g[0] for g in line) for line, _ in lines(glyphs("aaa bbb ccc"), 7)]
        self.assertEqual([line.rstrip(" ") for line in wrapped], ["aaa bbb", "ccc"])

    def test_several_trailing_spaces_hang(self):
        wrapped = ["".join(g[0] for g in line) for line, _ in lines(glyphs("aaa bbb   ccc"), 7)]
        self.assertEqual([line.rstrip(" ") for line in wrapped], ["aaa bbb", "ccc"])

    def test_overlong_word_still_splits(self):
        wrapped = ["".join(g[0] for g in line) for line, _ in lines(glyphs("abcdefghij"), 4)]
        self.assertEqual(wrapped, ["abcd", "efgh", "ij"])

    def test_right_alignment_ignores_trailing_space(self):
        size = 12
        body = (f'<w:p><w:pPr><w:jc w:val="right"/></w:pPr><w:r><w:rPr>'
                f'<w:rFonts w:ascii="{test_press.FAMILY}"/><w:sz w:val="{size * 2}"/></w:rPr>'
                '<w:t>' + "The ferry crosses the channel at noon. " * 4 + '</w:t></w:r></w:p>'
                '<w:sectPr><w:pgSz w:w="10000" w:h="12000"/>'
                '<w:pgMar w:left="1200" w:top="1200" w:right="1200" w:bottom="1200"/></w:sectPr>')
        response = test_press.RenderTest().render("right-aligned", body)
        self.assertEqual(response["status"], "ok")
        page = PdfReader(test_press.WORK / "right-aligned/out/document.pdf").pages[0]
        runs = []
        page.extract_text(visitor_text=lambda s, cm, tm, font, points:
                          runs.append((s, tm[4])) if s.strip() else None)
        pdfmetrics.registerFont(TTFont("wrap-test-vera", Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"))
        first, x = runs[0]
        visible = pdfmetrics.stringWidth(first.rstrip(" \n"), "wrap-test-vera", size)
        self.assertAlmostEqual(x + visible, 500 - 60, places=2)


if __name__ == "__main__":
    unittest.main()
