"""DocText projection and comparison at the binary Word boundaries."""

from __future__ import annotations

import struct
import unittest

from legacydoc.content import compare_content
from legacydoc.errors import Failure
from legacydoc.files import digest
from legacydoc.model import BODY, Document, scoped
from legacydoc.validation import validate_schema
from tests.fixtures import controls, document


def inspect(image, **kwargs):
    result = Document(image).inspect(**kwargs)
    validate_schema("edit.schema.json#/$defs/InspectResult", result)
    return result


def compare(left, right):
    report = compare_content(inspect(left, detail="format"), inspect(right, detail="format"),
                             digest(left), digest(right))
    validate_schema("diff.schema.json#/$defs/Report", report)
    return report["diffs"]


def _plc(*positions):
    return struct.pack(f"<{len(positions)}I", *positions)


def _sections(*cps):
    return _plc(*cps) + struct.pack("<HIHI", 0, 0xFFFFFFFF, 0, 0xFFFFFFFF) * (len(cps) - 1)


def _first(image, **kwargs):
    return inspect(image, **kwargs)["stories"][0]["blocks"][0]


def _span(kind):
    return struct.pack("<HB", kind, 1)


class RevisionTests(unittest.TestCase):
    def test_accepted_and_pending_are_distinct_even_with_identical_final_text(self):
        docs = controls()
        pending, accepted = docs["pending"], docs["accepted"]
        self.assertEqual(_first(pending, view="final")["text"], _first(accepted)["text"])
        self.assertEqual(_first(pending, view="original")["text"], _first(docs["original"])["text"])
        actual, = compare(pending, accepted)
        self.assertEqual(actual["kind"], "revision.delete")
        location = actual["evidence"]["left"]
        self.assertEqual(location["range"], {"story": BODY, "path": "/body/p[0]", "start": 9, "end": 10})
        self.assertEqual(location["text"], "0")
        self.assertEqual(location["revisions"][0]["author"], "Reviewer")
        inverse, = compare(accepted, pending)
        self.assertEqual(inverse["kind"], "revision.insert")
        self.assertFalse(compare(pending, pending))

    def test_canonical_ranges_and_projection_map_with_surrogate_pair_and_gap(self):
        old = _span(0x0800)
        new = _span(0x0801)
        data = document("A😀BxyC\r", chars=[(1, b""), (2, old), (3, old), (5, new)])
        canonical = _first(data)
        self.assertEqual(canonical["text"], "A😀BxyC")
        self.assertEqual([(m["type"], m["start"], m["end"]) for m in canonical["revisions"]],
                         [("del", 1, 3), ("ins", 3, 5)])
        final = _first(data, view="final", detail="format")
        self.assertEqual(final["text"], "AxyC")
        self.assertEqual(final["map"], [[0, 0, 1], [1, 3, 3]])
        self.assertEqual(final["runs"][-1]["end"], 6)
        original = _first(data, view="original")
        self.assertEqual(original["text"], "A😀BC")
        self.assertEqual(original["map"], [[0, 0, 3], [3, 5, 1]])

    def test_revision_author_date_and_paragraph_mark(self):
        def stamped(date):
            return document("A\rB\r", chars=[(1, b""), (2, _span(0x0800) + struct.pack("<HI", 0x6864, date))])
        first = _first(stamped(4))
        self.assertEqual(first["revisions"][0]["type"], "para_mark_del")
        self.assertEqual(first["revisions"][0]["end"], 1)
        self.assertTrue(Document(stamped(4)).has_text_revisions)
        diff, = compare(stamped(4), stamped(7))
        self.assertEqual(diff["kind"], "revision.change")

    def test_setting_and_inserted_text_are_independent(self):
        dop = bytearray(500)
        dop[5] |= 0x80
        a = document("Alpha\r", entries={31: dop})
        b = document("Alpha\r")
        self.assertTrue(Document(a).track_revisions)
        self.assertFalse(Document(a).has_text_revisions)
        diff, = compare(a, b)
        self.assertEqual(diff["kind"], "revision.change")
        self.assertEqual(diff["evidence"]["unit"], "settings")

    def test_format_mark_in_hidden_instruction_is_compared(self):
        text = "\x13 REF note \x14x\x15\r"
        old = document(text)
        mark = struct.pack("<HBBHI", 0xCA89, 7, 1, 0, 1523)
        new = document(text, chars=[(3, mark)])
        first = _first(new)
        self.assertEqual(first["text"], "x")
        self.assertEqual(first["revisions"][0]["start"], first["revisions"][0]["end"])
        diff, = compare(old, new)
        self.assertEqual(diff["kind"], "revision.insert")


