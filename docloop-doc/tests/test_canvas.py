"""Draw through the public point-based API, then inspect with two PDF readers."""

import ctypes
import unittest
from contextlib import closing
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pypdfium2 as pdfium
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import TTFont
from PIL import Image
from pypdf import PdfReader
from pypdfium2 import raw

from legacydoc.canvas import Canvas
from legacydoc.errors import Failure
from legacydoc.fonts import FontSet
from tests.font_fixture import write_font


def _write_cff(path, *, variable=False):
    """A name-keyed CFF with multiple characters mapping to one outline."""
    names = [".notdef", "space", "A"]
    builder = FontBuilder(1000, isTTF=False)
    builder.setupGlyphOrder(names)
    builder.setupCharacterMap({65: "A", 97: "A", 32: "space", 160: "space"})
    outlines = {}
    for name in names:
        pen = T2CharStringPen(None if variable else 500, None, CFF2=variable)
        if name == "A":
            pen.moveTo((30, 0))
            pen.lineTo((30, 600))
            pen.lineTo((400, 600))
            pen.lineTo((400, 0))
            pen.closePath()
        outlines[name] = pen.getCharString()
    builder.setupHorizontalMetrics({name: (500, 30) for name in names})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": "PostScript", "styleName": "Regular",
                            "fullName": "PostScript Regular", "psName": "PostScript-Regular"})
    builder.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200, fsType=0)
    builder.setupPost()
    if variable:
        builder.setupFvar([("wght", 100, 400, 900, "Weight")], [])
        builder.setupCFF2(outlines)
    else:
        builder.setupCFF("PostScript-Regular", {}, outlines, {})
    builder.save(path)


def _raster(data):
    with pdfium.PdfDocument(data) as doc, closing(doc[0]) as page, closing(page.render()) as bmp:
        return bmp.to_pil().convert("RGB")


def _origins(data):
    with pdfium.PdfDocument(data) as doc, closing(doc[0]) as page, closing(page.get_textpage()) as text:
        result = []
        for i in range(text.count_chars()):
            if raw.FPDFText_IsGenerated(text, i):
                continue
            x, y = ctypes.c_double(), ctypes.c_double()
            raw.FPDFText_GetCharOrigin(text, i, x, y)
            result.append((x.value, page.get_height() - y.value))
        return result


class CanvasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        directory = Path(work.name)
        source = directory / "source"
        source.mkdir()
        write_font(source / "latin.ttf", codepoints=[*range(32, 127), *map(ord, "§’“”")])
        write_font(source / "cjk.ttf", "Eastern", codepoints=map(ord, "中文。😀□●•☑"))
        _write_cff(source / "post.otf")
        cls.fonts = FontSet.create(directory / "snapshot", source)

    def setUp(self):
        self.canvas = Canvas(self.fonts)
        self.page = self.canvas.page(300, 160)
        self.char = {"font": "Fixture", "size_pt": 20}

    def assertText(self, data, expected):
        with PdfReader(BytesIO(data), strict=True) as reader:
            self.assertEqual(reader.pages[0].extract_text(), expected)
        with pdfium.PdfDocument(data) as doc, closing(doc[0]) as page, closing(page.get_textpage()) as text:
            self.assertEqual(text.get_text_bounded().replace("\r\n", "\n"), expected)

    def test_mixed_fonts_subset_and_reproducible_metadata(self):
        char = {**self.char, "font_east_asia": "Eastern", "font_other": "Eastern"}
        text = "A中文。😀 B"
        self.page.text(10, 60, text, char)
        data = self.canvas.pdf()
        self.assertEqual(data, self.canvas.pdf())
        self.assertText(data, text)
        self.assertFalse(self.canvas.warnings)
        with PdfReader(BytesIO(data), strict=True) as reader:
            self.assertEqual(reader.metadata.creation_date, datetime(2000, 1, 1, tzinfo=UTC))
            self.assertEqual(reader.metadata.creation_date, reader.metadata.modification_date)
            self.assertEqual(reader.trailer["/ID"][0], reader.trailer["/ID"][1])
            self.assertIn(b'2000-01-01T00:00:00Z', reader.root_object["/Metadata"].get_data())
            fonts = reader.pages[0]["/Resources"]["/Font"]
            self.assertEqual(len(fonts), 2)
            for ref in fonts.values():
                font = ref.get_object()
                self.assertIn("/ToUnicode", font)
                child = font["/DescendantFonts"][0].get_object()
                subset = child["/FontDescriptor"]["/FontFile2"].get_data()
                with TTFont(BytesIO(subset)) as tt:
                    self.assertLessEqual(tt["maxp"].numGlyphs, len(text) + 1)

    def test_measurement_matches_drawn_advances_and_vertical_position(self):
        self.char.update(scale_percent=150, spacing_pt=1, position_pt=3)
        self.assertEqual(self.canvas.advances("Aa", self.char), (16, 16))
        self.assertEqual(self.canvas.measure("Aa", self.char), 32)
        self.assertEqual(self.canvas.metrics("Aa", self.char), (19, 1, 20))
        self.page.text(10, 50, "Aa", self.char)
        self.char.update(scale_percent=100, spacing_pt=-2, position_pt=0)
        self.assertEqual(self.canvas.measure("Aa", self.char), 16)
        self.page.text(10, 80, "Aa", self.char)
        self.assertEqual(_origins(self.canvas.pdf()), [(10, 47), (26, 47), (10, 80), (18, 80)])
        self.assertEqual(self.canvas.measure("X", {**self.char, "spacing_pt": -20}), 0)

    def test_kerning_is_opt_in_at_the_document_threshold(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            source = BytesIO()
            write_font(source)
            with TTFont(source) as font:
                addOpenTypeFeaturesFromString(font, "feature kern { pos uni0041 uni0056 -100; } kern;")
                font.save(directory / "kern.ttf")
            fonts = FontSet.create(directory / "snapshot", directory)
            with closing(Canvas(fonts)) as canvas:
                self.assertEqual(canvas.measure("AV", self.char), 20)
                self.assertEqual(canvas.measure("AV", {**self.char, "kerning_pt": 21}), 20)
                kerned = {**self.char, "kerning_pt": 20}
                self.assertEqual(canvas.measure("AV", kerned), 18)
                canvas.page(200, 100).text(10, 20, "AV", kerned)
                self.assertEqual(_origins(canvas.pdf()), [(10, 20), (18, 20)])

    def test_substitute_ideographic_baseline_moves_ink_only(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            source = BytesIO()
            write_font(source, "AR PL KaitiM Big5", codepoints=map(ord, "一中"))
            with TTFont(source) as font:
                font["OS/2"].sTypoAscender = 880
                font["OS/2"].sTypoDescender = -120
                font.save(directory / "east.ttf")
            fonts = FontSet.create(directory / "snapshot", directory)
            with closing(Canvas(fonts)) as canvas:
                face, = fonts.faces
                self.assertAlmostEqual(face.ideographic_base, -.12)
                style = {"font": "標楷體", "size_pt": 10}
                self.assertEqual(canvas.metrics("中", style), (9.7, 3.25, 12.95))
                self.assertEqual(canvas.measure("中", style), 10)
                page = canvas.page(200, 100)
                page.text(10, 20, "中", style)
                page.text(10, 50, "中", {**style, "font": face.family})
                substitute, direct = _origins(canvas.pdf())
                self.assertAlmostEqual(substitute[1], 20.8, places=4)
                self.assertAlmostEqual(direct[1], 50, places=4)

    def test_multiple_outlines_for_one_character_do_not_leak_glyph_codes(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            source = BytesIO()
            write_font(source)
            with TTFont(source) as font:
                addOpenTypeFeaturesFromString(font, "feature ccmp { sub uni0043 by uni0041 uni0042; } ccmp;")
                font.save(directory / "multiple.ttf")
            fonts = FontSet.create(directory / "snapshot", directory)
            with closing(Canvas(fonts)) as canvas:
                self.assertEqual(canvas.advances("ACB", self.char), (10, 20, 10))
                canvas.page(200, 100).text(10, 20, "ACB", self.char)
                self.assertText(canvas.pdf(), "ACB")

    def test_east_asian_default_does_not_raise_latin_punctuation(self):
        char = {**self.char, "font_east_asia": "新細明體"}
        self.assertEqual(self.canvas.metrics("John’s", char), (16, 4, 20))
        self.assertEqual(self.canvas.metrics("’", char), (16, 4, 20))
        self.assertGreater(self.canvas.metrics("中’文", char)[2], 20)

    def test_east_asian_hint_affects_blank_form_lines_but_not_latin_phrases(self):
        char = {**self.char, "font_east_asia": "標楷體", "font_hint": 1}
        self.assertEqual(self.canvas.metrics("John’s car", char), (16, 4, 20))
        self.assertEqual(self.canvas.advances("A B", char), (10, 5, 10))
        self.assertEqual(self.canvas.measure(" ", char), 5)
        self.assertEqual(self.canvas.measure("  ", char), 20)
        self.assertEqual(self.canvas.measure(" ", {**char, "_east_blank": True}), 10)
        self.assertEqual(self.canvas.shaper.shape("□", char).runs[0].requested, "標楷體")
        char["underline"] = "single"
        self.assertEqual(self.canvas.measure("    ", char), 40)
        char["font_hint"] = 0
        self.assertEqual(self.canvas.measure("    ", char), 20)

    def test_continuous_underline_spans_justification_only_at_run_end(self):
        char = {**self.char, "font_east_asia": "Eastern", "underline": "single",
                "underline_color": "FF0000", "strike": True, "_underline_width": 4}
        with patch.object(self.page, "line", wraps=self.page.line) as line:
            self.page.text(10, 40, "A中", char)
        self.assertEqual(self.canvas.measure("A中", char), 30)
        strokes = [(call.args[0], call.args[2], call.args[5]) for call in line.call_args_list]
        self.assertEqual(strokes, [(10, 20, "FF0000"), (10, 20, "000000"),
                                   (20, 44, "FF0000"), (20, 40, "000000")])
        words = {**char, "underline": "words", "strike": False}
        with patch.object(self.page, "line", wraps=self.page.line) as line:
            self.page.text(10, 70, "A A", words)
        self.assertEqual([(call.args[0], call.args[2]) for call in line.call_args_list],
                         [(10, 20), (25, 35)])
        self.assertText(self.canvas.pdf(), "A中\nA A")

    def test_hidden_text_and_default_ignorables_need_no_resources(self):
        self.page.text(10, 40, "A", {**self.char, "hidden": True})
        self.page.text(10, 70, "\u200d", self.char)
        self.assertFalse(self.page.commands)
        self.assertFalse(self.canvas.requested_fonts)

    def test_automatic_text_color_in_shaded_paragraphs_and_highlights(self):
        char = {**self.char, "color": "auto"}
        with self.page.background("333333"):
            self.page.rect(0, 0, 200, 100, fill="333333")
            self.page.text(10, 30, "A", char)
            with self.page.background(None):
                self.page.text(30, 30, "B", {**char, "shading": "EEEEEE"})
                self.page.text(50, 30, "C", {**char, "shading": "EEEEEE", "highlight": "blue"})
                self.page.text(70, 30, "D", {**char, "color": "FF0000"})
            self.page.text(90, 30, "E", char)
        self.page.text(110, 30, "F", char)
        colors = [command[-1] for command in self.page.commands if command[0] == "text"]
        self.assertEqual(colors, ["FFFFFF", "000000", "FFFFFF", "FF0000", "FFFFFF", "000000"])
        raster = _raster(self.canvas.pdf())
        self.assertEqual(raster.getpixel((33, 16)), (238, 238, 238))
        self.assertEqual(raster.getpixel((53, 16)), (0, 0, 255))

    def test_overlapping_character_backgrounds_leave_previous_glyph_visible(self):
        with self.page.text_line():
            self.page.text(10, 40, "A", {**self.char, "highlight": "yellow"})
            self.page.text(15, 40, " ", {**self.char, "shading": "FFFFFF"})
        raster = _raster(self.canvas.pdf())
        self.assertLess(max(raster.getpixel((17, 38))), 32)
        self.assertEqual(raster.getpixel((17, 25)), (255, 255, 255))
        self.assertEqual(raster.getpixel((12, 25)), (255, 255, 0))

    def test_caps_drawn_text_and_operation_count_over_all_pages(self):
        with patch("legacydoc.canvas._MAX_TEXT", 3):
            self.page.text(10, 40, "AB", self.char)
            second = self.canvas.page(100, 100)
            with self.assertRaises(Failure) as error:
                second.text(10, 40, "CD", self.char)
            self.assertEqual(error.exception.code, "unsupported_feature")
        with patch("legacydoc.canvas._MAX_COMMANDS", 2):
            self.page.line(10, 15, 15, 25)
            with self.assertRaises(Failure) as error:
                second.line(20, 15, 25, 25)
            self.assertEqual(error.exception.code, "unsupported_feature")

    def test_caps_font_character_codes_before_subsetting(self):
        self.page.text(10, 40, "ABC", self.char)
        with patch("legacydoc.pdf_fonts._MAX_CODES", 2), self.assertRaises(Failure) as error:
            self.canvas.pdf()
        self.assertEqual(error.exception.code, "unsupported_feature")
        self.assertFalse(self.canvas.shaper.loaded)
        self.assertFalse(self.canvas.shaper.blobs)

    def test_case_formats_and_subscripts(self):
        self.page.text(20, 50, "Ab", {**self.char, "small_caps": True})
        self.page.text(20, 75, "xyz", {**self.char, "all_caps": True})
        self.page.text(20, 110, "n", {**self.char, "superscript": True})
        self.page.text(20, 140, "n", {**self.char, "subscript": True})
        data = self.canvas.pdf()
        self.assertText(data, "AB\nXYZ\nn\nn")
        origins = _origins(data)
        self.assertLess(origins[-2][1], 110)
        self.assertGreater(origins[-1][1], 140)
        self.assertLess(self.canvas.measure("ab", {**self.char, "small_caps": True}),
                        self.canvas.measure("AB", self.char))

    def test_cff_name_keyed_aliases_keep_distinct_unicode(self):
        text = "A a\u00a0A"
        self.page.text(10, 50, text, {**self.char, "font": "PostScript"})
        data = self.canvas.pdf()
        self.assertText(data, text)
        self.assertIn(b"/Subtype /CIDFontType0C", data)
        bitmap = _raster(data)
        for x in (14, 34, 54):
            self.assertEqual(bitmap.getpixel((x, 44)), (0, 0, 0))

    def test_variable_cff2_exports_a_static_embedded_cid_font(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            _write_cff(directory / "variable.otf", variable=True)
            fonts = FontSet.create(directory / "snapshot", directory)
            with closing(Canvas(fonts)) as canvas:
                canvas.page(200, 100).text(10, 40, "Aa A", {**self.char, "font": "PostScript"})
                data = canvas.pdf()
                self.assertText(data, "Aa A")
                self.assertIn(b"/Subtype /CIDFontType0C", data)
                self.assertEqual(_raster(data).getpixel((14, 35)), (0, 0, 0))

    def test_fallback_and_missing_warnings_follow_the_exported_pages(self):
        self.page.text(10, 25, "A", self.char)
        self.page.text(10, 50, "hidden", {**self.char, "font": "Absent", "hidden": True})
        second = self.canvas.page(300, 160)
        second.text(10, 25, "甲乙甲", {**self.char, "font": "Absent"})
        self.canvas.pdf()
        self.assertEqual(self.canvas.requested_fonts, {"Fixture", "Absent"})
        sub, glyphs = self.canvas.warnings
        self.assertEqual(sub["code"], "environment")
        self.assertEqual(sub["details"]["missing"], ["Absent"])
        self.assertEqual(glyphs["feature"], "x-docloop-doc.missing_glyphs")
        self.assertEqual(glyphs["count"], 2)
        self.assertEqual(glyphs["details"]["codepoints"], ["U+4E59", "U+7532"])
        self.canvas.pages = [self.page]
        self.assertText(self.canvas.pdf(), "A")
        self.assertEqual(self.canvas.requested_fonts, {"Fixture"})
        self.assertFalse(self.canvas.warnings)

    def test_missing_glyph_in_present_family_does_not_mark_family_absent(self):
        self.page.text(10, 25, "A中", self.char)
        self.assertText(self.canvas.pdf(), "A中")
        warning, = self.canvas.warnings
        self.assertEqual(warning["details"]["missing"], [])
        self.assertEqual(warning["details"]["substitutions"], {"Fixture": ["Eastern-Regular"]})

    def test_symbol_fallbacks_keep_bullets_and_checkboxes_visible(self):
        self.page.text(10, 40, "\uf0b7", {"font": "Symbol", "size_pt": 20})
        self.page.text(10, 70, "\uf06c\uf06f", {**self.char, "symbol_font": "Wingdings"})
        self.page.text(10, 100, "\uf0a3\uf052", {**self.char, "symbol_font": "Wingdings 2"})
        data = self.canvas.pdf()
        self.assertText(data, "•\n●□\n□☑")
        warning, = self.canvas.warnings
        self.assertEqual(warning["details"]["missing"], ["Symbol", "Wingdings", "Wingdings 2"])

    def test_legacy_symbol_ascii_encodings_are_specific_to_the_family(self):
        self.page.text(10, 40, "'=A@", {**self.char, "symbol_font": "WP TypographicSymbols"})
        self.page.text(10, 70, "'=A@", self.char)
        self.assertText(self.canvas.pdf(), "§’“”\n'=A@")

    def test_explicit_symbol_selection_and_unidentified_private_code(self):
        self.page.text(10, 40, "□", {**self.char, "symbol_font": "Eastern", "font_other": "Absent"})
        self.assertText(self.canvas.pdf(), "□")
        self.assertFalse(self.canvas.warnings)
        self.page.text(10, 70, "\uf0a3", {**self.char, "font_other": "Wingdings 2"})
        self.canvas.pdf()
        warning, = self.canvas.warnings
        self.assertEqual(warning["feature"], "x-docloop-doc.missing_glyphs")
        self.assertEqual(warning["details"]["codepoints"], ["U+F0A3"])

    def test_clipped_shapes_opacity_and_rotation(self):
        with self.page.clip(10, 10, 50, 50):
            self.page.rect(0, 0, 80, 80, fill="FF0000")
            with self.page.opacity(.5, 1):
                self.page.ellipse(10, 10, 50, 50, fill="0000FF")
        with self.page.rotate(90, 100, 50):
            self.page.rect(110, 50, 20, 25, fill="00FF00")
        raster = _raster(self.canvas.pdf())
        self.assertEqual(raster.getpixel((4, 5)), (255, 255, 255))
        self.assertEqual(raster.getpixel((12, 12)), (255, 0, 0))
        self.assertEqual(raster.getpixel((84, 67)), (0, 255, 0))
        red, green, blue = raster.getpixel((35, 35))
        self.assertAlmostEqual(red, 128, delta=2)
        self.assertEqual(green, 0)
        self.assertAlmostEqual(blue, 128, delta=2)

    def test_images_reuse_resources_and_support_alpha_and_signed_size(self):
        pic = Image.new("RGBA", (8, 4), (255, 0, 0, 255))
        pic.paste((0, 0, 0, 0), (4, 0, 8, 4))
        file = BytesIO()
        pic.save(file, "PNG")
        self.page.rect(0, 0, 300, 160, fill="0000FF")
        self.page.image(0, 0, 80, 40, file.getvalue())
        self.page.image(160, 0, -80, 40, file.getvalue())
        data = self.canvas.pdf()
        with PdfReader(BytesIO(data), strict=True) as reader:
            self.assertEqual(len(reader.pages[0]["/Resources"]["/XObject"]), 1)
        raster = _raster(data)
        self.assertEqual(raster.getpixel((15, 20)), (255, 0, 0))
        self.assertEqual(raster.getpixel((145, 20)), (255, 0, 0))
        for x in (60, 100):
            self.assertEqual(raster.getpixel((x, 20)), (0, 0, 255))

    def test_raster_encodings_and_invalid_picture(self):
        for i, kind in enumerate(("JPEG", "BMP", "DIB", "TIFF")):
            file = BytesIO()
            Image.new("RGB", (4, 4), (255, 0, 0)).save(file, kind)
            self.page.image(50 * i, 20, 30, 30, file.getvalue())
        raster = _raster(self.canvas.pdf())
        for i in range(4):
            red, green, blue = raster.getpixel((50 * i + 15, 35))
            self.assertGreaterEqual(red, 250)
            self.assertLess(max(green, blue), 5)
        self.page.image(10, 10, 20, 20, b"not a picture")
        with self.assertRaises(Failure) as refusal:
            self.canvas.pdf()
        self.assertEqual(refusal.exception.code, "invalid_input")
