"""Native editor/1 calls on generated Word 97 images, independent of rendering."""

from __future__ import annotations

import hashlib
import json
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from legacydoc import save
from legacydoc.edits import apply_ops
from legacydoc.errors import Failure
from legacydoc.model import Document
from legacydoc.protocol import batch, envelope
from legacydoc.stories import BODY
from legacydoc.validation import validate_ops, validate_schema
from tests.fixtures import document, textbox

FIRST = {"story": BODY, "path": "/body/p[0]"}
SECOND = {"story": BODY, "path": "/body/p[1]"}
TABLE = {"story": BODY, "path": "/body/tbl[0]"}


def _fixture():
    """A body with two paragraphs, a two-cell table and a final paragraph."""
    text = "Draft: OLD and old, keep OLDest.\rNorthSouthEast\rPrice\x0718\x07\x07End.\r"
    regular = bytes(2)
    in_table = regular + struct.pack("<HB", 0x2416, 1)
    row = in_table + struct.pack("<HBHHBhhh", 0x2417, 1, 0xD608, 8, 2, 0, 2500, 6000)
    records = [regular, regular, in_table, in_table, row, regular]
    marks = [i + 1 for i, ch in enumerate(text) if ch in "\r\x07"]
    return document(text, chars=[(len(text), struct.pack("<HH", 0x4A43, 24))],
                    paras=list(zip(marks, records, strict=True)))


def _styles():
    def style(name, index, kind, char=b""):
        record = struct.pack("<HHH4xH", index, kind | (0 if index else 0xFFF0),
                             2 if kind == 1 else 1, len(name))
        record += (name + "\0").encode("utf-16-le")
        if kind == 1:
            record += struct.pack("<HH", 2, index)
        record += struct.pack("<H", len(char)) + char + bytes(len(char) % 2)
        return struct.pack("<H", len(record)) + record

    return (struct.pack("<HHH14x", 18, 3, 10) + style("Normal", 0, 1) +
            style("Heading", 1, 1, struct.pack("<HB", 0x0835, 1)) + style("Accent", 2, 2))


def _field(code="SEQ", kind=12):
    text = f"OLD \x13 {code} Item \x14OLD\x15 tail\r"
    positions = [text.index(ch) for ch in "\x13\x14\x15"]
    plc = struct.pack("<4I", *positions, len(text) + 1) + bytes([0x13, kind, 0x14, 0xFF, 0x15, 0x80])
    runs = []
    for i in positions:
        runs.extend(((i, b""), (i + 1, struct.pack("<HB", 0x0855, 1))))
    runs.append((len(text), b""))
    return document(text, chars=runs, entries={16: plc})


def _replace(find, text, **options):
    return {"op": "text.replace", "target": {"find": find, **options}, "args": {"text": text}}


def _price(value):
    return {"op": "table.cell_text", "target": TABLE, "expect": {"text": "18"},
            "args": {"row": 0, "col": 1, "text": value}}


def _apply(source, *ops, atomic=True, warnings=None, **params):
    doc = Document(source, editing=True)
    request = {"ops": validate_ops(list(ops), atomic), "atomic": atomic, **params}
    result, data, method = apply_ops(doc, request, warnings=warnings)
    validate_schema("edit.schema.json#/$defs/ApplyResult", result)
    return Document(data), result["results"], method


def _characters(paragraph):
    return [s.char for s in paragraph.spans for _ in range(s.start, s.end)]


class EditBatchTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.original = _fixture()
        self.source = self.root / "draft.doc"
        self.source.write_bytes(self.original)

    def request(self, name, method, source, *, exit_code=0, **params):
        out = self.root / name
        params["document"] = {"path": source.relative_to(self.root).as_posix(),
                              "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
        path = self.root / "request.json"
        path.write_text(json.dumps(envelope(method, params)), encoding="utf-8")
        code, response = batch(path, out)
        self.assertEqual(code, exit_code, response["error"])
        self.assertEqual(json.loads((out / "response.json").read_bytes()), response)
        validate_schema("common.schema.json#/$defs/Response", response)
        self.assertEqual(self.source.read_bytes(), self.original)
        return out, response

    def test_catalog_sequence_reopened_in_a_fresh_job(self):
        ops = [
            {"op": "text.insert", "target": dict(FIRST, offset=0), "args": {"text": "订单🚀 "}},
            _replace("Draft", "Invoice"),
            {"op": "text.delete", "target": {"find": ", keep"}},
            {"op": "text.replace_all", "args": {"find": "OLD", "replace": "PAID",
                                                "match_case": False, "whole_word": True}},
            {"op": "char.set", "target": {"find": "订单🚀 Invoice"},
             "args": {"bold": True, "color": "193DAB", "size_pt": 14}},
            {"op": "para.set", "target": {"find": "订单"},
             "args": {"alignment": "center", "space_after_pt": 6}},
            {"op": "break.insert", "target": dict(SECOND, offset=5), "args": {"kind": "line"}},
            {"op": "para.split", "target": dict(SECOND, offset=11)},
            {"op": "para.insert", "target": FIRST, "args": {"position": "before", "text": "Title"}},
            _price("人民币128.90"),
        ]
        out, response = self.request("sequence", "apply", self.source, ops=ops, output="result.doc")
        self.assertEqual(response["status"], "ok")
        self.assertIn("+", response["provenance"]["x-docloop-doc.save_method"])
        results = response["result"]["results"]
        self.assertEqual([r["status"] for r in results], ["ok"] * len(ops))
        self.assertEqual(results[1]["resolved"], dict(FIRST, start=4, end=9))
        self.assertEqual(results[7]["after"]["path"], "/body/p[2]")
        self.assertEqual(results[-1]["resolved"]["path"], "/body/tbl[0]/tr[0]/tc[1]/p[0]")
        saved = out / "result.doc"
        checksum = hashlib.sha256(saved.read_bytes()).hexdigest()
        self.assertEqual(response["result"]["output"], {"path": saved.name, "sha256": checksum})
        _, reopened = self.request("reopen", "inspect", saved, detail="format")
        blocks = reopened["result"]["stories"][0]["blocks"]
        self.assertEqual([b.get("text") for b in blocks],
                         ["Title", "订单🚀 Invoice: PAID and PAID OLDest.", "North\vSouth",
                          "East", None, "End."])
        self.assertEqual([b["text"] for b in blocks[4]["children"]], ["Price", "人民币128.90"])
        invoice = blocks[1]
        self.assertEqual(invoice["para"]["alignment"], "center")
        self.assertEqual(invoice["para"]["space_after_pt"], 6)
        chars = [r["char"] for r in invoice["runs"] for _ in range(r["start"], r["end"])]
        self.assertEqual(len(chars), len(invoice["text"]))
        for i, char in enumerate(chars):
            self.assertEqual(char["bold"], i < 11)
            self.assertEqual(char["size_pt"], 14 if i < 11 else 12)
            self.assertEqual(char["color"], "193DAB" if i < 11 else "auto")

    def test_expectation_failure_is_atomic_unless_explicitly_skipped(self):
        ops = [_replace("Draft", "Final"), {**_replace("Final", "WRONG"), "expect": {"text": "Draft"}},
               _price("19")]
        out, failed = self.request("atomic", "apply", self.source, exit_code=3,
                                   ops=ops, output="result.doc")
        self.assertEqual(failed["error"]["code"], "expectation_failed")
        self.assertEqual(failed["error"]["op_index"], 1)
        self.assertEqual(list(out.iterdir()), [out / "response.json"])
        out, partial = self.request("partial", "apply", self.source, atomic=False,
                                    ops=ops, output="result.doc")
        self.assertEqual(partial["status"], "partial")
        results = partial["result"]["results"]
        self.assertEqual([r["status"] for r in results], ["ok", "skipped", "ok"])
        self.assertEqual(results[1]["error"], failed["error"])
        saved = (out / "result.doc").read_bytes()
        changes = [(a, b) for a, b in zip(self.original, saved, strict=True) if a != b]
        self.assertEqual(changes, list(zip(b"Draft8", b"Final9", strict=True)))

    def test_dry_run_resolves_later_selectors_without_saving(self):
        ops = [_replace("Draft", "Longer final"), {"op": "text.delete", "target": {"find": "Longer final"}}]
        out, response = self.request("dry", "apply", self.source, ops=ops,
                                     output="result.doc", dry_run=True)
        self.assertEqual(response["status"], "ok")
        self.assertEqual(response["result"]["results"][1]["after"], dict(FIRST, start=0, end=0))
        self.assertIsNone(response["result"]["output"])
        self.assertFalse((out / "result.doc").exists())

    def test_partial_mode_does_not_publish_a_document_with_a_missing_field_table(self):
        bad = self.root / "missing-field-table.doc"
        image = document("Draft \x13 SEQ Item \x14OLD\x15\r")
        bad.write_bytes(image)
        out, failed = self.request("malformed", "apply", bad, output="result.doc", atomic=False,
                                   ops=[_replace("Draft", "Longer draft")], exit_code=2)
        self.assertEqual(failed["error"]["code"], "invalid_input")
        self.assertEqual(list(out.iterdir()), [out / "response.json"])
        self.assertEqual(bad.read_bytes(), image)


class SelectionTest(unittest.TestCase):
    def test_adjacent_matches_can_delete_every_character(self):
        source = document("ababab\r")
        op = {"op": "text.replace_all", "args": {"find": "ab", "replace": ""}}
        saved, _, _ = _apply(source, op)
        self.assertEqual(saved.binary.text, "\r")
        self.assertFalse(next(saved.paragraphs()).spans)

    def test_text_box_path_follows_new_host_and_bulk_changes_follow_raw_positions(self):
        source = textbox("Amount 10")
        box = {"story": BODY, "path": "/body/p[1]/txbx[0]/p[0]"}
        ops = [
            {"op": "para.insert", "target": FIRST, "args": {"position": "before", "text": "Title"}},
            _replace("Amount", "Box", within=box),
            {"op": "text.replace_all", "args": {"find": "10", "replace": "100🚀"}},
        ]
        saved, results, _ = _apply(source, *ops)
        self.assertEqual(results[1]["resolved"], dict(box, start=0, end=6))
        self.assertEqual([p.text for p in saved.paragraphs()], ["Title", "\ufffcAmount 100🚀", "Box 100🚀"])
        shape = list(saved.paragraphs())[1].shapes[0]
        self.assertEqual(shape.anchor, len("Title\r"))

    def test_notes_and_comments_keep_their_local_paths_when_main_story_grows(self):
        stories = {"footnotes": "\x02Foot\r\r", "endnotes": "\x02End\r\r", "comments": "\x05Note\r\r"}
        source = document("A\x02B\x02C\x05D\r", stories=stories, entries={
            2: struct.pack("<IIH", 1, 8, 1), 3: struct.pack("<III", 0, 6, 7),
            46: struct.pack("<IIH", 3, 8, 1), 47: struct.pack("<III", 0, 5, 6),
            4: struct.pack("<II30x", 5, 8), 5: struct.pack("<III", 0, 6, 7),
        })
        ops = [_replace("A", "文🚀")]
        for name, old in (("footnotes", "Foot"), ("comments", "Note"), ("endnotes", "End")):
            part = {"story": f"word/{name}.xml#1", "path": "/p[0]"}
            ops.append(_replace(old, old + " note 🚀", within=part))
        saved, _, _ = _apply(source, *ops)
        self.assertEqual(saved.notes, {2: "word/footnotes.xml#1", 4: "word/endnotes.xml#1"})
        self.assertEqual([p.text for p in saved.paragraphs()], [
            "文🚀\x02B\x02C\x05D", "\x02Foot note 🚀", "\x02End note 🚀", "\x05Note note 🚀",
        ])

    def test_paragraph_insertion_preserves_leading_and_trailing_invisible_fields(self):
        text = "\x13 REF a \x15Visible\x13 REF b \x15\r"
        positions = [i for i, ch in enumerate(text) if ch in "\x13\x15"]
        plc = struct.pack("<5I", *positions, len(text) + 1) + b"\x13\x03\x15\0" * 2
        source = document(text, entries={16: plc})
        ops = [
            {"op": "para.insert", "target": FIRST, "args": {"position": "before", "text": "Top"}},
            {"op": "para.insert", "target": SECOND, "args": {"position": "after", "text": "Bottom"}},
        ]
        saved, _, _ = _apply(source, *ops)
        self.assertEqual(saved.binary.text, "Top\r" + text + "Bottom\r")
        self.assertEqual([len(p.fields) for p in saved.paragraphs()], [0, 2, 0])

    def test_literal_find_within_and_canonical_supplementary_offsets(self):
        source = document("🚀[X]. [X].\r[X].\r")
        scope = {"start": dict(FIRST, offset=2), "end": dict(SECOND, offset=2)}
        op = _replace("[X].", "订购", within=scope, view="original")
        saved, results, _ = _apply(source, op, _replace("[X].", "end", occurrence=2))
        self.assertEqual(results[0]["resolved"], dict(FIRST, start=6, end=10))
        self.assertEqual(results[0]["after"], dict(FIRST, start=6, end=8))
        self.assertEqual(saved.binary.text, "🚀[X]. 订购\rend\r")

    def test_hyphen_aliases_soft_breaks_and_explicit_literal_precedence(self):
        typed = "North\u2011South\u00adEast\r\nWest"
        canonical = "North\x1eSouth\x1fEast\vWest"
        saved, _, _ = _apply(document("start\r"), _replace("start", typed))
        self.assertEqual(saved.binary.text, canonical + "\r")
        ops = [{**_replace(typed, canonical + "!"), "expect": {"text": typed}},
               {"op": "text.replace_all", "args": {"find": typed, "replace": "Directions"},
                "expect": {"text": canonical}}]
        saved, results, _ = _apply(saved.binary.source, *ops)
        self.assertEqual(results[0]["resolved"], dict(FIRST, start=0, end=len(canonical)))
        self.assertEqual(saved.binary.text, "Directions!\r")
        saved, _, _ = _apply(document("A\x1eB A\u2011B\r"), _replace("A\u2011B", "phrase"))
        self.assertEqual(saved.binary.text, "A\x1eB phrase\r")

    def test_replace_all_is_one_snapshot_confined_to_body(self):
        positions = [0] * 8 + [5] * 5 + [7]
        source = document("OLD OLD OLDest old\r", stories={"headers": "OLD\r\r\r"},
                          entries={11: struct.pack("<14I", *positions)})
        op = {"op": "text.replace_all", "args": {"find": "OLD", "replace": "NEW OLD 🚀",
                                                "match_case": False, "whole_word": True}}
        header = {"story": "word/header1.xml"}
        saved, results, _ = _apply(source, op, _replace("OLD", "head", within=header))
        self.assertIsNone(results[0]["after"])
        self.assertEqual(results[1]["resolved"], dict(header, path="/p[0]", start=0, end=3))
        self.assertEqual([p.text for p in saved.paragraphs()],
                         ["NEW OLD 🚀 NEW OLD 🚀 OLDest NEW OLD 🚀", "head"])

    def test_ambiguity_bad_anchors_and_unsupported_ops_are_indexed(self):
        source = document("keep keep\rnext\r")
        ops = [
            _replace("keep", "BAD"), _replace("keep", "BAD", occurrence=3),
            {"op": "text.delete", "target": dict(FIRST, start=4, end=1)},
            {"op": "text.delete", "target": {"start": dict(FIRST, offset=0), "end": dict(SECOND, offset=1)}},
            {"op": "text.insert", "target": dict(FIRST, offset=99), "args": {"text": "BAD"}},
            {"op": "para.insert", "target": FIRST, "args": {"position": "before", "style": "Unknown"}},
            {"op": "break.insert", "target": dict(FIRST, offset=1), "args": {"kind": "section_next"}},
            {**_replace("next", "BAD"), "expect": {"pid": "1A2B3C4D"}},
            {**_replace("next", "BAD"), "expect": {"style": "Absent"}},
        ]
        saved, results, method = _apply(source, *ops, atomic=False)
        self.assertEqual(method, "unchanged")
        self.assertEqual(saved.binary.source, source)
        self.assertEqual([r["error"]["op_index"] for r in results], list(range(len(ops))))
        self.assertEqual([r["error"]["code"] for r in results],
                         ["ambiguous_target", "target_not_found", "invalid_request", "unsupported_op",
                          "target_not_found", "target_not_found", "unsupported_op",
                          "expectation_failed", "expectation_failed"])

    def test_manual_breaks_and_paragraph_insert_after(self):
        ops = [{"op": "break.insert", "target": dict(FIRST, offset=i), "args": {"kind": kind}}
               for i, kind in enumerate(("column", "line", "page"), 1)]
        ops.append({"op": "para.insert", "target": FIRST,
                    "args": {"position": "after", "text": "Middle"}})
        saved, results, _ = _apply(document("AB\rLast\r"), *ops)
        self.assertEqual([p.text for p in saved.paragraphs()], ["A\x0e\v\fB", "Middle", "Last"])
        self.assertEqual(results[-1]["after"], SECOND)
        self.assertEqual(results[-1]["resolved"], FIRST)


class FormattingTest(unittest.TestCase):
    def test_replacement_tail_inherits_unprojected_character_properties(self):
        hint = struct.pack("<HB", 0x286F, 1)
        source = document("123\r", chars=[(3, hint)])
        op = _replace("123", "extended")
        saved, _, _ = _apply(source, op)
        self.assertEqual(saved.binary.chars.at(7).raw, hint)
        missing_tail = document("extended\r", chars=[(3, hint)])
        self.assertEqual(Document(missing_tail).inspect("format"), saved.inspect("format"))
        with patch.object(save, "rewrite", return_value=(missing_tail, "test")), self.assertRaises(Failure):
            _apply(source, op)

    def test_disclose_mixed_script_hints_only_when_they_are_replaced(self):
        hint = struct.pack("<HB", 0x286F, 1)
        source = document("1234\r", chars=[(2, b""), (3, hint)])
        messages = []
        fixed, _, method = _apply(source, _replace("1234", "5678"), warnings=messages)
        self.assertEqual(method, "native_patch")
        self.assertEqual(fixed.binary.chars.at(2).raw, hint)
        self.assertFalse(messages)
        saved, _, _ = _apply(source, _replace("1234", "longer"), warnings=messages)
        self.assertEqual(saved.binary.text, "longer\r")
        self.assertEqual(saved.binary.chars.at(2).raw, hint)
        self.assertFalse(messages)
        restored, _, _ = _apply(saved.binary.source, _replace("longer", "1234"), warnings=messages)
        self.assertEqual(restored.binary.chars.at(2).raw, hint)
        self.assertFalse(messages)
        dropped = document("longer\r")
        with patch.object(save, "rewrite", return_value=(dropped, "test")), self.assertRaises(Failure):
            _apply(source, _replace("1234", "longer"), warnings=messages)
        self.assertFalse(messages)
        _apply(source, _replace("1234", "12"), warnings=messages)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["code"], "x-docloop-doc.replacement_format")
        self.assertEqual(messages[0]["details"], {"op_index": 0, "properties": ["sprmCIdctHint"]})

        metadata = document("1234\r", chars=[(2, struct.pack("<HI", 0x6816, 4321))])
        messages.clear()
        _apply(metadata, _replace("1234", "longer"), warnings=messages)
        self.assertFalse(messages)

    def test_mixed_format_warning_counts_matches_without_leaking_failed_steps(self):
        bold = struct.pack("<HB", 0x0835, 1)
        source = document("ab ab\r", chars=[(1, bold), (3, b""), (4, bold)])
        op = {"op": "text.replace_all", "args": {"find": "ab", "replace": "new"}}
        missing = _replace("missing", "wrong")
        messages = []
        with self.assertRaises(Failure):
            _apply(source, op, missing, warnings=messages)
        self.assertFalse(messages)
        _apply(source, missing, op, atomic=False, warnings=messages)
        warning, = messages
        self.assertEqual(warning["count"], 2)
        self.assertEqual(warning["first_anchor"], dict(FIRST, offset=0))
        self.assertEqual(warning["details"], {"op_index": 1, "properties": ["bold"]})

    def test_formatting_companions_survive_even_if_primary_values_already_match(self):
        # Bold for complex scripts and automatic before-paragraph spacing are
        # separate binary controls, independent of Latin bold and point values.
        source = document("A\r", chars=[(1, struct.pack("<HB", 0x085C, 1))],
                          paras=[(2, bytes(2) + struct.pack("<HB", 0x245B, 1))])
        char = {"op": "char.set", "target": {"find": "A"}, "args": {"bold": False}}
        para = {"op": "para.set", "target": {"find": "A"}, "args": {"space_before_pt": 0}}
        saved, _, _ = _apply(source, char)
        self.assertEqual(dict(saved.formats.direct_char(saved.binary.chars.at(0)))[0x085C], b"\0")
        saved, _, _ = _apply(source, para)
        self.assertEqual(dict(next(saved.paragraphs()).props)[0x245B], b"\0")
        for op in (char, para):
            with patch.object(save, "rewrite", return_value=(source, "test")), self.assertRaises(Failure):
                _apply(source, op)

    def test_character_catalog_round_trip_and_preserve_surrounding_styles(self):
        args = {
            "font": "Example Latin", "font_east_asia": "示例", "size_pt": 12.5,
            "bold": True, "italic": True, "underline": "wave", "color": "aa8F3c",
            "highlight": "darkYellow", "strike": False, "double_strike": True,
            "all_caps": False, "small_caps": True, "superscript": True, "subscript": False,
            "hidden": True, "spacing_pt": -0.2, "scale_percent": 140, "position_pt": 1.5,
        }
        source = document("A定🚀B\r")
        original = _characters(next(Document(source).paragraphs()))
        op = {"op": "char.set", "target": {"find": "定🚀"}, "args": args}
        saved, _, _ = _apply(source, op)
        chars = _characters(next(saved.paragraphs()))
        self.assertEqual([chars[0], chars[-1]], [original[0], original[-1]])
        for char in chars[1:-1]:
            self.assertEqual({k: char[k] for k in args}, {**args, "color": "AA8F3C"})

    def test_paragraph_catalog_multi_paragraph_target_and_length_rounding(self):
        target = {"start": dict(FIRST, offset=1), "end": dict(SECOND, offset=2)}
        args = {
            "alignment": "distribute", "indent_left_pt": 18.03, "indent_right_pt": 8,
            "indent_first_line_pt": -9, "space_before_pt": 2, "space_after_pt": 3,
            "line_spacing": {"rule": "multiple", "value": 1.25}, "keep_with_next": True,
            "keep_lines_together": True, "page_break_before": True, "widow_control": False,
            "outline_level": 4, "snap_to_grid": False,
        }
        source = document("one\rtwo\rthree\r")
        op = {"op": "para.set", "target": target, "args": args}
        saved, results, _ = _apply(source, op)
        self.assertEqual(results[0]["resolved"], target)
        first, second, third = saved.paragraphs()
        self.assertEqual(first.para, second.para)
        self.assertEqual({k: first.para[k] for k in args}, {**args, "indent_left_pt": 18.05})
        self.assertEqual(third.para, next(Document(source).paragraphs()).para)

    def test_explicit_inserted_style_survives_a_later_shift(self):
        source = document("one\rtwo\r", entries={1: _styles()})
        ops = [
            {"op": "para.insert", "target": FIRST,
             "args": {"position": "after", "text": "Chapter", "style": "Heading"}},
            {"op": "para.insert", "target": FIRST, "args": {"position": "before", "text": "Preface"}},
            {**_replace("Chapter", "Chapter One"), "expect": {"style": "Heading"}},
        ]
        saved, _, _ = _apply(source, *ops)
        paragraphs = list(saved.paragraphs())
        self.assertEqual([p.style for p in paragraphs], ["Normal", "Normal", "Heading", "Normal"])
        self.assertEqual(paragraphs[2].text, "Chapter One")
        self.assertTrue(paragraphs[2].spans[0].char["bold"])
        with self.assertRaises(Failure) as caught:
            _apply(source, {"op": "para.insert", "target": FIRST,
                            "args": {"position": "after", "style": "Accent"}})
        self.assertEqual(caught.exception.code, "target_not_found")

    def test_first_replaced_character_controls_new_text_across_runs(self):
        source = document("abcde\r", chars=[(1, b""), (3, struct.pack("<HB", 0x0835, 1)),
                                            (4, struct.pack("<HB", 0x0836, 1))])
        for value in ("123", "longer提案", "🚀"):
            with self.subTest(value=value):
                saved, _, _ = _apply(source, _replace("bcd", value))
                chars = _characters(next(saved.paragraphs()))
                self.assertEqual([c["bold"] for c in chars], [False] + [True] * len(value) + [False])
                self.assertFalse(any(c["italic"] for c in chars))

    def test_exclusive_pairs_can_be_cleared_selectively_across_runs(self):
        source = document("ab\r")
        ops = [
            {"op": "char.set", "target": {"find": "a"},
             "args": {"superscript": True, "small_caps": True, "strike": True}},
            {"op": "char.set", "target": {"find": "b"},
             "args": {"subscript": True, "all_caps": True, "double_strike": True}},
            {"op": "char.set", "target": {"find": "ab"},
             "args": {"superscript": False, "small_caps": False, "strike": False}},
        ]
        saved, _, _ = _apply(source, *ops)
        a, b = _characters(next(saved.paragraphs()))
        for key in ("superscript", "small_caps", "strike"):
            self.assertFalse(a[key] or b[key])
        for key in ("subscript", "all_caps", "double_strike"):
            self.assertFalse(a[key])
            self.assertTrue(b[key])

    def test_decline_unrepresentable_and_conflicting_values(self):
        source = document("a\r")
        for args in ({"font": " "}, {"font_east_asia": "🚀" * 16}, {"size_pt": 12.2},
                     {"superscript": True, "subscript": True}, {"position_pt": 1584.5},
                     {"spacing_pt": 10**400}):
            with self.subTest(args=args), self.assertRaises(Failure):
                _apply(source, {"op": "char.set", "target": {"find": "a"}, "args": args})
        for args in ({"space_before_pt": 1585}, {"line_spacing": {"rule": "multiple"}},
                     {"line_spacing": {"rule": "exact", "value": 0}}):
            with self.subTest(args=args), self.assertRaises(Failure):
                _apply(source, {"op": "para.set", "target": {"find": "a"}, "args": args})