class FieldTests(unittest.TestCase):
    def test_resultless_field_and_replacement_with_same_display(self):
        numbered = document("\x13 SEQ Heading \\h \x15Title\r")
        ordinary = document("Title\r")
        diff, = compare(numbered, ordinary)
        self.assertEqual(diff["kind"], "structure.object")
        field, = diff["evidence"]["left"]["fields"]
        self.assertEqual(field, {"instruction": " SEQ Heading \\h ", "offset": 0, "has_result": False})
        first = document("A\x13 REF label \x14same\x15!\r")
        second = document("A\x13 REF other \x14same\x15!\r")
        self.assertEqual(_first(first)["text"], _first(second)["text"])
        self.assertEqual([d["kind"] for d in compare(first, second)], ["structure.object"])

    def test_nested_fields_distinguish_instruction_from_result(self):
        image = document("A\x13 IF \x13 REF x\x141\x15 \x14Result \x13 REF y\x14Y\x15\x15Z\r")
        doc = Document(image)
        p, = doc.paragraphs()
        self.assertEqual(p.text, "AResult YZ")
        self.assertEqual([f.offset for f in p.fields], [1, 1, 8])
        self.assertEqual([f.nested for f in p.fields], [False, True, False])
        self.assertEqual(p.interval(0, 1), (0, 1))
        self.assertEqual(p.interval(9, 10), (p.end - 1, p.end))
        for a, b in ((1, 4), (8, 9), (0, 10), (3, 3)):
            with self.subTest(a=a, b=b), self.assertRaises(Failure):
                p.interval(a, b)

    def test_whole_paragraphs_in_field_are_read_only_including_blanks(self):
        image = document("lead\x13 TOC \x14one\r\rtwo\x15\rnormal\r")
        first, empty, last, outside = Document(image).paragraphs()
        self.assertEqual([first.text, empty.text, last.text, outside.text], ["leadone", "", "two", "normal"])
        for p in (first, empty, last):
            with self.assertRaises(Failure):
                p.interval(0, 0)
        self.assertEqual(outside.interval(0, 6), (outside.start, outside.end))

    def test_guard_against_editing_across_an_invisible_field(self):
        doc = Document(document("😀\x13 SEQ test \x15b\r"))
        p, = doc.paragraphs()
        self.assertEqual(p.text, "😀b")
        with self.assertRaises(Failure):
            p.interval(0, 2)
        self.assertEqual(p.interval(1, 2), (p.end - 1, p.end))
        self.assertEqual(p.interval(1, 1), (p.end - 1, p.end - 1))
        self.assertEqual(doc.binary.coords.cp(p.end), p.end + 1)

    def test_relative_movement_after_insertion_is_not_a_field_change(self):
        field = "\x13 SEQ item \x15"
        left, right = document("AB" + field + "CD\r"), document("A123B" + field + "CD\r")
        self.assertEqual([d["kind"] for d in compare(left, right)], ["content.insert"])
        moved = document("ABC" + field + "D\r")
        self.assertEqual([d["kind"] for d in compare(left, moved)], ["structure.object"])

    def test_reject_truncated_duplicate_and_deeply_nested_fields(self):
        for broken in ("\x13 DATE ", "\x14x", "\x15", "\x13test\x14x\x14y\x15", "\x13" * 33 + "\x15" * 33):
            with self.subTest(broken=broken), self.assertRaises(Failure):
                Document(document(broken + "\r"))


