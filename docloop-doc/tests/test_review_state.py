"""Nonprinting review records and the layout settings that affect the page."""

import struct
import unittest

import pypdfium2

from legacydoc.model import Document
from legacydoc.stories import section_props
from tests.fixtures import document, textbox
from tests.test_drawings import _render
from tests.test_layout import render
from tests.test_model import compare


def _flag(code, value=1):
    return struct.pack("<HB", code, value)


def _change(code):
    return struct.pack("<HBBHI", code, 7, 1, 0, 0x07ECD9E3)


def _table(marked):
    def row(i):
        props = _flag(0x2417) + struct.pack("<HBBH", 0x7621, 0, 1, 1000)
        return bytes(2) + props + (_change(0xD667) if i == marked else b"")

    return document("A\x07\x07B\x07\x07", paras=[(2, bytes(2)), (3, row(0)), (5, bytes(2)), (6, row(1))])


class RevisionContextTest(unittest.TestCase):
    def test_isolated_paragraph_mark_format_revision(self):
        a = document("A\rB\r")
        b = document("A\rB\r", chars=[(1, b""), (2, _change(0xCA89))])
        diff, = compare(a, b)
        self.assertEqual(diff["kind"], "revision.insert")
        right = diff["evidence"]["right"]
        self.assertEqual((right["range"]["start"], right["range"]["end"]), (1, 1))
        mark, = right["revisions"]
        self.assertEqual(mark["type"], "format")
        self.assertTrue(mark["paragraph_mark"])

    def test_revision_moving_to_another_table_row(self):
        change, = compare(_table(0), _table(1))
        self.assertEqual(change["kind"], "revision.change")
        self.assertEqual([change["evidence"][side]["revisions"][0]["row"] for side in ("left", "right")], [0, 1])

    def test_changes_within_the_same_hidden_field_instruction(self):
        def at(i):
            return document("A\x13 REF bookmark \x14X\x15\r", chars=[(i, b""), (i + 1, _change(0xCA89))])

        change, = compare(at(3), at(7))
        self.assertEqual(change["kind"], "revision.change")
        for side, start in (("left", 2), ("right", 6)):
            mark, = change["evidence"][side]["revisions"]
            self.assertEqual((mark["start"], mark["end"], mark["hidden_range"]), (1, 1, [start, start + 1]))

    def test_preserved_previous_properties_even_if_final_bold_matches(self):
        def sample(bold, session):
            props = (_flag(0x0835, bold) + struct.pack("<HI", 0x6816, session)
                     + _flag(0x2A83) + _flag(0x0835) + _change(0xCA89))
            return document("Note\r", chars=[(4, props)])

        change, = compare(sample(0, 0), sample(1, 0))
        self.assertEqual(change["kind"], "revision.change")

        def history(side):
            wall, = [mark for mark in change["evidence"][side]["revisions"] if "history_sha256" in mark]
            return wall["history_sha256"]

        self.assertNotEqual(history("left"), history("right"))
        self.assertFalse(compare(sample(0, 0), sample(0, 1)))

    def test_section_history_and_author_are_kept(self):
        def section(previous_width, author):
            return section_props([(0xB01F, struct.pack("<H", previous_width)), (0x3239, b"\1"),
                                  (0xB01F, struct.pack("<H", 12240)),
                                  (0xD243, struct.pack("<BHI", 1, author, 0))], 0)

        self.assertNotEqual(section(11900, 0), section(11901, 0))
        self.assertNotEqual(section(11900, 0), section(11900, 1))

    def test_align_unchanged_revision_after_prefix_but_detect_an_expanded_selection(self):
        def flagged(text, start, end):
            return document(text + "\r", chars=[(start, b""), (end, _flag(0x0801))])

        a = flagged("a123", 1, 2)
        self.assertEqual([d["kind"] for d in compare(a, flagged("ab123", 2, 3))], ["content.insert"])
        self.assertEqual([d["kind"] for d in compare(a, flagged("ab123", 1, 3))],
                         ["revision.change", "content.insert"])
        change, = compare(a, flagged("a123", 2, 3))
        self.assertEqual(change["kind"], "revision.change")


class VisibleLayoutSettingTest(unittest.TestCase):
    def test_empty_printed_line_uses_the_nonempty_paragraphs_mark(self):
        def hidden(size):
            return document("A\rB\r", chars=[(1, _flag(0x083c)), (2, struct.pack("<HH", 0x4A43, size))])

        a, b = hidden(20), hidden(80)
        change, = compare(a, b)
        self.assertEqual(change["kind"], "format.char")
        self.assertEqual(change["evidence"]["right"]["properties"], {"size_pt": 40})
        self.assertTrue(change["evidence"]["right"]["paragraph_mark"])

        for data, height in ((a, 90), (b, 120)):
            with pypdfium2.PdfDocument(_render(Document(data))) as pdf:
                page = pdf[0]
                text = page.get_textpage()
                self.assertEqual(text.get_text_bounded(), "B")
                self.assertAlmostEqual(page.get_height() - text.get_charbox(0)[1], height, places=1)

    def test_exact_line_baseline_change_in_document_settings(self):
        def exact(base):
            dop = bytearray(500)
            struct.pack_into("<I", dop, 84, base)
            return document("A\r", paras=[(2, bytes(2) + struct.pack("<HhH", 0x6412, -800, 0))], entries={31: dop})

        a, b = exact(0), exact(0x08000000)
        diff, = compare(a, b)
        self.assertEqual(diff["message"], "Document settings changed")
        self.assertEqual(diff["evidence"]["right"]["properties"], {"exact_line_ascent": True})
        self.assertEqual([render(Document(data))[0].runs[0][1] for data in (a, b)], [104, 80])

    def test_anchor_lock_is_distinct_from_geometry(self):
        original = textbox("Terms")
        old = struct.pack("<iiiiHI", 640, 964, 4536, 1843, 0x4054, 0)
        locked = struct.pack("<iiiiHI", 640, 964, 4536, 1843, 0xC054, 0)
        self.assertEqual(original.count(old), 1)
        change, = compare(original, original.replace(old, locked))
        self.assertEqual(change["kind"], "structure.object")
        self.assertTrue(change["evidence"]["right"]["objects"][0]["anchor_locked"])
