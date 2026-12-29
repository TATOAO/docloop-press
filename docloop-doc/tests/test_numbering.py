"""Exercise real PAPX records and FIB list tables without any external assets."""

import struct
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pypdfium2 as pdfium

from legacydoc.canvas import Canvas
from legacydoc.content import compare_content
from legacydoc.edits import apply_ops
from legacydoc.errors import Failure
from legacydoc.files import digest
from legacydoc.fonts import FontSet
from legacydoc.layout import paginate
from legacydoc.model import Document
from legacydoc.numbering import format_number, list_positions
from legacydoc.validation import validate_ops
from tests.fixtures import document
from tests.font_fixture import write_font


def _level(pattern, slots=(), *, kind=0, flags=0, start=1, follow=0, restart=0, para=b"", char=b""):
    # LVLF stores CHPX size before PAPX size, but the PAPX is written first.
    header = struct.pack("<IBB9sB8xBBBx", start, kind, flags, bytes(slots), follow,
                         len(char), len(para), restart)
    text = pattern.encode("utf-16-le")
    return header + para + char + struct.pack("<H", len(text) // 2) + text


def _tables(levels, overrides=((),), *, style=0xFFF):
    simple = len(levels) == 1
    if not simple:
        levels = [*levels, *[_level("", kind=255, follow=2)] * (9 - len(levels))]
    lst = struct.pack("<HI4x9HBB", 1, 125, style, *([0xFFF] * 8), simple, 0)
    lfo = struct.pack("<I", len(overrides))
    lfo += b"".join(struct.pack("<I8xB3x", 125, len(records)) for records in overrides)
    lfo += b"".join(b"\xff" * 4 + b"".join(records) for records in overrides)
    return {73: lst + b"".join(levels), 74: lfo}


def _pap(ref=1, depth=0):
    return struct.pack("<HHBHh", 0, 0x260A, depth, 0x460B, ref)


def _stylesheet(*, indent=b""):
    def style(index, name, base, para=b"", char=b""):
        record = struct.pack("<HHH4xH", index, base << 4 | 1, 2, len(name))
        record += (name + "\0").encode("utf-16-le")
        for props in (struct.pack("<H", index) + para, char):
            record += struct.pack("<H", len(props)) + props + bytes(len(props) % 2)
        return struct.pack("<H", len(record)) + record

    return (struct.pack("<HHH14x", 18, 3, 10)
            + style(0, "Normal", 0xFFF)
            + style(1, "Numbered", 0, _pap()[2:] + struct.pack("<HH", 0xA413, 100) + indent,
                    struct.pack("<HBHH", 0x0835, 129, 0x4A43, 24))
            + style(2, "Child", 1, struct.pack("<HH", 0xA413, 160), struct.pack("<HH", 0x4A43, 28)))


def _read(tables, paragraphs):
    paras = [(2 * i, record) for i, record in enumerate(paragraphs, 1)]
    return Document(document("x\r" * len(paras), paras=paras, entries=tables))


def _labels(doc):
    return [p.label.text if p.label else None for p in doc.paragraphs()]


class ListTests(unittest.TestCase):
    def test_interleaved_templates_and_a_child_start_override(self):
        # The variable LVLs follow *all* LSTFs. LFO order is unrelated to LSTF order.
        simple = _tables([_level("\0)", [1], start=0)])
        nested = _tables([_level("\0.", [1], kind=1, start=4), _level("\0.\1", [1, 3], flags=4)])
        lst = (struct.pack("<HI", 2, 404) + simple[73][6:30] + nested[73][2:30]
               + simple[73][30:] + nested[73][30:])
        lfo = struct.pack("<I", 3)
        lfo += b"".join(struct.pack("<I8xB3x", key, count) for key, count in [(125, 0), (404, 0), (125, 1)])
        lfo += b"\xff" * 12 + struct.pack("<II", 7, 0x11)
        doc = _read({73: lst, 74: lfo}, [_pap(), _pap(2), _pap(1, 1), _pap(3, 1),
                                        _pap(2), _pap(1, 1), _pap(), _pap(3, 1)])
        self.assertEqual(_labels(doc), ["IV.", "0)", "4.1", "4.7", "1)", "4.8", "V.", "5.1"])

    def test_numbering_inherited_from_a_linked_paragraph_style(self):
        # Linked style 1 is also the parent of style 2. Neither selection
        # should apply the style's bold toggle twice or replace child settings.
        tables = _tables([_level("\0.", [1], char=struct.pack("<HB", 0x0835, 129))], style=1)
        tables[1] = _stylesheet()
        parent, child = struct.pack("<H", 1), struct.pack("<H", 2)
        doc = _read(tables, [parent, child, child + _pap(0)[2:], child])
        self.assertEqual(_labels(doc), ["1.", "2.", None, "3."])
        for p, size, before in zip(doc.paragraphs(), (12, 14, 14, 14), (5, 8, 8, 8), strict=True):
            self.assertTrue(p.spans[0].char["bold"])
            self.assertEqual(p.para["space_before_pt"], before)
            if p.label:
                self.assertFalse(p.label.char["bold"])
                self.assertEqual(p.label.char["size_pt"], size)

    def test_unnumbered_level_retains_heading_indents_and_supplies_missing_defaults(self):
        # A paragraph can repeat its style's list selection in the PAPX.
        # Both generations of left-indent sprms describe the same indent.
        indent = struct.pack("<Hh", 0x840F, 960)
        defaults = struct.pack("<HhHh", 0x845E, 0, 0x8460, -240)
        tables = _tables([_level("", kind=255, follow=2, para=defaults)])
        tables[1] = _stylesheet(indent=indent)
        heading = struct.pack("<H", 1) + _pap()[2:]
        zero = struct.pack("<Hh", 0x845E, 0)
        doc = _read(tables, [heading, heading + zero, _pap()])
        self.assertEqual(_labels(doc), [None, None, None])
        self.assertEqual([(p.para["indent_left_pt"], p.para["indent_first_line_pt"])
                          for p in doc.paragraphs()], [(48, -12), (0, -12), (0, -12)])

    def test_numbered_levels_literals_and_separators_still_set_indents(self):
        indent = struct.pack("<Hh", 0x845E, 960)
        defaults = struct.pack("<Hh", 0x845E, 360)
        heading = struct.pack("<H", 1) + _pap()[2:]
        for kind, pattern, slots, follow, label in (
            (0, "\0.", [1], 2, "1."), (0, "", [], 2, None), (255, "§", [], 2, "§"),
            (255, "", [], 0, ""), (255, "", [], 1, ""),
        ):
            with self.subTest(kind=kind, pattern=pattern, follow=follow):
                tables = _tables([_level(pattern, slots, kind=kind, follow=follow, para=defaults)])
                tables[1] = _stylesheet(indent=indent)
                doc = _read(tables, [heading])
                self.assertEqual(_labels(doc), [label])
                self.assertEqual(next(doc.paragraphs()).para["indent_left_pt"], 18)

    def test_linked_style_direct_overrides_survive_edits(self):
        tables = _tables([_level("\0.", [1])], style=1)
        tables[1] = _stylesheet()
        # A is explicitly regular, B inherits bold from the list. The
        # unlinked Normal style would report both characters as regular.
        source = document("AB rest\rNext\r", entries=tables,
                          chars=[(1, struct.pack("<HB", 0x0835, 0)), (2, b""),
                                 (7, struct.pack("<HB", 0x0836, 1))],
                          paras=[(8, _pap() + struct.pack("<HH", 0xA413, 160)),
                                 (13, struct.pack("<H", 1))])
        doc = Document(source, editing=True)
        first, second = doc.paragraphs()
        self.assertEqual(first.style, "Normal")
        self.assertEqual(first.para["space_before_pt"], 8)
        self.assertEqual([s.char["bold"] for s in first.spans], [False, True, True])
        self.assertTrue(first.label.char["bold"])
        self.assertEqual(first.label.char["size_pt"], 12)
        ops = [{"op": "text.replace", "target": {"find": original}, "args": {"text": value}}
               for original, value in [("AB", "XY"), ("rest", "remainder")]]
        warnings = []
        _, data, _ = apply_ops(doc, {"ops": validate_ops(ops)}, warnings=warnings)
        self.assertEqual([w["details"]["properties"] for w in warnings], [["bold"]])
        reopened = Document(data)
        self.assertEqual(_labels(reopened), ["1.", "2."])
        after, last = reopened.paragraphs()
        self.assertEqual(after.text, "XY remainder")
        self.assertEqual(after.para, first.para)
        self.assertEqual(after.label, first.label)
        self.assertEqual(last.para, second.para)
        chars = [s.char for s in after.spans for _ in s.text]
        self.assertEqual(chars, [first.spans[0].char] * 2 + [first.spans[-1].char] * 10)

    def test_legal_numbering_restart_limits_and_skipped_level(self):
        tables = _tables([
            _level("\0.", [1], kind=1, start=3),
            _level("(\0.\1)", [2, 4], kind=4),
            _level("§\0/\1/\2", [2, 4, 6], kind=22, flags=4),
            _level("\3", [1], start=7, flags=8, restart=1),
        ])
        depths = (0, 1, 2, 12, 2, 3, 1, 2, 3, 0, 1, 2, 3)
        doc = _read(tables, [_pap(depth=i) for i in depths])
        self.assertEqual(_labels(doc), ["III.", "(III.a)", "§3/1/01", None, "§3/1/02", "7",
                                        "(III.b)", "§3/2/01", "8", "IV.", "(IV.a)", "§4/1/01", "7"])

    def test_overrides_share_a_sequence_and_restart_only_once(self):
        restart = struct.pack("<II", 7, 0x10)
        # Both flags set. The embedded LVL owns the start and the first
        # four LFOLVL bytes are undefined, even if they look out of range.
        roman = struct.pack("<II", 0xFFFFFFFF, 0x30) + _level("\0.", [1], kind=2, start=5)
        tables = _tables([_level("\0.", [1])], ((), (restart,), (roman,)))
        doc = _read(tables, [_pap(i) for i in (1, 0, 1, 2, 2, -2047, 1, 3, 3)])
        self.assertEqual(_labels(doc), ["1.", None, "2.", "7.", "8.", None, "9.", "v.", "vi."])

    def test_swapping_overrides_preserves_the_parents_format_and_child_count(self):
        roman = struct.pack("<II", 0, 0x20) + _level("\0.", [1], kind=1)
        continuous = struct.pack("<II", 0, 0x21) + _level("\0.\1", [1, 3], flags=8)
        tables = _tables([_level("\0.", [1]), _level("\0.\1", [1, 3])], ((), (roman, continuous)))
        doc = _read(tables, [_pap(2), _pap(1, 1), _pap(), _pap(2, 1), _pap(2), _pap(1, 1)])
        self.assertEqual(_labels(doc), ["I.", "I.1", "2.", "2.2", "III.", "III.1"])

    def test_cp_offsets_skip_variable_size_overrides(self):
        level = struct.pack("<II", 0, 0x20) + _level("§\0.", [2], kind=1, char=b"\x35\x08\x01")
        restart = struct.pack("<II", 3, 0x10)
        tables = _tables([_level("\0.", [1])], ((level,), (restart,), ()))
        doc = _read(tables, [_pap()])
        first = 4 + 16 * 3
        second = first + 4 + len(level)
        self.assertEqual(list_positions(doc.binary), [first, second, second + 4 + len(restart)])
        self.assertEqual(list_positions(Document(document("x\r")).binary), [])

    def test_picture_bullets_warn_once_and_keep_the_fallback_glyph(self):
        picture = struct.pack("<HIHH", 0x6887, 0, 0x4888, 1)
        # Bullet levels have no start or restart value even when the flag
        # is set. Ignore unused data in the underlying fields.
        bullet = _level("•", kind=23, start=0xFFFFFFFF, flags=8, restart=255, char=picture)
        doc = _read(_tables([bullet]), [_pap(), _pap()])
        self.assertEqual(_labels(doc), ["•", "•"])
        self.assertEqual([w["code"] for w in doc.warnings], ["x-docloop-doc.picture_bullet"])

    def test_unused_bullet_slot_does_not_block_an_active_numbered_level(self):
        tables = _tables([_level("", kind=23), _level("\1.", [1])])
        doc = _read(tables, [_pap(depth=1), _pap(depth=1)])
        self.assertEqual(_labels(doc), ["1.", "2."])
        with self.assertRaises(Failure) as exc:
            _read(tables, [_pap(depth=0)])
        self.assertEqual(exc.exception.code, "invalid_input")

    def test_list_text_and_mark_properties_stay_separate_from_doctext(self):
        tables = _tables([_level("🗒第\0条 ", [4], kind=39, start=19, follow=2, char=b"\x35\x08\x01")])
        doc = _read(tables, [_pap(), _pap(), _pap()])
        self.assertEqual(_labels(doc), ["🗒第十九条 ", "🗒第二十条 ", "🗒第二十一条 "])
        item = doc.inspect("format")["stories"][0]["blocks"][0]
        self.assertEqual(item["text"], "x")
        self.assertEqual(item["runs"][0]["end"], 1)
        self.assertFalse(item["runs"][0]["char"]["bold"])
        self.assertTrue(item["x-docloop-doc.label"]["char"]["bold"])
        self.assertEqual(item["x-docloop-doc.label"]["follow"], "nothing")

    def test_bullets_indents_numbering_tabs_and_negative_list_index(self):
        indent = struct.pack("<HhHh", 0x845E, 720, 0x8460, -360)
        tab = struct.pack("<HBBBhB", 0xC615, 5, 0, 1, 720, 6)
        delete = struct.pack("<HBBhB", 0xC60D, 4, 1, 720, 0)
        custom = struct.pack("<HhHh", 0x845E, 400, 0x8460, -120)
        tables = _tables([_level("\uf0b7", kind=23, flags=2, follow=1, para=indent + tab,
                                 char=struct.pack("<HH", 0x4A43, 24))])
        doc = _read(tables, [_pap(), _pap() + custom + delete, _pap(-1)])
        first, second, third = doc.paragraphs()
        self.assertEqual(first.label.text, "\uf0b7")
        self.assertEqual(first.label.alignment, "right")
        self.assertEqual(first.label.follow, "space")
        self.assertEqual(first.label.char["size_pt"], 12)
        self.assertEqual(first.mark_char["size_pt"], 10)
        self.assertEqual(first.para["tabs"], [[36, 6, 0]])
        self.assertFalse(second.para["tabs"])
        self.assertEqual([(p.para["indent_left_pt"], p.para["indent_first_line_pt"])
                          for p in (first, second, third)], [(36, -18), (20, -6), (0, 0)])

    def test_separate_story_sequences(self):
        tables = _tables([_level("\0.", [1])])
        tables[5] = struct.pack("<4I", 0, 2, 4, 5)
        doc = Document(document("x\rx\r", paras=[(8, _pap())], entries=tables, stories={"comments": "a\rb\r\r"}))
        self.assertEqual(_labels(doc), ["1.", "2.", "1.", "1."])

    def test_generated_labels_are_searchable_in_the_pdf(self):
        indent = struct.pack("<HhHh", 0x845E, 720, 0x8460, -720)
        tables = _tables([_level("第\0条", [2], kind=39, para=indent)])
        doc = _read(tables, [_pap(), _pap()])
        with TemporaryDirectory() as directory:
            source = Path(directory) / "fonts"
            source.mkdir()
            write_font(source / "list.ttf", codepoints=map(ord, " x第一二条"))
            canvas = Canvas(FontSet.create(Path(directory) / "snapshot", source))
            self.assertEqual(paginate(doc, canvas), 1)
            with pdfium.PdfDocument(canvas.pdf()) as pdf, closing(pdf[0]) as page, closing(page.get_textpage()) as text:
                self.assertEqual("".join(text.get_text_bounded().split()), "第一条x第二条x")
        self.assertEqual([p.text for p in doc.paragraphs()], ["x", "x"])

    def test_unknown_numbering_warns_once(self):
        doc = _read(_tables([_level("\0.", [1], kind=201)]), [_pap(), _pap()])
        self.assertEqual(_labels(doc), ["1.", "2."])
        self.assertEqual([w["code"] for w in doc.warnings], ["x-docloop-doc.list_format"])

    def test_removing_a_label_changes_content_report_without_changing_text(self):
        before = _read(_tables([_level("\0.", [1])]), [_pap()])
        after = _read(_tables([_level("", kind=255, follow=2)]), [_pap()])
        report = compare_content(before.inspect("format"), after.inspect("format"),
                                 digest(before.binary.source), digest(after.binary.source))
        change, = report["diffs"]
        self.assertEqual(change["kind"], "format.para")
        left = change["evidence"]["left"]
        self.assertEqual(left["text"], "x")
        self.assertEqual(left["properties"]["x-docloop-doc.label"]["text"], "1.")
        self.assertIsNone(change["evidence"]["right"]["properties"]["x-docloop-doc.label"])

    def test_invalid_references_and_malformed_lengths_are_failures(self):
        valid = _tables([_level("\0.", [1])])
        for tables, props in [
            (valid, _pap(2)),
            (valid, _pap(depth=1)),
            (_tables([_level("\0.", [3])]), _pap()),
            (_tables([_level("\1.", [1])]), _pap()),
            (_tables([_level("☐☐", kind=23)]), _pap()),
            ({**valid, 74: valid[74][:-1]}, _pap()),
            ({**valid, 74: b"\xff" * 4}, _pap()),
        ]:
            with self.subTest(tables=tables, props=props), self.assertRaises(Failure) as exc:
                _read(tables, [props])
            self.assertEqual(exc.exception.code, "invalid_input")


class CounterTests(unittest.TestCase):
    def test_western_counters(self):
        for number, kind, expected in [
            (7, 0, "7"), (1994, 1, "MCMXCIV"), (14, 2, "xiv"), (28, 3, "BB"),
            (54, 4, "bbb"), (111, 5, "111th"), (122, 5, "122nd"), (235, 6, "Two hundred thirty-five"),
            (1001, 7, "One thousand first"), (12, 7, "Twelfth"), (7, 22, "07"), (12, 57, "- 12 -"),
            (30, 58, "аа"), (1, 255, ""),
        ]:
            with self.subTest(number=number, kind=kind):
                self.assertEqual(format_number(number, kind), expected)

    def test_east_asian_counters(self):
        for number, kind, expected in [
            (10, 10, "一〇"), (101, 11, "百一"), (47, 12, "ｱ"), (2, 13, "ﾛ"), (12, 14, "１２"),
            (12, 16, "壱拾弐"), (2, 18, "②"), (3, 20, "ウ"), (49, 21, "イ"), (15, 24, "가"),
            (2, 25, "ㄴ"), (10, 27, "⑽"), (11, 28, "11"), (10, 29, "㈩"), (10, 30, "癸"),
            (11, 30, "11"), (12, 31, "亥"), (61, 32, "甲子"), (101, 33, "一○一"),
            (23, 34, "貳拾叁"), (102, 35, "一百零二"), (123, 37, "一二三"),
            (123, 38, "壹佰贰拾叁"), (10, 39, "十"), (11, 39, "十一"), (1002, 39, "一千零二"),
            (101, 41, "일영일"), (101, 42, "백일"), (21, 43, "스물하나"), (109, 43, "백구"),
            (100000001, 16, "壱億壱"), (1000000, 44, ""), (10000000, 43, ""),
        ]:
            with self.subTest(number=number, kind=kind):
                self.assertEqual(format_number(number, kind), expected)

    def test_other_regional_counters_and_direction_marks(self):
        for number, kind, expected in [
            (15, 45, "טו"), (616, 45, "םטז"), (29, 46, "أأ\u200c"),
            (23, 47, "\u200fאת"), (3, 48, "\u200cج"), (38, 49, "कक"),
            (17, 50, "अं"), (108, 51, "१०८"), (42, 53, "กก"), (91, 54, "๙๑"),
        ]:
            with self.subTest(number=number, kind=kind):
                self.assertEqual(format_number(number, kind), expected)