class StoryTests(unittest.TestCase):
    def test_textbox_has_a_host_path_and_an_independent_scope(self):
        docs = controls()
        a, b = docs["shape-100"], docs["shape-900"]
        diff, = compare(a, b)
        self.assertEqual(diff["kind"], "content.replace")
        path = "/body/p[0]/txbx[0]/p[0]"
        self.assertEqual(diff["evidence"]["left"]["range"],
                         {"story": BODY, "path": path, "start": 6, "end": 7})
        self.assertEqual(_first(a, scope={"story": BODY, "path": path})["text"], "Total 100")
        scope = {"story": BODY, "path": "/body/p[0]"}
        self.assertNotIn("children", _first(a, scope=scope))
        self.assertEqual(_first(a, scope={**scope, "path": path.rsplit("/", 1)[0]})["path"], path)
        self.assertFalse(compare(b, b))

    def test_header_guard_and_link_to_previous_section(self):
        header = "Header\r\r"
        body = "First\fSecond\r"
        positions = [0] * 8 + [len(header)] * 11 + [0x7FFFFFFF]
        image = document(body, stories={"headers": header + "\r"},
                         entries={11: _plc(*positions), 6: _sections(0, 6, len(body))})
        doc = Document(image)
        self.assertEqual(doc.section_starts, [0, 6])
        self.assertEqual(doc.sections[0]["headers"]["default"], "word/header1.xml")
        self.assertEqual(doc.sections[1]["headers"], doc.sections[0]["headers"])
        self.assertEqual([p.text for p in doc.paragraphs()], ["First", "Second", "Header"])
        data = inspect(image, scope={"story": "word/header1.xml"})
        self.assertEqual(data["stories"][0]["blocks"][0]["path"], "/p[0]")

    def test_notes_and_comments_use_local_ranges(self):
        extras = {"footnotes": "\x02Foot\r\r", "endnotes": "\x02End\r\r", "comments": "\x05Reply\r\r"}
        body = "😀\x02notes\x02\r"
        data = document(body, stories=extras, entries={
            2: _plc(2, 10) + b"\x01\0", 3: _plc(0, 6, 100), 46: _plc(8, 10) + b"\x01\0",
            47: _plc(0, 5, 100), 5: _plc(0, 7, 100), 4: _plc(3, 10) + bytes(30),
        })
        doc = Document(data)
        self.assertEqual(doc.notes, {1: "word/footnotes.xml#1", 7: "word/endnotes.xml#1"})
        self.assertEqual([(p.story, p.text) for p in doc.paragraphs()],
                         [(BODY, body[:-1]), ("word/footnotes.xml#1", "\x02Foot"),
                          ("word/endnotes.xml#1", "\x02End"), ("word/comments.xml#1", "\x05Reply")])
        inspect(data, detail="format")

    def test_hard_breaks_hyphens_symbols_and_hidden_text(self):
        data = document("A(\vB\fC\x0eD\x1e\x1f\r", chars=[
            (1, _span(0x083C)), (2, struct.pack("<HHH", 0x6A09, 0, 0xF0A3)),
        ])
        block = _first(data, detail="format")
        self.assertEqual(block["text"], "A\uf0a3\vB\fC\x0eD\x1e\x1f")
        self.assertTrue(block["runs"][0]["char"]["hidden"])
        with self.assertRaises(Failure):
            next(Document(data).paragraphs()).interval(1, 2)

    def test_scope_rejects_cross_story_reversed_and_unresolved_ranges(self):
        doc = Document(document("One\rTwo\r"))
        first = {"story": BODY, "path": "/body/p[0]", "offset": 2}
        last = {"story": BODY, "path": "/body/p[1]", "offset": 1}
        scope = {"start": first, "end": last}
        selected = list(scoped(doc.paragraphs(), scope))
        self.assertEqual([(lo, hi) for _, lo, hi in selected], [(2, 3), (0, 1)])
        for bad in ({"start": last, "end": first}, {**scope, "end": {**last, "story": "word/header1.xml"}},
                    {**scope, "end": {**last, "offset": 4}}, {"story": BODY, "path": "/body/tbl[7]"}):
            with self.subTest(bad=bad), self.assertRaises(Failure):
                doc.inspect(scope=bad)

    def test_outline_limit_and_noncanonical_mapping(self):
        data = document("A" * 42 + "\r", chars=[(1, _span(0x0800))])
        block = _first(data, detail="outline", view="final")
        self.assertEqual(block["text"], "A" * 40)
        self.assertEqual(block["map"], [[0, 1, 40]])
        self.assertNotIn("revisions", block)

    def test_malformed_header_directory_and_unassigned_stories_are_errors(self):
        for entries in ({}, {11: _plc(0, 2, 3)}, {11: _plc(0, 12, 13)}):
            with self.subTest(entries=entries), self.assertRaises(Failure):
                Document(document("A\r", stories={"headers": "Label\r\r\r"}, entries=entries))


