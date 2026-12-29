"""Word paragraph layout with controlled glyph advances and real binary stories."""

import struct
import unicodedata
import unittest
from unittest.mock import MagicMock, Mock, patch

from legacydoc.errors import Failure
from legacydoc.lines import break_lines
from legacydoc.model import Document
from legacydoc.numbering import Label
from legacydoc.stories import Shape
from tests.fixtures import controls, document


class Metrics:
    """A ten-point typeface with half-width Latin and zero-width accents."""

    def advances(self, text, char):
        return [0 if unicodedata.combining(ch) else
                (10 if unicodedata.east_asian_width(ch) in "WF" else 5) + char.get("spacing_pt", 0)
                for ch in text]

    def measure(self, text, char):
        return sum(self.advances(text, char))

    def metrics(self, text, char):
        em = char["size_pt"]
        return .8 * em, .2 * em, em


def _read(text, **kwargs):
    doc = Document(document(text + "\r", **kwargs))
    return doc, next(doc.paragraphs())


def _text(line):
    return "".join(r.text * r.repeat for r in line.runs)


def _positions(line):
    page = MagicMock()
    line.draw(page, 0, 0)
    return [(call.args[0], call.args[2]) for call in page.text.call_args_list]


class LineTests(unittest.TestCase):
    def test_wrap_preserves_source_offsets_and_run_style_across_word(self):
        doc, p = _read("ab cd more", chars=[(4, b""), (5, b"\x35\x08\x01")])
        p.para.update(indent_left_pt=5, indent_first_line_pt=5)
        lines = break_lines(doc, p, 40, Metrics())
        self.assertEqual([(_text(l), l.start, l.end, l.width) for l in lines],
                         [("ab cd ", 0, 6, 25), ("more", 6, 10, 20)])
        self.assertEqual(_positions(lines[0]), [(10, "ab c"), (30, "d"), (35, " ")])
        self.assertTrue(lines[0].runs[1].char["bold"])
        self.assertEqual(_positions(lines[1]), [(5, "more")])

    def test_unbreakable_groups_and_discretionary_hyphens(self):
        for ch, printable in (("\x1e", "\u2011"), ("\u00a0", "\u00a0"), ("\u202f", "\u202f")):
            doc, p = _read("a b" + ch + "c")
            self.assertEqual(list(map(_text, break_lines(doc, p, 20, Metrics()))),
                             ["a ", "b" + printable + "c"])
        doc, p = _read("ab\x1fcd")
        self.assertEqual(list(map(_text, break_lines(doc, p, 20, Metrics()))), ["abcd"])
        self.assertEqual(list(map(_text, break_lines(doc, p, 15, Metrics()))), ["ab-", "cd"])
        self.assertEqual(list(map(_text, break_lines(doc, p, 10, Metrics()))), ["ab", "cd"])
        doc, p = _read("a ab\x1fcd")
        self.assertEqual(list(map(_text, break_lines(doc, p, 20, Metrics()))), ["a ", "abcd"])
        doc, p = _read("a\u0301b")
        self.assertEqual(list(map(_text, break_lines(doc, p, 1, Metrics()))), ["a\u0301", "b"])
        doc, p = _read("👩\u200d🚀A")
        self.assertEqual(list(map(_text, break_lines(doc, p, 5, Metrics()))), ["👩\u200d🚀", "A"])

    def test_distributed_graphemes_preserve_joiners_and_modifiers(self):
        doc, p = _read("👩🏼\u200d🚀A")
        p.para["alignment"] = "distribute"
        self.assertEqual(_positions(break_lines(doc, p, 50, Metrics())[0]), [(0, "👩🏼\u200d🚀"), (45, "A")])
        self.assertEqual(list(map(_text, break_lines(doc, p, 10, Metrics()))), ["👩🏼\u200d🚀", "A"])

    def test_page_and_column_breaks_and_terminal_soft_return(self):
        doc, p = _read("\fA\x0eB\v")
        lines = break_lines(doc, p, 80, Metrics())
        self.assertEqual([(_text(l), l.break_after, l.height) for l in lines],
                         [("", "page", 0), ("A", "column", 10), ("B", None, 10), ("", None, 10)])
        doc, p = _read("A\f")
        last, = break_lines(doc, p, 80, Metrics())
        self.assertEqual((last.break_after, last.end), ("page", 2))
        dop = bytearray(544)
        dop[515] = 8  # fSplitPgBreakAndParaMark
        doc, p = _read("A\f", entries={31: dop})
        printed, blank = break_lines(doc, p, 80, Metrics())
        self.assertEqual((printed.break_after, blank.start, blank.height), ("page", 2, 10))

    def test_justification_only_stretches_wrapped_text(self):
        doc, p = _read("a b xxx")
        p.para["alignment"] = "justify"
        first, last = break_lines(doc, p, 20, Metrics())
        self.assertEqual(_positions(first), [(0, "a "), (15, "b ")])
        self.assertEqual((first.width, last.width), (20, 15))
        doc, p = _read("abc  ")
        p.para["alignment"] = "right"
        self.assertEqual(_positions(break_lines(doc, p, 45, Metrics())[0]), [(20, "abc  ")])
        p.cell_end = True
        self.assertEqual(_positions(break_lines(doc, p, 45, Metrics())[0]), [(30, "abc  ")])

    def test_right_aligned_cell_counts_through_the_last_ideographic_space(self):
        for suffix, width in [("  ", 5), ("\u3000\u3000", 25), (" \u3000", 20),
                              ("\u3000 ", 15), ("\u3000 \u3000  ", 30)]:
            with self.subTest(suffix=ascii(suffix)):
                text = "A" + suffix
                # sprmPJc80 = right, followed by a cell mark and a row mark.
                end = len(text) + 1
                doc = Document(document(text + "\x07\x07", paras=[
                    (end, b"\0\0\x03\x24\x02"), (end + 1, b"\0\0\x17\x24\x01"),
                ]))
                p = next(doc.paragraphs())
                line, = break_lines(doc, p, 60, Metrics(), in_table=True)
                self.assertEqual((line.width, _positions(line)), (width, [(60 - width, text)]))

    def test_ideographic_padding_keeps_wrap_alignment_and_underline_rules(self):
        dop = bytearray(500)
        dop[85] = 64  # fDntULTrlSpc
        doc, p = _read("A\u3000BC\vD\u3000 ", entries={31: dop})
        p.cell_end = True
        p.para["alignment"] = "right"
        p.spans[0].char["underline"] = "single"
        wrapped, mid, end = break_lines(doc, p, 20, Metrics(), in_table=True)
        self.assertEqual([(l.width, l.runs[0].x) for l in (wrapped, mid, end)],
                         [(5, 15), (10, 10), (15, 5)])
        self.assertEqual(end.runs[-1].char["underline"], "none")
        self.assertEqual(end.runs[0].char["underline"], "single")
        p.para["alignment"] = "center"
        end = break_lines(doc, p, 20, Metrics(), in_table=True)[-1]
        self.assertEqual((end.width, end.runs[0].x), (5, 7.5))

    def test_justify_recovers_extra_tracking_on_word_spaces(self):
        space = struct.pack("<Hh", 0x8840, 80)
        doc, p = _read("a b c", chars=[(1, b""), (2, space), (3, b""), (4, space)])
        p.para["alignment"] = "justify"
        line, = break_lines(doc, p, 25, Metrics())
        self.assertEqual(_positions(line), [(0, "a"), (5, " "), (10, "b"), (15, " "), (20, "c")])
        self.assertEqual(line.width, 25)

    def test_center_right_decimal_tabs_and_dotted_leader(self):
        doc, p = _read("\tAB\tC\t12.5")
        p.para["tabs"] = [[25, 1, 0], [60, 2, 1], [80, 3, 0]]
        line, = break_lines(doc, p, 100, Metrics())
        self.assertEqual(_positions(line), [(20, "AB"), (30, "....."), (55, "C"), (70, "12.5")])
        doc, p = _read("\tPage 2")
        p.para.update(tabs=[[100, 2, 0]], indent_right_pt=6)
        line, = break_lines(doc, p, 99, Metrics())
        self.assertEqual(_positions(line), [(70, "Page 2")])

    def test_overhanging_terminal_leader_and_repeated_tabs(self):
        doc, p = _read("a\t ")
        p.para["tabs"] = [[30, 0, 1]]
        line, = break_lines(doc, p, 25, Metrics())
        self.assertEqual(_positions(line), [(0, "a"), (5, "....."), (30, " ")])
        doc, p = _read("aaa\t\t\tB")
        doc.default_tab_pt = 10
        a, b = break_lines(doc, p, 25, Metrics())
        self.assertEqual((a.end, b.start, _positions(b)), (4, 4, [(20, "B")]))

    def test_tab_moves_with_the_first_word_and_trailing_blanks_can_wrap(self):
        doc, p = _read("aaa\tBC")
        doc.default_tab_pt = 10
        a, b = break_lines(doc, p, 20, Metrics())
        self.assertEqual((a.end, _positions(b)), (3, [(10, "BC")]))
        dop = bytearray(500)
        dop[84] = 8  # fWrapTrailSpaces
        doc, p = _read("A     ", entries={31: dop})
        self.assertEqual(list(map(_text, break_lines(doc, p, 20, Metrics()))), ["A   ", "  "])

    def test_centered_paragraph_can_ignore_width_of_last_nonleft_tab(self):
        dop = bytearray(544)
        dop[512] = 16  # fForgetLastTabAlign
        doc, p = _read("\tAB", entries={31: dop})
        p.para.update(alignment="center", tabs=[[20, 1, 0]])
        self.assertEqual(_positions(break_lines(doc, p, 60, Metrics())[0]), [(40, "AB")])

    def test_numbering_stop_before_hanging_indent(self):
        dop = bytearray(500)
        dop[84] = 1  # fNoTabForInd disables the implicit paragraph-indent tab.
        doc, p = _read("\tBody", entries={31: dop})
        p.para.update(indent_left_pt=70, indent_first_line_pt=-70, tabs=[[18, 6, 0]])
        p.label = Label("1.", p.mark_char, "tab")
        line, = break_lines(doc, p, 100, Metrics())
        self.assertEqual(_positions(line), [(0, "1."), (36, "Body")])
        p.label = Label("ii", p.mark_char, "space", "right")
        p.para["indent_first_line_pt"] = -60
        self.assertEqual(_positions(break_lines(doc, p, 100, Metrics())[0]), [(0, "ii"), (36, "Body")])
        doc, p = _read("")
        p.label = Label("1.", p.mark_char, "tab")
        p.para.update(alignment="center", tabs=[[36, 1, 0]])
        self.assertEqual(_positions(break_lines(doc, p, 15, Metrics())[0]), [(0, "1.")])

    def test_spacing_grid_table_compatibility_and_empty_paragraph_mark(self):
        dop = bytearray(544)
        dop[512] = 8  # fDontAdjustLineHeightInTable
        doc, p = _read("", entries={31: dop})
        doc.sections[0].update(grid=2, grid_pitch_pt=18)
        p.para["line_spacing"] = {"rule": "multiple", "value": 1.5}
        line, = break_lines(doc, p, 100, Metrics())
        self.assertEqual((line.natural_height, line.height, line.baseline), (14, 27, 12))
        cell, = break_lines(doc, p, 100, Metrics(), in_table=True)
        self.assertEqual((cell.natural_height, cell.height, cell.baseline), (10, 15, 8))
        p.para["line_spacing"] = {"rule": "exact", "value": 20}
        fixed, = break_lines(doc, p, 100, Metrics())
        self.assertEqual((fixed.height, fixed.baseline), (20, 16))
        p.para.update(line_spacing={"rule": "at_least", "value": 14}, snap_to_grid=False)
        minimum, = break_lines(doc, p, 100, Metrics())
        self.assertEqual((minimum.height, minimum.baseline), (14, 10))
        p.para["line_spacing"] = {"rule": "multiple", "value": .75}
        tight, = break_lines(doc, p, 100, Metrics())
        self.assertEqual((tight.height, tight.baseline), (7.5, 6))

    def test_east_asian_latin_and_digit_spacing(self):
        doc, p = _read("甲A8乙")
        self.assertEqual(_positions(break_lines(doc, p, 80, Metrics())[0]),
                         [(0, "甲"), (12.5, "A8"), (25, "乙")])
        p.para.update(space_latin=False, space_digits=False)
        self.assertEqual(_positions(break_lines(doc, p, 80, Metrics())[0]), [(0, "甲A8乙")])

    def test_east_asian_blank_hints_preserve_run_context(self):
        doc, p = _read("  A B", chars=[(1, b""), (2, b"\x35\x08\x01"), (3, b""),
                                       (4, b"\x35\x08\x01")])
        for span in p.spans:
            span.char["font_hint"] = 1
        line, = break_lines(doc, p, 80, Metrics())
        self.assertEqual([r.char.get("_east_blank") for r in line.runs if r.text == " "], [True, True, None])
        self.assertFalse(any("_east_blank" in span.char for span in p.spans))

    def test_compatibility_tracking_only_doubles_on_full_width_characters(self):
        for spacing in (1.5, -1.5):
            for balance in (False, True):
                dop = bytearray(500)
                if not balance:
                    dop[85] = 128  # fDntBlnSbDbWid
                doc, p = _read("甲A", entries={31: dop})
                p.para["space_latin"] = False
                p.spans[0].char["spacing_pt"] = spacing
                line, = break_lines(doc, p, 50, Metrics())
                self.assertEqual(line.width, 15 + (3 if balance else 2) * spacing)
                self.assertEqual(sum(Metrics().measure(r.text, r.char) for r in line.runs), line.width)
                self.assertEqual(p.spans[0].char["spacing_pt"], spacing)

    def test_nonprinting_font_sizes_do_not_change_interword_spacing_height(self):
        large = struct.pack("<HH", 0x4A43, 40)
        doc, p = _read("a b", chars=[(1, b""), (2, large), (3, b""), (4, large)])
        self.assertEqual(p.mark_char["size_pt"], 20)
        self.assertEqual(break_lines(doc, p, 100, Metrics())[0].height, 10)
        doc, p = _read("", chars=[(1, large)])
        self.assertEqual(break_lines(doc, p, 100, Metrics())[0].height, 20)

    def test_large_underlined_space_still_draws_without_raising_the_text(self):
        large = struct.pack("<HHHB", 0x4A43, 48, 0x2A3E, 1)
        doc, p = _read("A\u3000B", chars=[(1, b""), (2, large)])
        line, = break_lines(doc, p, 100, Metrics())
        self.assertEqual((line.height, line.baseline, line.width), (10, 8, 20))
        self.assertEqual((line.runs[1].text, line.runs[1].char["underline"]), ("\u3000", "single"))

    def test_blank_paragraph_height_comes_from_the_mark(self):
        large = struct.pack("<HH", 0x4A43, 48)
        for spaces, mark, expected in [(large, b"", 10), (b"", large, 24)]:
            doc, p = _read(" \u3000", chars=[(2, spaces), (3, mark)])
            line, = break_lines(doc, p, 100, Metrics())
            self.assertEqual(line.height, expected)
            self.assertEqual(_text(line), " \u3000")

    def test_space_separator_heights_inside_text_and_alone(self):
        large = struct.pack("<HH", 0x4A43, 48)
        # Compare with the Word separator controls in acceptance/WORD.md.
        for expected, chars in [(10, " \u2002\u2003\u2005\u3000"),
                                (24, "\xa0\u1680\u2000\u2001\u2004\u2006\u2007\u2008\u2009\u200a\u202f\u205f")]:
            for c in chars:
                with self.subTest(separator=ascii(c)):
                    doc, p = _read("A" + c + "B", chars=[(1, b""), (2, large)])
                    self.assertEqual(break_lines(doc, p, 100, Metrics())[0].height, expected)
                    doc, p = _read(c, chars=[(1, large)])
                    self.assertEqual(break_lines(doc, p, 100, Metrics())[0].height, expected)

    def test_script_position_does_not_enlarge_the_parent_font_box(self):
        class Script(Metrics):
            def metrics(self, text, char):
                if char.get("superscript"):
                    return 9, 0, 9
                if char.get("subscript"):
                    return 4, 3, 7
                return super().metrics(text, char)

        doc, p = _read("A1B2", chars=[(1, b""), (2, b"\x35\x08\x01"), (3, b""), (4, b"\x36\x08\x01")])
        p.spans[1].char["superscript"] = True
        p.spans[3].char["subscript"] = True
        p.para["line_spacing"] = {"rule": "multiple", "value": 1.5}
        line, = break_lines(doc, p, 60, Script())
        self.assertEqual((line.baseline, line.height), (8, 15))
        self.assertTrue(line.runs[1].char["superscript"])
        self.assertTrue(line.runs[3].char["subscript"])

    def test_justified_underline_does_not_extend_into_disabled_trailing_spaces(self):
        dop = bytearray(500)
        dop[85] = 64  # fDntULTrlSpc
        doc, p = _read("a b xxx ", entries={31: dop})
        p.para["alignment"] = "justify"
        p.spans[0].char["underline"] = "single"
        first, last = break_lines(doc, p, 20, Metrics())
        self.assertEqual(first.runs[0].char["_underline_width"], 5)
        for line in (first, last):
            self.assertEqual(line.runs[-1].text, " ")
            self.assertEqual(line.runs[-1].char["underline"], "none")
        self.assertEqual(p.spans[0].char["underline"], "single")

    def test_relative_shape_anchors_follow_alignment_and_line_breaks(self):
        doc, p = _read("A\x08B\vC\x08D")
        p.shapes = [Shape(1, 1, (), 0), Shape(2, 5, (), 0)]
        p.para["alignment"] = "center"
        a, b = break_lines(doc, p, 40, Metrics())
        self.assertEqual((_text(a), a.anchor_x, _text(b), b.anchor_x),
                         ("AB", {1: 20}, "CD", {5: 20}))

    def test_hanging_marks_kinsoku_and_punctuation_compression(self):
        doc, p = _read("甲乙、丙")
        self.assertEqual(list(map(_text, break_lines(doc, p, 25, Metrics()))), ["甲乙、", "丙"])
        self.assertEqual(list(map(_text, break_lines(doc, p, 20, Metrics()))), ["甲", "乙、", "丙"])
        p.para["overflow_punctuation"] = False
        self.assertEqual(list(map(_text, break_lines(doc, p, 25, Metrics()))), ["甲", "乙、", "丙"])
        dop = bytearray(500)
        dop[90] = 3  # fKerningPunct plus punctuation compression.
        doc, p = _read("甲，乙", entries={31: dop})
        line, = break_lines(doc, p, 25, Metrics())
        self.assertEqual(_positions(line), [(0, "甲，"), (15, "乙")])
        doc, p = _read("甲，乙。", entries={31: dop})
        line, = break_lines(doc, p, 35, Metrics())
        self.assertEqual(_positions(line), [(0, "甲，乙。")])
        doc, p = _read("甲，乙。丙， A8-9，", entries={31: dop})
        line, = break_lines(doc, p, 75, Metrics())
        self.assertEqual((_text(line), line.width), (p.text, 75))
        doc, p = _read("甲》《乙", entries={31: dop})
        self.assertEqual(break_lines(doc, p, 80, Metrics())[0].width, 40)
        p.spans[0].char["kerning_pt"] = 1
        self.assertEqual(break_lines(doc, p, 80, Metrics())[0].width, 35)

    def test_hidden_and_revision_spans_keep_raw_positions(self):
        doc, p = _read("AxB", chars=[(1, b""), (2, b"\x3c\x08\x01")])
        visible, = break_lines(doc, p, 50, Metrics())
        self.assertEqual((_text(visible), visible.start, visible.end), ("AB", 0, 3))
        doc = Document(controls()["pending"])
        p = next(doc.paragraphs())
        for view, expected in (("final", "Amount 100"), ("original", "Amount 10")):
            line, = break_lines(doc, p, 80, Metrics(), view=view)
            self.assertEqual((_text(line), line.end), (expected, 10))

    def test_dop_strict_kana_and_custom_prohibited_starts(self):
        for flag in (8, 0x400):  # Word 97 strict and fJapaneseUseLevel2
            dop = bytearray(544)
            struct.pack_into("<H", dop, 90, flag)
            doc, p = _read("あいっう", entries={31: dop})
            self.assertEqual(list(map(_text, break_lines(doc, p, 20, Metrics()))), ["あ", "いっ", "う"])
        doc, p = _read("あいっう")
        self.assertEqual(list(map(_text, break_lines(doc, p, 20, Metrics()))), ["あい", "っう"])
        dop = bytearray(544)
        struct.pack_into("<HHHH", dop, 90, 2 << 7, 1, 0, ord("丙"))
        doc, p = _read("甲乙丙丁", entries={31: dop})
        self.assertEqual(list(map(_text, break_lines(doc, p, 20, Metrics()))), ["甲", "乙丙", "丁"])

    def test_uncached_counter_respects_revision_on_field_delimiter(self):
        doc, p = _read("a\x13PAGE\x15b", chars=[(1, b""), (7, b"\x00\x08\x01")])
        self.assertEqual(_text(break_lines(doc, p, 80, Metrics())[0]), "ab")
        self.assertEqual(_text(break_lines(doc, p, 80, Metrics(), view="original")[0]), "a1b")

    def test_local_page_fields_cached_external_results_and_nested_instructions(self):
        doc, p = _read("\x13PAGE \\* roman\x140\x15/\x13NUMPAGES\x15-\x13SECTION\x15 "
                       "\x13INCLUDETEXT \x13PAGE\x15\x14stored\x15")
        doc.sections[0].update(index=2, number_format=1)
        line, = break_lines(doc, p, 200, Metrics(), page_number=4, page_count=10)
        self.assertEqual(_text(line), "iv/10-3 stored")

    def test_counter_resolver_is_keyed_by_raw_field_start_on_a_continuation(self):
        doc, p = _read("\x13PAGE\x15\v\x13PAGE\x14old\x15/\x13NUMPAGES\x15")
        seen = []

        def page_number(index):
            seen.append(index)
            return 8 if not index else 9

        a, b = break_lines(doc, p, 60, Metrics(), page_number=page_number, page_count=10)
        self.assertEqual((_text(a), _text(b), seen), ("8", "9/10", [0, 7]))
        seen.clear()
        retry, = break_lines(doc, p, 40, Metrics(), raw_start=b.start, page_number=page_number, page_count=10)
        self.assertEqual((_text(retry), retry.start, seen), ("9/10", 7, [7]))

    def test_reflow_in_narrower_column_skips_prior_text_anchors_and_label(self):
        doc, p = _read("\x08one two three")
        p.para.update(indent_left_pt=10, indent_first_line_pt=-10)
        p.label = Label("1", p.mark_char, "space")
        p.shapes = [Shape(1, 0, (), 0)]
        a, b = break_lines(doc, p, 35, Metrics(), raw_start=5)
        self.assertEqual((a.start, a.end, _positions(a), a.anchor_x), (5, 9, [(10, "two ")], {}))
        self.assertEqual(_positions(b), [(10, "three")])

    def test_relative_field_shift_is_scoped_to_one_line(self):
        doc, p = _read("A\x13 ADVANCE \\d3 \\r4 \x15B\vC")
        p.para["line_spacing"] = {"rule": "multiple", "value": 2}
        first, second = break_lines(doc, p, 80, Metrics())
        self.assertEqual((first.height, second.height), (23, 20))
        page = MagicMock()
        first.draw(page, 0, 0)
        second.draw(page, 0, first.height)
        self.assertEqual([call.args[:3] for call in page.text.call_args_list],
                         [(0, 8, "A"), (9, 11, "B"), (0, 31, "C")])

    def test_blank_text_field_reserves_one_digit_per_placeholder(self):
        class Proportional(Metrics):
            def advances(self, text, char):
                return [(7 if ch == "0" else 5) + char.get("spacing_pt", 0) for ch in text]

        doc, p = _read("\x13 FORMTEXT \x14\u2002\u2002\x15/\u2002X")
        line, = break_lines(doc, p, 100, Proportional())
        self.assertEqual(_positions(line), [(0, "\u2002\u2002"), (14, "/\u2002X")])
        self.assertEqual(line.width, 29)

    def test_blank_text_field_reserves_its_height_even_in_an_empty_cell(self):
        large = struct.pack("<HH", 0x4A43, 48)
        placeholder = "\x13 FORMTEXT \x14" + "\u2002" * 5 + "\x15"
        for result, mark, expected in [(large, b"", 24), (b"", large, 10)]:
            text = placeholder + "\x07\x07"
            doc = Document(document(text, chars=[(len(placeholder), result), (len(text), mark)],
                                    paras=[(len(text) - 1, b"\0\0"), (len(text), b"\0\0\x17\x24\x01")]))
            p = next(doc.paragraphs())
            self.assertTrue(p.cell_end)
            line, = break_lines(doc, p, 100, Metrics(), in_table=True)
            self.assertEqual(line.height, expected)
            self.assertEqual(_text(line), "\u2002" * 5)
            self.assertFalse(any("_form_placeholder" in s.char for s in p.spans))

    def test_inline_text_field_height_uses_result_formatting(self):
        large = struct.pack("<HH", 0x4A43, 48)
        start = "A\x13 FORMTEXT \x14"
        end = len(start) + 5
        for code, result, expected in [(large, b"", 10), (b"", large, 24)]:
            doc, p = _read(start + "\u2002" * 5 + "\x15B",
                           chars=[(1, b""), (len(start), code), (end, result), (end + 1, code)])
            line, = break_lines(doc, p, 100, Metrics())
            self.assertEqual(line.height, expected)
            self.assertEqual(_text(line), "A" + "\u2002" * 5 + "B")

    def test_checkbox_and_inline_picture_share_the_baseline(self):
        doc, p = _read("A\x13FORMCHECKBOX\x15\x01\x08B")
        p.fields[0].form = {"checked": True, "size_pt": 10}
        p.spans[1].char = dict(p.spans[1].char, object_offset=0)
        picture = Mock(width=18, height=17)
        with patch("legacydoc.drawings.inline", return_value=picture) as lookup:
            line, = break_lines(doc, p, 100, Metrics())
        lookup.assert_called_once_with(doc, p.spans[1].char)
        self.assertEqual((line.width, line.height, line.baseline), (40, 19, 17))
        page = MagicMock()
        line.draw(page, 3, 4)
        picture.draw.assert_called_once_with(page, 20, 4)
        self.assertEqual((page.rect.call_count, page.line.call_count), (1, 2))
        self.assertEqual(page.text.call_args.args[:3], (38, 21, "B"))

    def test_font_alignment_in_a_line_with_a_taller_picture(self):
        for align, y in ((0, 8), (1, 13), (3, 18)):
            props = struct.pack("<HHH", 0, 0x4439, align)
            doc, p = _read("A\x01", paras=[(3, props)])
            p.spans[1].char = dict(p.spans[1].char, object_offset=0)
            picture = Mock(width=15, height=20)
            with patch("legacydoc.drawings.inline", return_value=picture):
                line, = break_lines(doc, p, 100, Metrics())
            self.assertEqual((line.height, line.baseline), (20, 20))
            page = MagicMock()
            line.draw(page, 0, 0)
            picture.draw.assert_called_once_with(page, 5, 0)
            self.assertEqual(page.text.call_args.args[:3], (0, y, "A"))

    def test_numbered_and_custom_footnote_references(self):
        text = "A\x02\vB*\r"
        doc = Document(document(text, stories={"footnotes": "a\rb\r\r"}, entries={
            2: struct.pack("<IIIHH", 1, 4, len(text) + 1, 1, 0),
            3: struct.pack("<IIII", 0, 2, 4, 5),
        }))
        first, last = break_lines(doc, next(doc.paragraphs()), 80, Metrics())
        self.assertEqual((_text(first), first.notes), ("A1", ("word/footnotes.xml#1",)))
        self.assertEqual((_text(last), last.notes), ("B*", ("word/footnotes.xml#2",)))

    def test_bound_expansion_of_tiny_leader_marks(self):
        doc, p = _read("\t")
        p.para["tabs"] = [[100, 0, 1]]
        metrics = Metrics()
        metrics.measure = Mock(return_value=.002)
        with self.assertRaisesRegex(Failure, "Oversized tab leader"):
            break_lines(doc, p, 100, metrics)
