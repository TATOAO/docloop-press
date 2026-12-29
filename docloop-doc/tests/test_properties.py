"""MS-DOC property streams, character styles and paragraph defaults."""

from __future__ import annotations

import struct
import unittest

from legacydoc.content import compare_content
from legacydoc.edits import apply_ops
from legacydoc.errors import Failure
from legacydoc.files import digest
from legacydoc.model import Document
from legacydoc.properties import (
    para_format,
    read_props,
    records,
    shading,
    tabs,
    toggled,
)
from tests.fixtures import document


def _style(name, base, *, char=b"", para=None):
    kind = 2 if para is None else 1
    lists = (char,) if para is None else (bytes(2) + para, char)
    raw = struct.pack("<HHH4xH", 0, base << 4 | kind, len(lists), len(name))
    raw += (name + "\0").encode("utf-16-le")
    for data in lists:
        raw += struct.pack("<H", len(data)) + data + bytes(len(data) & 1)
    return struct.pack("<H", len(raw)) + raw


def _styles(*entries):
    return struct.pack("<HHH14x", 18, len(entries), 10) + b"".join(entries)


def _font(name):
    string = (name + "\0").encode("utf-16-le")
    return bytes([39 + len(string)]) + bytes(39) + string


def _toggle(code, flag=1):
    return struct.pack("<HB", code, flag)


class StreamTests(unittest.TestCase):
    def test_variable_operands_end_before_the_next_opcode(self):
        definition = bytes(300)
        table = struct.pack("<HH", 0xD608, 301) + definition
        elided = struct.pack("<BhhBhB", 1, 360, 20, 1, 540, 2)
        stop = _toggle(0xC615, 255) + elided
        color = struct.pack("<HI", 0x6870, 0x00332211)
        raw = table + stop + color
        self.assertEqual(read_props(raw), ((0xD608, definition), (0xC615, elided), (0x6870, color[2:])))
        self.assertEqual([raw[start:end] for _, _, start, end in records(raw)], [table, stop, color])

    def test_truncation_and_invalid_sizes(self):
        for raw in (b"\x01", b"\x30\x4a", b"\x89\xca", b"\x15\xc6\xff",
                    b"\x08\xd6\0\0", b"\x08\xd6\x08\0abc", b"\x15\xc6\xff\x02\0"):
            with self.subTest(raw=raw), self.assertRaises(Failure) as error:
                read_props(raw)
            self.assertEqual(error.exception.code, "invalid_input")

    def test_tabs_replace_by_position_and_delete_with_tolerance(self):
        first = [[17.5, 0, 1], [18, 0, 1], [19.5, 2, 0], [36, 0, 0]]
        raw = struct.pack("<BhhBhhBB", 1, 360, 20, 2, -120, 720, 3, 10)
        self.assertEqual(tabs(raw, first, close=True), [[-6, 3, 0], [19.5, 2, 0], [36, 2, 1]])
        self.assertEqual(tabs(struct.pack("<BhB", 1, 360, 0), first), first[:1] + first[2:])
        for broken in (b"", b"\1\0", b"\0\1\0\0"):
            with self.assertRaises(Failure):
                tabs(broken, first)

    def test_paragraph_units_and_signed_hanging_indent(self):
        raw = struct.pack("<HhHhhHH", 0x8460, -210, 0x6412, -315, 0, 0xA414, 120)
        fmt = para_format(read_props(raw))
        self.assertEqual((fmt["indent_first_line_pt"], fmt["space_after_pt"]), (-10.5, 6))
        self.assertEqual(fmt["line_spacing"], {"rule": "exact", "value": 15.75})
        for value, rule, result in [(360, 1, {"rule": "multiple", "value": 1.5}),
                                    (240, 1, {"rule": "single"}),
                                    (315, 0, {"rule": "at_least", "value": 15.75})]:
            fmt = para_format(((0x6412, struct.pack("<hh", value, rule)),))
            self.assertEqual(fmt["line_spacing"], result)

    def test_percentage_fill_ranges_indexed_and_rgb(self):
        for pattern, expected in [(0, "FFFFFF"), (1, "000000"), (3, "E6E6E6"),
                                  (8, "808080"), (0x23, "F9F9F9"), (0x26, "D9D9D9"),
                                  (0x2E, "8C8C8C"), (0x3D, "060606")]:
            with self.subTest(pattern=pattern):
                rgb = struct.pack("<IIH", 0, 0xFFFFFF, pattern)
                indexed = struct.pack("<H", 1 | 8 << 5 | pattern << 10)
                self.assertEqual(shading(rgb), expected)
                self.assertEqual(shading(indexed), expected)
        self.assertIsNone(shading(bytes(8) + b"\xff\xff"))
        self.assertIsNone(shading(b"\xff\xff"))
        self.assertEqual(shading(bytes.fromhex("FF0000000000FF000800")), "800080")

    def test_paragraph_indirection_uses_the_data_stream_and_rejects_loops(self):
        indirect = bytes(2) + struct.pack("<HI", 0x6646, 0)
        def read(raw):
            return Document(document("Body\r", paras=[(5, indirect)], data=struct.pack("<H", len(raw)) + raw))
        p, = read(struct.pack("<HH", 0xA413, 250)).paragraphs()
        self.assertEqual(p.para["space_before_pt"], 12.5)
        with self.assertRaisesRegex(Failure, "Cyclic"):
            read(indirect[2:])


