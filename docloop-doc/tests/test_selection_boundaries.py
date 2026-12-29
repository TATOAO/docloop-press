"""Word bookmarks and comment ranges at insertion and replacement boundaries."""

import struct
import unittest
from unittest.mock import patch

from legacydoc import save
from legacydoc.binary import positions
from legacydoc.cfb import replace_streams
from legacydoc.edits import apply_ops
from legacydoc.errors import Failure
from legacydoc.model import Document
from legacydoc.validation import validate_ops
from tests.fixtures import document
from tests.test_comments import _comment
from tests.test_edits import FIRST


def _cp(text):
    return len(text.encode("utf-16-le")) // 2


def _bookmarks(body, ranges, *, order=None, header=""):
    """Ranges use scalar offsets in the concatenated stories."""
    text = body + (header + "\r" if header else "")
    count = len(ranges)
    if order is None:
        order = sorted(range(count), key=lambda i: ranges[i][1])
    names = struct.pack("<3H", 0xFFFF, count, 0)
    records = b""
    for i in range(count):
        names += struct.pack("<H", 2) + f"B{i}".encode("utf-16-le")
        records += struct.pack("<HH", order.index(i), (i % 2) << 14)
    starts = [_cp(text[:a]) for a, _ in ranges]
    ends = [_cp(text[:ranges[i][1]]) for i in order]
    sentinel = _cp(text) + 1
    entries = {21: names, 22: struct.pack(f"<{count + 1}I", *starts, sentinel) + records,
               23: struct.pack(f"<{count + 1}I", *ends, sentinel)}
    if header:
        cps = [0] * 8 + [_cp(header) - 1] * 5 + [_cp(header) + 2]
        entries[11] = struct.pack("<14I", *cps)
    return document(body, entries=entries, stories={"headers": header})


def _insert(offset, value, target=FIRST):
    return {"op": "text.insert", "target": dict(target, offset=offset), "args": {"text": value}}


def _apply(source, *ops):
    params = {"ops": validate_ops(list(ops), True)}
    return Document(apply_ops(Document(source, editing=True), params)[1])


def _ranges(doc):
    return [(b.start, b.end) for b in doc.bookmarks] + [c.selection for c in doc.comments.values()]


def _selected(doc):
    return [doc.binary.text[a:b] for a, b in _ranges(doc)]


def _tamper(doc, number, offset, fmt, *values):
    b = doc.binary
    table = bytearray(b.table)
    struct.pack_into(fmt, table, b.directory[number][0] + offset, *values)
    return replace_streams(b.source, {b.info["table"]: table})


