"""Comment author, reference and range evidence through native edits."""

import struct
import unittest

from legacydoc.edits import apply_ops
from legacydoc.errors import Failure
from legacydoc.model import Document
from tests.fixtures import document
from tests.test_model import compare


def _comment(author="Reviewer", start=2, stop=6):
    # The leading emoji makes each Word CP differ from the DocText offset.
    body = "😀note\x05.\r"
    ref = struct.pack("<IIH18sH4xI", 6, 10, 1, b"R\0", 0, 527)
    tag = struct.pack("<HHHHHII", 0xFFFF, 1, 10, 0, 0x100, 527, 0xFFFFFFFF)
    owner = struct.pack("<H", len(author)) + author.encode("utf-16-le")
    return document(body, stories={"comments": "\x05text\r\r"}, entries={
        4: ref, 5: struct.pack("<III", 0, 6, 7), 36: owner, 37: tag,
        42: struct.pack("<III", start, 10, 0), 43: struct.pack("<II", stop, 10),
    })


def _edit(image, old, new):
    op = {"op": "text.replace", "target": {"find": old, "occurrence": 1},
          "args": {"text": new}, "expect": {"text": old}}
    return apply_ops(Document(image, editing=True), {"ops": [op]})[1]


class CommentTests(unittest.TestCase):
    def test_owner_and_initials_are_visible_even_if_text_is_identical(self):
        a, b = _comment(), _comment("Editor")
        doc = Document(a)
        body, note = doc.inspect()["stories"]
        self.assertEqual(note["blocks"][0]["x-docloop-doc.comment"], {"author": "Reviewer", "initials": "R"})
        anchors = body["blocks"][0]["x-docloop-doc.references"]
        self.assertEqual([(r["role"], r["offset"]) for r in anchors],
                         [("reference", 5), ("start", 1), ("end", 5)])
        change, = compare(a, b)
        self.assertEqual(change["kind"], "comment.change")
        self.assertEqual(change["evidence"]["right"]["comment"]["author"], "Editor")

    def test_selection_can_move_without_any_new_text(self):
        event, = compare(_comment(), _comment(start=3))
        self.assertEqual(event["kind"], "comment.change")
        self.assertEqual(event["evidence"]["right"]["references"][1]["offset"], 2)
        self.assertFalse(compare(_comment(), _comment()))

    def test_relative_offsets_survive_growth_and_comments_remain_editable(self):
        src = _comment()
        edited = _edit(src, "😀", "prefix")
        annotation = Document(edited).comments["word/comments.xml#1"]
        self.assertEqual((annotation.reference, annotation.selection), (10, (6, 10)))
        self.assertFalse([d for d in compare(src, edited) if d["kind"].startswith("comment.")])
        updated = _edit(edited, "text", "Reply")
        self.assertEqual(Document(updated).comments, Document(edited).comments)
        # The shared 'e' splits the edit into two independently aligned spans.
        changes = compare(edited, updated)
        self.assertEqual([(d["evidence"]["left"]["text"], d["evidence"]["right"]["text"])
                          for d in changes], [("t", "R"), ("xt", "ply")])
        for diff in changes:
            for side in ("left", "right"):
                self.assertEqual(diff["evidence"][side]["range"]["story"], "word/comments.xml#1")

    def test_malformed_or_collapsing_selection_rejected(self):
        for start, stop in ((1, 6), (3, 2), (3, 50)):
            with self.subTest(start=start, stop=stop), self.assertRaises(Failure):
                Document(_comment(start=start, stop=stop))
        with self.assertRaises(Failure):
            _edit(_comment(), "note", "")


def _two_comments():
    body, first, second = "A\x05 B\x05.\r", "\x05First😀\r", "\x05Last\r"
    # The first range uses 9 UTF-16 positions including both halves of the emoji.
    raw = body + first + second
    runs = []
    for i, char in enumerate(raw):
        if char == "\x05":
            runs.extend([(i, b""), (i + 1, struct.pack("<HB", 0x0855, 1))])
    refs = struct.pack("<III", 1, 4, 8) + struct.pack("<H18sH4xI", 1, b"R\0", 0, 0xFFFFFFFF) * 2
    return document(body, chars=runs, stories={"comments": first + second + "\r"},
                    entries={4: refs, 5: struct.pack("<4I", 0, 9, 15, 16), 36: b"\x01\x00R\x00"})


class CommentMarkerTest(unittest.TestCase):
    def test_preserve_initial_special_character_for_each_comment(self):
        doc = Document(_two_comments(), editing=True)
        for index in (1, 2):
            block = {"story": f"word/comments.xml#{index}", "path": "/p[0]"}
            before = {**block, "offset": 0}
            for op in (
                {"op": "text.insert", "target": before, "args": {"text": "Title"}},
                {"op": "para.insert", "target": block, "args": {"position": "before", "text": "Title"}},
                {"op": "para.split", "target": before},
                {"op": "break.insert", "target": before, "args": {"kind": "line"}},
            ):
                with self.subTest(index=index, op=op["op"]), self.assertRaises(Failure) as error:
                    apply_ops(doc, {"ops": [op]})
                self.assertEqual(error.exception.code, "unsupported_feature")
                self.assertIn("comment marker", str(error.exception))

    def test_edit_after_each_marker_preserves_both_starts_and_formatting(self):
        doc = Document(_two_comments(), editing=True)

        def insert(index, offset):
            target = {"story": f"word/comments.xml#{index}", "path": "/p[0]", "offset": offset}
            return {"op": "text.insert", "target": target, "args": {"text": "😀 "}}

        result, data, _ = apply_ops(doc, {"ops": [insert(1, 1), insert(2, 0), insert(2, 1)], "atomic": False})
        self.assertEqual([row["status"] for row in result["results"]], ["ok", "skipped", "ok"])
        saved = Document(data)
        self.assertEqual(saved.comments, doc.comments)
        self.assertEqual(struct.unpack("<4I", saved.binary.entry(5)), (0, 12, 21, 22))
        for index, text in enumerate(("First😀", "Last"), 1):
            p, = saved.stories[f"word/comments.xml#{index}"]
            self.assertEqual(p.text, "\x05😀 " + text)
            self.assertTrue(p.spans[0].char["special"])
            self.assertEqual(p.spans[0].end, 1)
