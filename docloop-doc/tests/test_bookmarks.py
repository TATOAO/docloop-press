"""Visually identical documents can refer to different portions of the text."""

import struct
import unittest
from unittest.mock import patch

from legacydoc import save
from legacydoc.edits import apply_ops
from legacydoc.errors import Failure
from legacydoc.model import Document
from tests.fixtures import document
from tests.test_model import compare


def bookmark_source(name="inner", start=3, *, last=4, target=0, flags=0):
    names = struct.pack("<3H", 0xFFFF, 2, 0)
    for label in ("outer", name):
        raw = label.encode("utf-16-le")
        names += struct.pack("<H", len(raw) // 2) + raw
    # CPs 1..5 enclose the emoji, b, and c. The first bookmark ends last.
    return document("a😀bcX\r", entries={
        21: names,
        22: struct.pack("<3I4H", 1, start, 8, 1, 0, target, flags),
        23: struct.pack("<3I", last, 5, 8),
    })


def _replace(data):
    op = {"op": "text.replace", "target": {"find": "a"}, "args": {"text": "Start"}}
    return apply_ops(Document(data, editing=True), {"ops": [op]})[1]


class BookmarkTests(unittest.TestCase):
    def test_named_bookmark_range_is_ordered_by_its_paired_end(self):
        data = bookmark_source()
        doc = Document(data)
        before = doc.inspect()["stories"][0]["blocks"][0]
        self.assertEqual([(x["name"], x["role"], x["offset"]) for x in before["x-docloop-doc.anchors"]],
                         [("outer", "start", 1), ("outer", "end", 4),
                          ("inner", "start", 2), ("inner", "end", 3)])
        for changed in (bookmark_source("other"), bookmark_source(start=1),
                        bookmark_source(last=5), bookmark_source(flags=0x8000)):
            diff, = compare(data, changed)
            self.assertEqual(diff["kind"], "structure.object")
            self.assertIn("anchors", diff["evidence"]["right"])
        self.assertFalse(compare(data, data))

    def test_prefix_growth_preserves_bookmark_locations_relative_to_the_original_text(self):
        data = bookmark_source()
        revised = _replace(data)
        doc = Document(revised)
        self.assertEqual([doc.binary.text[item.start:item.end] for item in doc.bookmarks], ["😀bc", "b"])
        self.assertFalse([d for d in compare(data, revised) if d["kind"] == "structure.object"])
        changed = _replace(bookmark_source(start=1))
        with patch.object(save, "rewrite", return_value=(changed, "test")), \
                self.assertRaisesRegex(Failure, "bookmark"):
            _replace(data)

    def test_reject_duplicate_ends_and_half_surrogate_boundaries(self):
        for data in (bookmark_source(target=1), bookmark_source(start=2), bookmark_source(last=1)):
            with self.assertRaises(Failure):
                Document(data)

    def test_note_references_differ_even_if_the_same_markers_and_stories_remain(self):
        def notes(foot, end):
            source = "x\x02y\x02z\r"
            story = "\x02N\r\r"
            return document(source, stories={"footnotes": story, "endnotes": story}, entries={
                2: struct.pack("<IIH", foot, 16, 1), 3: struct.pack("<III", 0, 3, 5),
                46: struct.pack("<IIH", end, 16, 1), 47: struct.pack("<III", 0, 3, 5),
            })

        old, new = notes(1, 3), notes(3, 1)
        event, = compare(old, new)
        self.assertEqual(event["kind"], "structure.object")
        for side, pos in (("left", 1), ("right", 3)):
            note = event["evidence"][side]["anchors"][0]
            self.assertEqual(note, {"kind": "note", "story": "word/footnotes.xml#1", "offset": pos})