class SelectionBoundaryTests(unittest.TestCase):
    def test_new_leading_paragraph_is_outside_both_types_of_selection(self):
        op = {"op": "para.insert", "target": FIRST, "args": {"position": "before", "text": "新📌"}}
        for data in (_bookmarks("😀note.\r", [(0, 5)]), _comment(start=0)):
            doc = _apply(data, op)
            self.assertEqual(_ranges(doc), [(3, 8)])
            self.assertEqual(_selected(doc), ["😀note"])

    def test_after_paragraph_inserts_before_the_terminating_mark(self):
        # The first bookmark stops just before the mark, the second includes it.
        # An Enter at the end of the visible text falls inside only the latter.
        data = _bookmarks("First\rSecond\r", [(0, 5), (0, 6), (6, 12)])
        op = {"op": "para.insert", "target": FIRST, "args": {"position": "after", "text": "New📌"}}
        doc = _apply(data, op)
        self.assertEqual(doc.binary.text, "First\rNew📌\rSecond\r")
        self.assertEqual(_selected(doc), ["First", "First\rNew📌\r", "Second"])

    def test_insertions_at_either_edge_stay_outside_and_interior_text_is_included(self):
        for data in (_bookmarks("😀note.\r", [(1, 5)]), _comment()):
            for offset, expected in ((1, "note"), (3, "no📌xte"), (5, "note")):
                with self.subTest(offset=offset):
                    doc = _apply(data, _insert(offset, "📌x"))
                    self.assertEqual(_selected(doc), [expected])
                    if doc.comments:
                        self.assertEqual(next(iter(doc.comments.values())).reference, 7)

    def test_replacements_beginning_at_a_selection_still_belong_to_it(self):
        for data in (_bookmarks("😀note.\r", [(1, 5)]), _comment()):
            for replacement in ("📝", "Expanded 📌"):
                op = {"op": "text.replace", "target": {"find": "note"}, "args": {"text": replacement}}
                doc = _apply(data, op)
                self.assertEqual(_selected(doc), [replacement])
                self.assertEqual(_ranges(doc), [(1, 1 + len(replacement))])

    def test_adjacent_replacements_share_an_end_and_a_start(self):
        data = _bookmarks("abab\r", [(0, 2), (1, 3), (2, 4)])
        op = {"op": "text.replace_all", "args": {"find": "ab", "replace": "📝more"}}
        doc = _apply(data, op)
        self.assertEqual(_ranges(doc), [(0, 5), (1, 6), (5, 10)])
        self.assertEqual(_selected(doc), ["📝more", "more📝", "📝more"])

    def test_shared_comment_start_with_reverse_tag_and_end_order(self):
        refs = struct.pack("<3I", 5, 7, 10)
        tags = struct.pack("<3H", 0xFFFF, 2, 10)
        for tag in (527, 528):
            refs += struct.pack("<H18sH4xI", 1, b"A\0", 0, tag)
        for tag in (528, 527):
            tags += struct.pack("<2H2I", 0, 0x100, tag, 0xFFFFFFFF)
        source = document("a😀bc\x05d\x05\r", stories={"comments": "\x05one\r\x05two\r\r"}, entries={
            4: refs, 5: struct.pack("<4I", 0, 5, 10, 11), 36: struct.pack("<H", 1) + b"A\0",
            37: tags, 42: struct.pack("<3I4H", 1, 1, 10, 1, 0, 0, 0),
            43: struct.pack("<3I", 5, 7, 10),
        })
        op = _insert(1, "📝")
        doc = _apply(source, op)
        self.assertEqual(_ranges(doc), [(2, 5), (2, 7)])
        self.assertEqual(_selected(doc), ["😀bc", "😀bc\x05d"])
        # Swap the two reference tags without touching either bookmark.
        bad = _tamper(doc, 4, 12 + 26, "<I26sI", 528, refs[42:68], 527)
        with patch.object(save, "rewrite", return_value=(bad, "test")), \
                self.assertRaisesRegex(Failure, "comment tags"):
            _apply(source, op)

    def test_ordered_points_shared_starts_nested_and_disjoint_ranges(self):
        ranges = [(0, 2), (0, 5), (2, 2), (2, 3), (2, 5), (2, 2), (3, 5)]
        data = _bookmarks("a😀bcd\r", ranges)
        doc = _apply(data, _insert(2, "📌x"))
        self.assertEqual(_selected(doc), ["a😀", "a😀📌xbcd", "", "b", "bcd", "", "cd"])
        self.assertEqual(_ranges(doc), [(0, 2), (0, 7), (2, 2), (4, 5), (4, 7), (4, 4), (5, 7)])
        self.assertEqual(positions(doc.binary.entry(22), 4), (0, 0, 3, 6, 6, 6, 7, 11))
        self.assertEqual(doc.binary.entry(22)[32:], Document(data).binary.entry(22)[32:])

    def test_incompatible_ties_are_refused_before_reordering_a_pair(self):
        # The point must follow the second start but precede the first end.
        data = _bookmarks("abcd\r", [(0, 2), (2, 4), (2, 2)], order=[2, 0, 1])
        with self.assertRaisesRegex(Failure, "reorder tied bookmark"):
            _apply(data, _insert(2, "📌"))

    def test_unrelated_point_and_a_collapsed_inner_bookmark_remain_paired(self):
        data = _bookmarks("a😀bcd\r", [(0, 0), (1, 4), (2, 3)])
        shrink = {"op": "text.replace", "target": {"find": "😀bc"}, "args": {"text": "📝"}}
        doc = _apply(data, shrink, _insert(0, "📌"), _insert(3, "after"))
        self.assertEqual(_ranges(doc), [(0, 0), (2, 3), (3, 3)])
        self.assertEqual(_selected(doc), ["", "📝", ""])

    def test_absolute_header_bookmark_follows_separate_body_and_header_insertions(self):
        data = _bookmarks("A\r", [(2, 6)], header="head\r\r\r")
        target = {"story": "word/header1.xml", "path": "/p[0]"}
        doc = _apply(data, _insert(0, "📝"), _insert(0, "before", target))
        self.assertEqual(_ranges(doc), [(9, 13)])
        self.assertEqual(_selected(doc), ["head"])

    def test_reopen_rejects_old_start_even_when_every_text_character_matches(self):
        for number, source in ((22, _bookmarks("😀note.\r", [(1, 5)])), (42, _comment())):
            op = _insert(1, "📌")
            bad = _tamper(_apply(source, op), number, 0, "<I", 2)
            with patch.object(save, "rewrite", return_value=(bad, "test")), \
                    self.assertRaisesRegex(Failure, "(bookmark|comment) range"):
                _apply(source, op)

    def test_reopen_rejects_swapped_indices_even_for_identical_end_positions(self):
        source = _bookmarks("abcd\r", [(0, 4), (1, 4)])
        op = _insert(0, "📌")
        doc = _apply(source, op)
        bad = _tamper(doc, 22, 12, "<H2xH", 1, 0)
        self.assertEqual(doc.bookmarks, Document(bad).bookmarks)
        with patch.object(save, "rewrite", return_value=(bad, "test")), \
                self.assertRaisesRegex(Failure, "bookmark pairing"):
            _apply(source, op)