class EvidenceTests(unittest.TestCase):
    def test_paragraph_borders_compare_the_painted_properties_in_both_encodings(self):
        old = struct.pack("<H4B", 0x6426, 8, 1, 1, 2)
        current = struct.pack("<HB4s4B", 0xC650, 8, b"\0\0\0\xff", 8, 1, 2, 0)

        def ruled(props):
            return document("Note\r", paras=[(5, bytes(2) + props)])

        self.assertFalse(compare(ruled(old), ruled(current)))
        change, = compare(document("Note\r"), ruled(current))
        self.assertEqual(change["kind"], "format.para")
        self.assertEqual(change["evidence"]["right"]["properties"]["borders"], {
            "bottom": {"kind": 1, "width_pt": 1, "space_pt": 2, "color": "000000"},
        })

    def test_field_result_boundary_is_part_of_the_comparison(self):
        a = document("A\x13 REF item \x14B\x15C\r")
        b = document("A\x13 REF item \x14BC\x15\r")
        diff, = compare(a, b)
        self.assertEqual(diff["kind"], "structure.object")
        self.assertEqual([diff["evidence"][side]["fields"][0]["result_length"]
                          for side in ("left", "right")], [1, 2])

    def test_one_sided_paragraph_keeps_pending_deletion_and_field_evidence(self):
        original = document("Plain\r")
        text = "Plain\rAmount\x13 SEQ n \x15\r"
        revised = document(text, chars=[(6, b""), (12, _span(0x0800))])
        diff, = compare(original, revised)
        self.assertEqual(diff["kind"], "content.insert")
        right = diff["evidence"]["right"]
        self.assertEqual(right["text"], "Amount")
        self.assertEqual(right["revisions"][0]["type"], "del")
        self.assertEqual(right["fields"][0]["instruction"], " SEQ n ")
        self.assertEqual(compare(revised, original)[0]["evidence"]["left"], right)

    def test_hidden_text_evidence_is_local_to_the_changed_span(self):
        left = document("axCD\r", chars=[(1, _span(0x083C))])
        right = document("bxCE\r", chars=[(1, _span(0x083C))])
        hidden, normal = compare(left, right)
        self.assertTrue(hidden["evidence"]["left"]["hidden"])
        self.assertNotIn("hidden", normal["evidence"]["left"])

    def test_document_layout_settings_are_distinct_from_tracking(self):
        dop = bytearray(500)
        dop[0], dop[6] = 1, 32
        struct.pack_into("<H", dop, 10, 1440)
        left, right = document("A\tB\r"), document("A\tB\r", entries={31: dop})
        diff, = compare(left, right)
        self.assertEqual(diff["message"], "Document settings changed")
        self.assertEqual(diff["evidence"]["right"]["properties"],
                         {"default_tab_pt": 72, "mirror_margins": True, "even_and_odd_headers": True})
        self.assertNotIn("track_revisions", diff["evidence"]["left"])

    def test_section_boundary_tracks_paragraph_instead_of_absolute_position(self):
        a = document("a\fb\rc\r", entries={6: _sections(0, 2, 6)})
        moved = document("a\rb\fc\r", entries={6: _sections(0, 4, 6)})
        extended = document("abc\fb\rc\r", entries={6: _sections(0, 4, 8)})
        self.assertEqual([d["kind"] for d in compare(a, moved)], ["structure.section"] * 2)
        self.assertEqual([d["kind"] for d in compare(a, extended)], ["content.insert"])

    def test_changed_data_in_field_is_reported_even_with_same_instruction(self):
        text = "\x13 FORMCHECKBOX \x01\x14\x15\r"
        index = text.index("\x01")
        flags = _span(0x0806) + struct.pack("<HI", 0x6A03, 4)
        def box(checked):
            header = struct.pack("<IH", 78, 68) + bytes(62)
            checkbox = struct.pack("<IHHH", 0xFFFFFFFF, 1 | 4 * checked | 0x400, 0, 24)
            return document(text, chars=[(index, b""), (index + 1, flags)], data=bytes(4) + header + checkbox)
        diff, = compare(box(False), box(True))
        self.assertEqual(diff["kind"], "structure.object")
        left, right = (diff["evidence"][key]["fields"][0] for key in ("left", "right"))
        self.assertNotEqual(left["payload_sha256"], right["payload_sha256"])
        self.assertEqual(left["form"], {"checked": False, "size_pt": 12})
        self.assertEqual(right["form"], {"checked": True, "size_pt": 12})