class CascadeTests(unittest.TestCase):
    def test_relative_toggles_use_the_style_as_base(self):
        self.assertEqual([toggled(v, True) for v in (0, 1, 128, 129)], [False, True, True, False])
        with self.assertRaises(Failure):
            toggled(7)
        styles = _styles(_style("Normal", 0xFFF, char=_toggle(0x0835), para=b""),
                         _style("Child", 0, para=struct.pack("<Hh", 0x840F, -120)))
        doc = Document(document("ab\r", entries={1: styles}, paras=[(3, b"\1\0")],
                                chars=[(1, _toggle(0x0835, 129) * 2)]))
        p, = doc.paragraphs()
        self.assertEqual(p.para["indent_left_pt"], -6)
        self.assertEqual([s.char["bold"] for s in p.spans], [False, True])

    def test_character_style_and_plain_reset_preserve_markers_and_hints(self):
        styles = _styles(_style("Normal", 0xFFF, char=_toggle(0x0835), para=b""),
                         _style("Inline", 0xFFF, char=_toggle(0x0836)))
        props = (_toggle(0x0835, 0) + _toggle(0x0837) + _toggle(0x2A0C, 7) + _toggle(0x286F)
                 + _toggle(0x0855) + _toggle(0x0802) + struct.pack("<HH", 0x4A30, 1))
        plain = props + _toggle(0x2A33, 0)
        cleared = plain + _toggle(0x0855, 0) + _toggle(0x0802, 0)
        doc = Document(document("abc\r", entries={1: styles}, chars=[(1, props), (2, plain), (3, cleared)]))
        styled, reset, last = [s.char for s in next(doc.paragraphs()).spans]
        self.assertEqual(styled["style"], "Inline")
        self.assertTrue(styled["italic"])
        self.assertFalse(reset["italic"])
        self.assertNotIn("style", reset)
        for char in (styled, reset):
            self.assertTrue(char["bold"] and char["special"] and char["field_hidden"])
            self.assertFalse(char["strike"])
            self.assertEqual((char["highlight"], char["font_hint"]), ("yellow", 1))
        self.assertNotIn("special", last)
        self.assertNotIn("field_hidden", last)

    def test_script_hint_is_effective_only_with_distinct_font_slots(self):
        names = struct.pack("<HH", 2, 0) + _font("Latin") + _font("East")
        code = struct.pack("<HH", 0x4A50, 1)
        doc = Document(document("  x\r", entries={15: names}, chars=[
            (1, code + _toggle(0x286F)), (2, code), (3, _toggle(0x286F)),
        ]))
        runs = doc.inspect("format")["stories"][0]["blocks"][0]["runs"]
        self.assertEqual([r["char"].get("font_hint") for r in runs], [1, None, None])
        self.assertEqual(runs[0]["char"]["font_east_asia"], "East")
        self.assertEqual(next(doc.paragraphs()).spans[2].char["font_hint"], 1)

    def test_script_hints_cannot_split_a_latin_word_or_number_in_an_inspection(self):
        names = struct.pack("<HH", 2, 0) + _font("Latin") + _font("East")
        code = struct.pack("<HH", 0x4A50, 1)
        hinted = code + _toggle(0x286F)

        def read(chars):
            doc = Document(document("A75B 42\r", entries={15: names}, chars=chars))
            return doc.inspect("format")["stories"][0]["blocks"][0]["runs"]

        runs = read([(7, hinted)])
        self.assertEqual(runs, read([(2, code), (5, hinted), (7, code)]))
        self.assertEqual([(r["start"], r["end"], r["char"].get("font_hint")) for r in runs],
                         [(0, 4, None), (4, 5, 1), (5, 7, None)])
        self.assertEqual(len(read([(1, code), (2, hinted), (7, code)])), 1)

    def test_replacing_ideographs_with_latin_text_preserves_the_raw_hint_and_effective_style(self):
        names = struct.pack("<HH", 2, 0) + _font("Latin") + _font("East")
        props = struct.pack("<HH", 0x4A50, 1) + _toggle(0x286F)
        data = document("記錄 □\r", entries={15: names}, chars=[(4, props)])
        doc = Document(data, editing=True)
        for value in ("AB", "Report"):
            op = {"op": "text.replace", "target": {"find": "記錄"}, "args": {"text": value}}
            _, saved, _ = apply_ops(doc, {"ops": [op]})
            repaired = Document(saved)
            report = compare_content(doc.inspect("format"), repaired.inspect("format"), digest(data), digest(saved))
            change, = report["diffs"]
            self.assertEqual(change["kind"], "content.replace")
            self.assertEqual(change["evidence"]["right"]["text"], value)
            self.assertTrue(all(s.char.get("font_hint") == 1 for s in next(repaired.paragraphs()).spans))
            runs = repaired.inspect("format")["stories"][0]["blocks"][0]["runs"]
            self.assertEqual([(r["start"], r["char"].get("font_hint")) for r in runs], [(0, None), (len(value), 1)])

    def test_cycle_and_missing_base_rejected(self):
        for parent in (0, 1):
            with self.subTest(parent=parent), self.assertRaises(Failure) as error:
                Document(document("Body\r", entries={1: _styles(_style("Normal", parent, para=b""))}))
            self.assertEqual(error.exception.code, "invalid_input")


if __name__ == "__main__":
    unittest.main()
