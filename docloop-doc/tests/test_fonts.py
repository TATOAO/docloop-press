"""Private snapshot selection and license checks with generated typefaces."""

import hashlib
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uharfbuzz as hb
from fontTools.ttLib import TTCollection, TTFont

from legacydoc.canvas import Canvas
from legacydoc.errors import Failure
from legacydoc.fonts import FontSet
from legacydoc.lines import break_lines
from legacydoc.model import Document
from legacydoc.numbering import Label
from legacydoc.shaping import document_codepoints
from tests.fixtures import document
from tests.font_fixture import write_font


class FontSetTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.source = self.work / "字 体"
        self.source.mkdir()
        self.target = self.work / "copy"

    def test_explicit_set_is_isolated_and_content_addressed(self):
        regular = self.source / "a.ttf"
        other = self.source / "b.ttf"
        write_font(regular)
        write_font(other, "Foreign")
        (self.source / "not_a_font.txt").write_text("unrelated")
        checksums = sorted(hashlib.sha256(p.read_bytes()).hexdigest() for p in (regular, other))
        expected = "sha256:" + hashlib.sha256("\n".join(checksums).encode()).hexdigest()
        with patch("legacydoc.fonts.discover", side_effect=AssertionError("outside font lookup")):
            fonts = FontSet.create(self.target, self.source, expected)
        self.assertEqual(fonts.id, expected)
        self.assertEqual(fonts.families, {"Fixture", "Foreign"})
        self.assertEqual(fonts.postscript, {"Fixture-Regular", "Foreign-Regular"})
        self.assertEqual(sorted(f["sha256"] for f in fonts.manifest["files"]), checksums)
        regular.unlink()
        other.unlink()
        for item in fonts.manifest["files"]:
            data = (fonts.path / item["file"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), item["sha256"])
        canvas = Canvas(fonts)
        canvas.page(200, 100).text(10, 20, "abc", {"font": "Fixture"})
        self.assertIn(b"Fixture-Regular", canvas.pdf())

    def test_unexpected_id_and_damaged_font(self):
        write_font(self.source / "font.ttf")
        with self.assertRaises(Failure) as refusal:
            FontSet.create(self.target, self.source, "sha256:" + "0" * 64)
        self.assertEqual(refusal.exception.code, "invalid_input")
        (self.source / "font.ttf").write_bytes(b"not a font")
        with self.assertRaises(Failure) as refusal:
            FontSet.create(self.work / "other", self.source)
        self.assertEqual(refusal.exception.code, "invalid_input")

    def test_refuses_link_to_a_font_outside_the_snapshot_source(self):
        original = self.work / "outside.ttf"
        write_font(original)
        try:
            (self.source / "link.ttf").symlink_to(original)
        except (OSError, NotImplementedError):
            self.skipTest("Creating symbolic links is unavailable")
        with self.assertRaises(Failure) as refusal:
            FontSet.create(self.target, self.source)
        self.assertEqual(refusal.exception.code, "invalid_input")

    def test_unicode_filename_when_harfbuzz_cannot_map_the_path(self):
        write_font(self.source / "字.ttf")
        with patch("legacydoc.fonts.hb.Blob", wraps=hb.Blob) as blob:
            blob.from_file_path.side_effect = OSError("Cannot map UTF-8 path")
            fonts = FontSet.create(self.work / "副本", self.source)
            canvas = Canvas(fonts)
            canvas.page(200, 100).text(10, 20, "A", {"font": "Fixture"})
            self.assertIn(b"Fixture-Regular", canvas.pdf())

    def test_parallel_snapshot_and_total_face_limit(self):
        write_font(self.source / "a.ttf", "First")
        write_font(self.source / "b.ttf", "Second")
        serial = FontSet.create(self.target, self.source)
        with patch("legacydoc.fonts._PARALLEL_BYTES", 0):
            parallel = FontSet.create(self.work / "parallel", self.source)
        self.assertEqual(serial.manifest, parallel.manifest)
        with patch("legacydoc.fonts._MAX_FACES", 1), self.assertRaises(Failure) as error:
            FontSet.create(self.work / "limited", self.source)
        self.assertEqual(error.exception.code, "unsupported_feature")

    def test_restricted_embedding_subsetting_or_bitmap_only(self):
        for flag in (2, 256, 512):
            write_font(self.source / "font.ttf", fs_type=flag)
            with self.subTest(fs_type=flag), self.assertRaises(Failure) as refusal:
                FontSet.create(self.work / str(flag), self.source)
            self.assertEqual(refusal.exception.code, "environment")

    def test_automatic_discovery_scans_subdirectories_and_skips_restricted(self):
        nested = self.source / "subfolder"
        nested.mkdir()
        write_font(nested / "regular.TTF", "Arial")
        write_font(self.source / "restricted.ttf", "Calibri", fs_type=2)
        (nested / "broken.ttf").write_bytes(b"garbage")
        with patch("legacydoc.fonts._font_roots", return_value=[self.source]):
            found = FontSet.create(self.target)
        self.assertEqual(found.families, {"Arial"})

    def test_nonstandard_requested_face_is_retained_in_automatic_snapshot(self):
        write_font(self.source / "latin.ttf", "Arial")
        write_font(self.source / "requested.ttf", "Script Family")
        write_font(self.source / "other.ttf", "Unrelated")
        with patch("legacydoc.fonts._font_roots", return_value=[self.source]):
            found = FontSet.create(self.target, requested=["Script Family"])
        self.assertEqual(found.families, {"Arial", "Script Family"})

    def test_discovery_checks_all_faces_and_only_adds_fonts_for_uncovered_characters(self):
        collection = TTCollection()
        for family, text in (("First", "A"), ("Second", "文")):
            stream = BytesIO()
            write_font(stream, family, codepoints=map(ord, text))
            collection.fonts.append(TTFont(stream))
        collection.save(self.source / "collection.ttc")
        write_font(self.source / "more.ttf", "Spare", codepoints=map(ord, "A他"))
        write_font(self.source / "bad.ttf", "Restricted", fs_type=2, codepoints=map(ord, "字"))
        write_font(self.source / "preferred.ttf", "Arial")
        paths = sorted(self.source.iterdir())
        identifiers = set()
        for i, order in enumerate((paths, paths[::-1])):
            with patch("legacydoc.fonts.discover", return_value=order):
                fonts = FontSet.create(self.work / str(i), codepoints=map(ord, "A文字"))
            self.assertEqual(fonts.families, {"Arial", "First", "Second"})
            identifiers.add(fonts.id)
        self.assertEqual(len(identifiers), 1)

    def test_automatic_coverage_includes_low_byte_aliases_in_windows_symbol_cmaps(self):
        write_font(self.source / "latin.ttf", "Arial", codepoints=[32])
        stream = BytesIO()
        write_font(stream, "Decoration", codepoints=[0xF041])
        symbol = TTFont(stream)
        cmap = symbol["cmap"].tables[-1]
        cmap.platformID, cmap.platEncID = 3, 0
        symbol["cmap"].tables = [cmap]
        symbol.save(self.source / "symbol.ttf")
        with patch("legacydoc.fonts._font_roots", return_value=[self.source]):
            fonts = FontSet.create(self.target, codepoints=[ord("A")])
        self.assertEqual(fonts.families, {"Arial", "Decoration"})
        canvas = Canvas(fonts)
        canvas.page(200, 100).text(10, 20, "A", {"font": "Arial"})
        self.assertIn(b"Decoration-Regular", canvas.pdf())

    def test_coverage_uses_the_render_view_labels_and_transformed_text(self):
        doc = Document(document("é\r·\r甲\r乙\r", chars=[
            (2, b"\x3b\x08\x01"), (4, b""), (6, b"\0\x08\x01"), (8, b"\1\x08\x01"),
        ]))
        first, second, *_ = doc.paragraphs()
        first.label = Label("\uf0fc", {"font": "Wingdings"}, "tab")
        second.spans[0].char["font_other"] = "Symbol"
        for view, text in (("final", "乙"), ("original", "甲")):
            points = set(document_codepoints([doc], view))
            self.assertEqual(points, set(map(ord, text + "É·•\uf0fc✓")))

    def test_coverage_includes_uncached_counters_beyond_page_one(self):
        doc = Document(document("\x13PAGE\x15\x13NUMPAGES \\* ALPHABETIC\x15\x13PAGE \\* roman\x15\r"))
        doc.sections[0]["number_format"] = 18  # circled digits
        chars = set(map(chr, document_codepoints([doc], "final")))
        self.assertLessEqual(set("②⑳BZivm"), chars)
        doc = Document(document("\x13PAGE\x15\r"))
        doc.sections[0]["number_format"] = 45  # Hebrew numbering falls back to decimal at 10000.
        self.assertLessEqual(set("אב123"), set(map(chr, document_codepoints([doc], "final"))))

    def test_discovery_uses_the_same_family_and_postscript_keys_as_shaping(self):
        write_font(self.source / "latin.ttf", "Arial")
        write_font(self.source / "requested.ttf", "Script Family")
        for i, name in enumerate(("@Script-Family", "ScriptFamily-Regular")):
            with patch("legacydoc.fonts._font_roots", return_value=[self.source]):
                fonts = FontSet.create(self.work / str(i), requested=[name])
            self.assertEqual(fonts.families, {"Arial", "Script Family"})

    def test_legacy_face_metrics_only_apply_to_substitutes(self):
        write_font(self.source / "latin.ttf", "Fixture")
        fallback = Canvas(FontSet.create(self.target, self.source))
        char = {"font": "Arial Black", "size_pt": 18}
        self.assertEqual(fallback.advances("0/1", char), (12, 5, 12))
        self.assertEqual(fallback.advances("AIL", char), (12, 9, 12))
        self.assertEqual(fallback.metrics("0/1", char), (19.8, 5.6, 25.4))
        char["font"] = "SimSun"
        self.assertEqual(fallback.advances("a 1", char), (9, 9, 9))
        write_font(self.source / "heavy.ttf", "Arial Black")
        write_font(self.source / "cjk.ttf", "SimSun")
        actual = Canvas(FontSet.create(self.work / "actual", self.source))
        self.assertEqual(actual.advances("a 1", char), (9, 4.5, 9))
        char["font"] = "Arial Black"
        self.assertEqual(actual.advances("0/1", char), (9, 9, 9))
        self.assertEqual(actual.metrics("0/1", char), (14.4, 3.6, 18))
        fallback.close()
        actual.close()

    def test_narrow_substitute_rescales_geometry_before_letter_spacing(self):
        write_font(self.source / "sans.ttf", "Liberation Sans")
        canvas = Canvas(FontSet.create(self.target, self.source))
        char = {"font": "Arial Narrow", "size_pt": 20, "spacing_pt": 1}
        self.assertAlmostEqual(canvas.measure("Aa", char), 18.4)
        canvas.page(200, 100).text(10, 20, "Aa", char)
        self.assertIn(b"LiberationSans-Regular", canvas.pdf())

    def test_japanese_family_aliases_and_halfwidth_latin_advances(self):
        write_font(self.source / "jp.ttf", "Noto Serif CJK JP", codepoints=map(ord, "日a "))
        write_font(self.source / "sc.ttf", "Noto Serif CJK SC", codepoints=map(ord, "日a "))
        canvas = Canvas(FontSet.create(self.target, self.source))
        char = {"font": "ＭＳ 明朝", "size_pt": 10}
        self.assertEqual(canvas.advances("日 a", char), (10, 5, 5))
        self.assertEqual(canvas.metrics("日 a", char), (8.6, 1.4, 10))
        canvas.page(200, 100).text(10, 20, "日 a", char)
        self.assertIn(b"NotoSerifCJKJP-Regular", canvas.pdf())

    def test_blank_face_has_width_but_does_not_raise_a_printed_line(self):
        write_font(self.source / "latin.ttf")
        write_font(self.source / "east.ttf", "Eastern", codepoints=map(ord, "\u3000日"))
        canvas = Canvas(FontSet.create(self.target, self.source))
        self.addCleanup(canvas.close)
        char = {"font": "Fixture", "font_east_asia": "新細明體", "size_pt": 10}
        # The requested East Asian face has a taller substitute line box.
        latin = canvas.metrics("A", char)
        east = canvas.metrics("日", char)
        self.assertGreater(east[2], latin[2])
        for text in ("A\u3000", "\u3000B", "A\u3000B", " A\u3000 "):
            with self.subTest(text=ascii(text)):
                self.assertEqual(canvas.metrics(text, char), latin)
        self.assertEqual(canvas.advances("A\u3000B", char), (5, 10, 5))
        self.assertEqual(canvas.metrics("\u3000", char), east)
        self.assertEqual(canvas.metrics("\u3000日", char), east)
        self.assertEqual(canvas.metrics(" A日", char), canvas.metrics("A日", char))
        # Backgrounds still cover the full font box of the ideographic space.
        page = canvas.page(100, 100)
        page.text(10, 40, "A\u3000", {**char, "highlight": "yellow"})
        self.assertIn("10 56.75 15 12.95 re", page.commands[0])

    def test_color_boundaries_keep_ideographic_cell_padding_and_baseline(self):
        write_font(self.source / "latin.ttf")
        write_font(self.source / "east.ttf", "Eastern", codepoints=[0x3000])
        canvas = Canvas(FontSet.create(self.target, self.source))
        self.addCleanup(canvas.close)
        blue = b"\x70\x68\x25\x4a\xd5\x00"
        for label, padding in [(b"", b""), (blue, b""), (b"", blue), (blue, blue)]:
            with self.subTest(label=label, padding=padding):
                doc = Document(document("AB\u3000 \x07\x07", chars=[(2, label), (4, padding)],
                                        paras=[(5, b"\0\0\x03\x24\x02"), (6, b"\0\0\x17\x24\x01")]))
                p = next(doc.paragraphs())
                for span in p.spans:
                    span.char.update(font="Fixture", font_east_asia="新細明體")
                line, = break_lines(doc, p, 60, canvas, in_table=True)
                self.assertEqual((line.width, line.runs[0].x), (20, 40))
                self.assertEqual((line.height, line.baseline), (10, 8))
                self.assertEqual("".join(r.text for r in line.runs), "AB\u3000 ")
                self.assertEqual(line.runs[-1].char["color"], "254AD5" if padding else "auto")

    def test_renaming_files_cannot_change_face_choice(self):
        left, right = self.source / "a.ttf", self.source / "z.ttf"
        write_font(left, "First")
        write_font(right, "Second")
        before = FontSet.create(self.target, self.source)
        left.rename(self.source / "zz.ttf")
        after = FontSet.create(self.work / "after", self.source)
        self.assertEqual(before.id, after.id)

        def render(fonts):
            canvas = Canvas(fonts)
            canvas.page(200, 100).text(10, 20, "test", {"font": "Unavailable"})
            return canvas.pdf()
        self.assertEqual(render(before), render(after))

    def test_faces_of_one_collection_are_selected_independently(self):
        collection = TTCollection()
        for bold, italic in [(False, False), (False, True), (True, False), (True, True)]:
            stream = BytesIO()
            write_font(stream, bold=bold, italic=italic)
            collection.fonts.append(TTFont(stream))
        collection.save(self.source / "collection.ttc")
        fonts = FontSet.create(self.target, self.source)
        self.assertEqual(len(fonts.manifest["files"]), 1)
        self.assertEqual(len(fonts.postscript), 4)
        for face in fonts.faces:
            with self.subTest(style=face.postscript):
                canvas = Canvas(fonts)
                style = {"font": "Fixture", "bold": face.bold, "italic": face.italic}
                canvas.page(200, 100).text(10, 20, "a", style)
                data = canvas.pdf()
                self.assertIn(face.postscript.encode() + b" ", data)
                self.assertFalse(canvas.warnings)