class IntegrityTest(unittest.TestCase):
    def test_appending_after_a_bold_word_preserves_the_original_distinct_mark(self):
        from tests.test_model import compare

        bold = struct.pack("<HB", 0x0835, 1)
        mark = struct.pack("<HI", 0x6816, 99)
        original = document("Bold\r", chars=[(4, bold), (5, mark)])
        for op in (
            {"op": "para.insert", "target": FIRST, "args": {"position": "after", "text": "Title😀"}},
            {"op": "para.insert", "target": FIRST, "args": {"position": "after"}},
            {"op": "para.split", "target": dict(FIRST, offset=4)},
        ):
            with self.subTest(operation=op):
                saved, _, _ = _apply(original, op)
                first, second = saved.paragraphs()
                self.assertEqual(saved.binary.chars.at(first.end).raw, mark)
                self.assertFalse(first.mark_char["bold"])
                self.assertTrue(first.spans[-1].char["bold"])
                if second.text:
                    self.assertTrue(second.spans[0].char["bold"])
                self.assertEqual([d["kind"] for d in compare(original, saved.binary.source)], ["content.insert"])

    def test_append_rejects_lost_properties_only_on_the_original_mark(self):
        bold = struct.pack("<HB", 0x0835, 1)
        mark = struct.pack("<HI", 0x6816, 99)
        original = document("Bold\r", chars=[(4, bold), (5, mark)])
        op = {"op": "para.insert", "target": FIRST, "args": {"position": "after", "text": "Title"}}
        for wrong in (bold, b""):
            tampered = document("Bold\rTitle\r", chars=[(4, bold), (5, wrong), (10, bold), (11, mark)])
            with (self.subTest(wrong=wrong), patch.object(save, "rewrite", return_value=(tampered, "test")),
                  self.assertRaisesRegex(Failure, "inserted paragraph mark|replacement character properties")):
                _apply(original, op)

    def test_split_preserves_unprojected_properties_on_both_paragraph_marks(self):
        hint = struct.pack("<HB", 0x286F, 1)
        metadata = bytes(2) + struct.pack("<HI", 0x6465, 1)
        source = document("ab\r", chars=[(1, hint)], paras=[(3, metadata)])
        op = {"op": "para.split", "target": dict(FIRST, offset=1)}
        saved, _, _ = _apply(source, op)
        self.assertEqual(saved.binary.chars.at(1).raw, hint)
        self.assertEqual(saved.binary.paras.at(1).raw, metadata)
        for lost in (document("a\rb\r", chars=[(1, hint)], paras=[(4, metadata)]),
                     document("a\rb\r", chars=[(2, hint)], paras=[(2, bytes(2)), (4, metadata)])):
            self.assertEqual(saved.inspect("format"), Document(lost).inspect("format"))
            with patch.object(save, "rewrite", return_value=(lost, "test")), self.assertRaises(Failure):
                _apply(source, op)

    def test_explicit_formatting_cannot_clear_unrelated_direct_properties(self):
        plain = document("x\r")
        targets = [
            (document("x\r", chars=[(1, struct.pack("<HB", 0x286F, 1))]),
             "char.set", {"bold": True}),
            (document("x\r", paras=[(2, bytes(2) + struct.pack("<HI", 0x6465, 1))]),
             "para.set", {"alignment": "center"}),
        ]
        for source, name, args in targets:
            with self.subTest(name=name):
                op = {"op": name, "target": {"find": "x"}, "args": args}
                saved, _, _ = _apply(source, op)
                stripped, _, _ = _apply(plain, op)
                self.assertEqual(saved.inspect("format"), stripped.inspect("format"))
                lost = stripped.binary.source
                with patch.object(save, "rewrite", return_value=(lost, "test")), self.assertRaises(Failure):
                    _apply(source, op)

    def test_format_revisions_are_protected_only_where_affected(self):
        source = document("OLD next\r", chars=[(3, b"\x89\xca\x03\x01\x00\x00")])
        saved, results, _ = _apply(source, _replace("OLD", "BAD"), _replace("next", "updated"),
                                   atomic=False)
        self.assertEqual([r["status"] for r in results], ["skipped", "ok"])
        self.assertEqual(saved.binary.text, "OLD updated\r")
        self.assertEqual(next(saved.paragraphs()).revisions, next(Document(source).paragraphs()).revisions)

    def test_preserve_unrecognized_character_and_paragraph_properties(self):
        source = document("old\rkeep\r")
        # Both changes are invisible to the effective formatting projection.
        changed = (
            document("new\rkeep\r", chars=[(4, b""), (8, struct.pack("<HI", 0x6815, 1234))]),
            document("new\rkeep\r", paras=[(4, bytes(2)), (9, bytes(2) + struct.pack("<HI", 0x6465, 1))]),
        )
        expected = Document(document("new\rkeep\r")).inspect("format")
        for candidate in changed:
            self.assertEqual(Document(candidate).inspect("format"), expected)
            with patch.object(save, "rewrite", return_value=(candidate, "test")), self.assertRaises(Failure):
                _apply(source, _replace("old", "new"))

    def test_reject_pending_edits_but_preserve_future_tracking(self):
        dop = bytearray(500)
        dop[5] |= 0x80
        source = document("OLD\r", entries={31: bytes(dop)})
        saved, _, _ = _apply(source, _replace("OLD", "长文本🚀"))
        self.assertEqual(saved.binary.text, "长文本🚀\r")
        self.assertTrue(saved.track_revisions)
        self.assertFalse(saved.has_text_revisions)
        with self.assertRaises(Failure) as caught:
            _apply(source, _replace("OLD", "new"), track={"author": "Test", "date": "2026-01-01T00:00:00Z"})
        self.assertEqual(caught.exception.code, "unsupported_op")
        for runs in ([(1, b"\x01\x08\x01")], [(3, b""), (4, b"\x00\x08\x01")]):
            with self.subTest(runs=runs), self.assertRaises(Failure) as caught:
                _apply(document("OLD\r", chars=runs), _replace("OLD", "new"))
            self.assertEqual(caught.exception.code, "unsupported_feature")

    def test_replace_all_cannot_partially_edit_an_immutable_field(self):
        source = _field()
        ops = [
            {"op": "text.replace_all", "args": {"find": "OLD", "replace": "BAD"}},
            _replace("OLD", "BAD", occurrence=2),
            _replace("OLD", "New value🚀", occurrence=1),
        ]
        saved, results, _ = _apply(source, *ops, atomic=False)
        self.assertEqual([r["status"] for r in results], ["skipped", "skipped", "ok"])
        self.assertEqual(saved.binary.text, "New value🚀 \x13 SEQ Item \x14OLD\x15 tail\r")
        self.assertEqual(next(saved.paragraphs()).fields[0].code, " SEQ Item ")
        positions = struct.unpack_from("<3I", saved.binary.entry(16))
        self.assertEqual(positions, tuple(saved.binary.coords.cp(saved.binary.text.index(ch))
                                          for ch in "\x13\x14\x15"))

    def test_failed_second_write_of_styled_insert_is_rolled_back_as_a_unit(self):
        source = document("OLD\r", entries={1: _styles()})
        original = save.rewrite

        def fail_style(*args, **kwargs):
            if "style_id" in (kwargs.get("para") or {}):
                raise Failure("unsupported_feature", "simulated style failure")
            return original(*args, **kwargs)

        insert = {"op": "para.insert", "target": FIRST,
                  "args": {"position": "before", "text": "New", "style": "Heading"}}
        with patch.object(save, "rewrite", side_effect=fail_style):
            saved, results, _ = _apply(source, insert, _replace("New", "BAD"),
                                       _replace("OLD", "ok"), atomic=False)
        self.assertEqual([r["status"] for r in results], ["skipped", "skipped", "ok"])
        self.assertEqual(saved.binary.text, "ok\r")

    def test_unchanged_or_cancelled_text_edits_return_original_bytes(self):
        source = document("abc\r")
        for ops in ([_replace("abc", "abc")], [_replace("abc", "longer🚀"), _replace("longer🚀", "abc")]):
            with self.subTest(ops=ops):
                saved, _, method = _apply(source, *ops)
                self.assertEqual(saved.binary.source, source)
                self.assertEqual(method, "unchanged")

    def test_discard_corrupt_or_unrelated_changes_on_fresh_read(self):
        source = document("old\rkeep\r")
        candidates = (
            b"broken", source, document("new\rlost\r"),
            document("new\rkeep\r", chars=[(4, b""), (8, struct.pack("<HB", 0x0835, 1))]),
            document("new\rkeep\r", paras=[(4, b""), (9, bytes(2) + struct.pack("<HB", 0x2407, 1))]),
        )
        for bad in candidates:
            with self.subTest(bad_size=len(bad)), patch.object(save, "rewrite", return_value=(bad, "test")):
                with self.assertRaises(Failure) as caught:
                    _apply(source, _replace("old", "new"))
                self.assertEqual(caught.exception.code, "unsupported_feature")
                self.assertEqual(caught.exception.op_index, 0)

    def test_field_code_drift_cannot_hide_behind_equal_visible_text(self):
        source = _field()
        for changed in (_field("ABC"), _field(kind=8)):
            saved, _ = save.rewrite(Document(changed), 0, 3, "NEW")
            with patch.object(save, "rewrite", return_value=(saved, "test")), self.assertRaises(Failure):
                _apply(source, _replace("OLD", "NEW", occurrence=1))
