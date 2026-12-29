"""Binary save invariants independent of editor selectors and rendered views."""

from __future__ import annotations

import io
import struct
import unittest
from itertools import chain

import olefile

from legacydoc.binary import Binary, positions, u32
from legacydoc.cfb import blocks, replace_streams
from legacydoc.errors import Failure
from legacydoc.model import Document
from legacydoc.save import rewrite, rewrite_many
from tests.fixtures import _art, document, textbox
from tests.test_native import _doc
from tests.test_numbering import _level, _pap, _tables


def _plc(cps, records=b""):
    return struct.pack(f"<{len(cps)}I", *cps) + records


def _fields(text):
    offsets = [i for i, ch in enumerate(text) if ch in "\x13\x14\x15"]
    records = bytes(chain.from_iterable((ord(text[i]) | 128, 1) for i in offsets))
    return _plc(offsets + [len(text)], records)


def _saved(source, start, end, *args, **opts):
    data, _ = rewrite(Document(source), start, end, *args, **opts)
    return Document(data)


class CompoundSaveTest(unittest.TestCase):
    def test_exact_patch_preserves_mini_padding_and_physical_piece_order(self):
        old = _doc((2559, "old", True), (1086, "甲😺\r", False), mini=True, which=0)
        new = _doc((2559, "new", True), (1086, "乙🙂\r", False), mini=True, which=0)
        result, method = rewrite(Document(old), 0, 5, "new乙🙂")
        self.assertEqual(method, "native_patch")
        self.assertEqual(result, new)
        restored, _ = rewrite(Document(result), 0, 5, "old甲😺")
        self.assertEqual(restored, old)

    def test_equal_format_different_save_metadata_stays_in_place(self):
        attrs = [(2, struct.pack("<HI", 0x6816, 145)), (4, struct.pack("<HI", 0x6816, 699))]
        old = document("Book\r", chars=attrs)
        result, method = rewrite(Document(old), 0, 4, "Cook")
        self.assertEqual(method, "native_patch")
        self.assertEqual(result, document("Cook\r", chars=attrs))

    def test_rebuild_mini_fat_crossing_4096_both_ways(self):
        source = _doc((1086, "x\r", True), mini=True)
        original = Binary(source)
        small = replace_streams(source, {"1Table": original.table[:768]})
        with olefile.OleFileIO(io.BytesIO(small)) as ole:
            self.assertTrue(ole.root.kids_dict["1table"].is_minifat)
        large = _saved(small, 0, 1, "😺" * 700).binary
        self.assertEqual(large.text, "😺" * 700 + "\r")
        with olefile.OleFileIO(io.BytesIO(large.source)) as ole:
            self.assertFalse(ole.root.kids_dict["worddocument"].is_minifat)
            self.assertTrue(ole.root.kids_dict["1table"].is_minifat)
            blocks(ole)
        restored = replace_streams(large.source, {"WordDocument": original.word, "1Table": original.table})
        self.assertEqual(Binary(restored).word, original.word)
        self.assertEqual(Binary(restored).table, original.table)

    def test_rebuild_difat_past_the_header_capacity_and_shrink(self):
        source = document("memo\r")
        table = Binary(source).table
        expanded = table + b"X" * 7_200_000
        new = replace_streams(source, {"1Table": expanded})
        with olefile.OleFileIO(io.BytesIO(new)) as ole:
            self.assertGreater(ole.num_fat_sectors, 109)
            self.assertEqual(ole.num_difat_sectors, 1)
            self.assertEqual(ole.openstream("1Table").read(), expanded)
        small = replace_streams(new, {"1Table": table})
        self.assertEqual(Binary(small).text, "memo\r")
        self.assertEqual(Binary(small).table, table)

    def test_version_four_keeps_4096_byte_sectors_and_data_stream(self):
        # Move the two streams from a tiny version 3 fixture into a version
        # 4 compound file, and add a third stream beneath the same root.
        small = document("AB\r")
        b = Binary(small)
        header = bytearray(small[:512].ljust(4096, b"\0"))
        struct.pack_into("<HHH", header, 26, 4, 0xFFFE, 12)
        struct.pack_into("<I", header, 40, 1)
        end, free = olefile.ENDOFCHAIN, olefile.FREESECT
        fat = struct.pack("<5I", olefile.FATSECT, end, end, end, end).ljust(4096, b"\xff")
        directory = bytearray(small[1024:1536].ljust(4096, b"\0"))
        struct.pack_into("<I", directory, 128 + 68, 3)
        struct.pack_into("<I", directory, 256 + 116, 3)
        name = "Data\0".encode("utf-16-le")
        struct.pack_into("<64sHBBIII", directory, 384, name, len(name), 2, 1, free, free, free)
        struct.pack_into("<IQ", directory, 384 + 116, 4, 4096)
        data = bytes(range(256)) * 16
        source = b"".join([header, fat, directory, b.table, b.word, data])
        edited = _saved(source, 0, 2, "large 文本").binary
        self.assertEqual(edited.text, "large 文本\r")
        with olefile.OleFileIO(io.BytesIO(edited.source)) as ole:
            self.assertEqual(ole.sectorsize, 4096)
            self.assertEqual(ole.openstream("Data").read(), data)
            blocks(ole)

    def test_refuse_shared_tail_even_when_text_is_readable(self):
        # Redirect the last table sector to the last WordDocument sector.
        # All referenced FIB data is earlier in both streams.
        data = bytearray(document("live\r"))
        struct.pack_into("<I", data, 512 + 8 * 4, 17)
        doc = Document(bytes(data))
        self.assertEqual(doc.binary.text, "live\r")
        for value in ("same", "longer"):
            with self.subTest(value=value), self.assertRaises(Failure):
                rewrite(doc, 0, 4, value)


class RelocationTest(unittest.TestCase):
    def test_section_and_inline_page_break_have_distinct_paragraph_semantics(self):
        # Only the second form feed ends a section. Insertions at the start
        # of the next section must belong to that section.
        section = struct.pack("<HIHI", 0, 0xFFFFFFFF, 0, 0xFFFFFFFF)
        table = _plc([0, 6, 9], section * 2)
        data = document("AA\fBB\fCC\r", entries={6: table})
        result, _ = rewrite_many(Document(data), [(0, 0, "😺!"), (3, 5, "B"), (6, 6, "next\r")])
        doc = Document(result)
        self.assertEqual([p.text for p in doc.paragraphs()], ["😺!AA\fB", "next", "CC"])
        self.assertEqual(doc.section_starts, [0, 7])
        self.assertEqual(doc.binary.entry(6), _plc([0, 8, 16], section * 2))
        self.assertEqual([r.stop for r in doc.binary.paras.items], [7, 12, 15])

    def test_bookmark_within_equal_cp_replacement_and_empty_summary_range(self):
        data = document("abc\r", entries={
            22: _plc([1, 5], bytes(4)),
            23: _plc([2, 5]),
            89: _plc([0, 1, 2, 4], b"AAAA" + b"BBBB" + b"CCCC"),
        })
        doc = _saved(data, 0, 2, "😺")
        self.assertEqual(doc.binary.text, "😺c\r")
        self.assertEqual(positions(doc.binary.entry(22), 4), (2, 5))
        self.assertEqual(positions(doc.binary.entry(23), 0), (2, 5))
        self.assertEqual(doc.binary.entry(89), _plc([0, 2, 4], b"AAAACCCC"))

    def test_list_and_revision_cache_positions_follow_their_story(self):
        # Two list overrides. The first has an active position, the second
        # uses the undefined sentinel. A revision lower bound uses yet
        # another sentinel, 0x7FFFFFFF, in the footnote story.
        entries = _tables([_level("\0.", [1])], ((), ()))
        entries[74] = entries[74][:-8] + struct.pack("<II", 2, 0xFFFFFFFF)
        dop = bytearray(594)
        struct.pack_into("<II", dop, 562, 3, 0x7FFFFFFF)
        data = document("x\ry\r", entries={**entries, 31: dop}, paras=[(2, bytes(2)), (4, _pap())])
        doc = _saved(data, 0, 1, "XX😺")
        self.assertEqual(doc.binary.entry(74), entries[74][:-8] + struct.pack("<II", 5, 0xFFFFFFFF))
        self.assertEqual(u32(doc.binary.dop, 562), 6)
        self.assertEqual(u32(doc.binary.dop, 566), 0x7FFFFFFF)
        self.assertEqual([p.label.text for p in doc.paragraphs() if p.label], ["1."])

    def test_saved_selection_moves_and_stale_checker_data_is_withdrawn(self):
        selection = bytearray(36)
        struct.pack_into("<II", selection, 4, 1, 3)
        struct.pack_into("<I", selection, 20, 1)
        dop = bytearray(544)
        dop[4], dop[6], dop[410] = 0xC0, 2, 0x60
        source = document("ABC\r", entries={30: selection, 31: dop, 62: b"old checker data"})
        # Extend the Word 97 directory for the Word 2000 grammar cookie PLC.
        b = Binary(source)
        word = bytearray(b.word)
        cookie = _plc([1, 5], struct.pack("<HH12x", 0x409, 2))
        struct.pack_into("<H", word, 2, 0xD9)
        struct.pack_into("<H", word, 152, 108)
        struct.pack_into("<II", word, 154 + 101 * 8, len(b.table), len(cookie))
        data = replace_streams(source, {"WordDocument": word, "1Table": b.table + cookie})
        fmt = _saved(data, 0, 1, char={"italic": True}).binary
        self.assertEqual(fmt.entry(101), cookie)
        self.assertEqual(fmt.entry(30), selection)
        text = _saved(data, 0, 0, "😺!").binary
        self.assertEqual((text.entry(62), text.entry(101)), (b"", b""))
        self.assertEqual((text.dop[4], text.dop[6], text.dop[410]), (0, 0, 0))
        self.assertEqual([u32(text.entry(30), i) for i in (4, 8, 20)], [4, 6, 4])

    def test_length_change_preserves_delayed_drawing_record_and_offset(self):
        picture = _art(0xF01D, bytes(17) + b"picture payload", 0x46A, 0)
        entry = bytearray(36)
        struct.pack_into("<III", entry, 20, len(picture), 1, 4096)
        store = _art(0xF001, _art(0xF007, entry, 5, 2), 1)
        source = document("AB\r", entries={50: _art(0xF000, store)})
        word = bytearray(Binary(source).word + picture)
        struct.pack_into("<I", word, 64, len(word))
        data = replace_streams(source, {"WordDocument": word})
        result = _saved(data, 0, 1, "Inserted text").binary
        self.assertEqual(result.entry(50), Binary(data).entry(50))
        self.assertEqual(result.word[4096:4096 + len(picture)], picture)
        self.assertEqual(result.word[len(word):len(word) + 33], bytes(33))

    def test_initial_hidden_sequence_field_and_following_field_survive_reversal(self):
        prefix = "\x13 SEQ Drawing \\h \\r 9\x15"
        suffix = " \x13 PAGE \x141\x15\r"
        text = prefix + "old" + suffix
        original = document(text, entries={16: _fields(text)})
        a = len(prefix)
        value = "revised 😺"
        first = _saved(original, a, a + 3, value)
        self.assertEqual(first.binary.text, prefix + value + suffix)
        self.assertEqual([f.code for f in next(first.paragraphs()).fields],
                         [" SEQ Drawing \\h \\r 9", " PAGE "])
        # One extra CP for the surrogate pair precedes every following field.
        self.assertEqual(first.binary.entry(16), _fields(prefix + value.replace("😺", "xx") + suffix))
        restored = _saved(first.binary.source, a, a + len(value), "old")
        self.assertEqual(restored.binary.text, text)
        self.assertEqual(restored.binary.entry(16), _fields(text))
        self.assertEqual(restored.inspect(detail="format"), Document(original).inspect(detail="format"))
        self.assertNotIn(value.encode("utf-16-le"), restored.binary.source)

    def test_insertion_at_anchor_moves_character_but_not_section_start(self):
        text = "\x13 REF item \x14one\x15 text\r"
        source = document(text, entries={16: _fields(text)})
        doc = _saved(source, 0, 0, "😺")
        self.assertEqual(positions(doc.binary.entry(6), 12), (0, len(text) + 2))
        self.assertEqual(doc.binary.entry(16), _fields("xx" + text))
        self.assertEqual(next(doc.paragraphs()).fields[0].start, 1)
        for a, b in ((1, 1), (2, 4), (12, 13)):
            with self.subTest(a=a), self.assertRaises(Failure):
                rewrite(Document(source), a, b, "X")

    def test_absolute_bookmarks_and_relative_note_and_header_positions(self):
        body = "A\x02Z\r"
        note = "note\r\r"
        head = "H\x13 PAGE \x141\x15\r\r\r"
        total = len(body + note + head) + 1
        header_cps = [0] * 8 + [len(head) - 1] * 5 + [len(head) + 2]
        entries = {
            2: _plc([1, total], b"\x01\0"), 3: _plc([0, 5, 8]),
            11: _plc(header_cps), 17: _fields(head),
            22: _plc([len(body), total + 1], bytes(4)),
            23: _plc([len(body) + 4, total + 1]),
        }
        original = document(body, stories={"footnotes": note, "headers": head}, entries=entries)
        a, b = len(body), len(body + note)
        edited, _ = rewrite_many(Document(original), [(0, 1, "A😺"), (a, a + 4, "N"), (b, b + 1, "Hdr")])
        doc = Document(edited)
        self.assertEqual(doc.notes, {2: "word/footnotes.xml#1"})
        self.assertEqual(doc.binary.bounds[:4], (0, 6, 9, 11 + len(head)))
        self.assertEqual(positions(doc.binary.entry(2), 2), (3, total + 1))
        self.assertEqual(positions(doc.binary.entry(3), 0), (0, 2, 5))
        self.assertEqual(positions(doc.binary.entry(11), 0),
                         tuple(x + 2 if x else 0 for x in header_cps))
        self.assertEqual(doc.binary.entry(17), _fields("Hdr" + head[1:]))
        self.assertEqual(doc.binary.entry(22), _plc([6, total + 2], bytes(4)))
        self.assertEqual(doc.binary.entry(23), _plc([7, total + 2]))

    def test_body_and_textbox_offsets_are_independent(self):
        source = textbox("Total 10")
        before = Document(source)
        change = before.binary.text.index("Total")
        edited, _ = rewrite_many(before, [(0, 0, "A"), (change, change + 5, "Sum😺")])
        result = Document(edited)
        self.assertEqual([p.text for p in result.paragraphs()], ["A\ufffcAmount 10", "Sum😺 10"])
        self.assertEqual(positions(result.binary.entry(40), 26)[0], 1)
        self.assertEqual(positions(result.binary.entry(56), 22),
                         positions(before.binary.entry(56), 22))
        self.assertEqual(result.binary.entry(50), before.binary.entry(50))

    def test_malformed_field_and_section_alias_are_refused(self):
        malformed = document("aa\r", entries={16: _plc([1, 3], b"\x13\x02")})
        # A 2-byte empty SEPX aliases the first (NUL) character.
        sed = struct.pack("<IIHIHI", 0, 3, 0, 2048, 0, 0xFFFFFFFF)
        aliased = document("\0b\r", entries={6: sed})
        for source in (malformed, aliased):
            doc = Document(source)
            with self.assertRaises(Failure):
                rewrite(doc, 1, 2, "c")


class FormatPageTest(unittest.TestCase):
    def test_piece_properties_stay_on_their_text_when_offsets_are_reordered(self):
        source = _doc((2551, "AB", True), (1086, "后\r", False))
        original = Binary(source)
        table = bytearray(original.table)
        first = original.directory[33][0] + original.pcdt_offset + 5 + 3 * 4
        bold = 0x55 << 1 | 0x100  # Prm0, iSprmCFBold, enabled.
        struct.pack_into("<H", table, first + 6, bold)
        data = replace_streams(source, {"1Table": table})
        doc = _saved(data, 0, 1, "字😺")
        self.assertEqual(doc.binary.prcs, original.prcs)
        self.assertEqual([(p.stop, p.prm) for p in doc.binary.pieces], [(4, bold), (6, 0)])
        self.assertEqual([s.char["bold"] for s in next(doc.paragraphs()).spans for _ in s.text],
                         [True, True, True, False])
        italic = _saved(doc.binary.source, 0, 1, char={"italic": True})
        span = next(italic.paragraphs()).spans[0]
        self.assertTrue(span.char["bold"] and span.char["italic"])
        with self.assertRaises(Failure):
            rewrite(doc, 0, 1, char={"bold": False})

    def test_split_inside_a_nested_cell_keeps_a_single_cell_end(self):
        outer = struct.pack("<HHB", 0, 0x2416, 1)
        inner = outer + struct.pack("<HI", 0x6649, 2)
        records = [(3, inner + struct.pack("<HB", 0x244B, 1)),
                   (4, inner + struct.pack("<HB", 0x244C, 1)),
                   (5, outer), (6, outer + struct.pack("<HB", 0x2417, 1))]
        data = document("AB\r\r\x07\x07X\r", paras=records)
        doc = _saved(data, 1, 1, "\r")
        a, b, cell, tail = doc.paragraphs()
        self.assertEqual([p.text for p in (a, b, cell, tail)], ["A", "B", "", "X"])
        self.assertEqual([(p.depth, p.cell_end) for p in (a, b, cell)],
                         [(2, False), (2, True), (1, True)])
        self.assertEqual(doc.binary.paras.at(a.end).raw, inner)
        self.assertEqual(doc.binary.paras.at(b.end).raw, records[0][1])

    def test_property_growth_never_truncates_large_records(self):
        chpx = struct.pack("<HI", 0x6816, 123) * 42
        papx = bytes(2) + struct.pack("<HI", 0x6467, 123) * 80
        doc = Document(document("A\r", chars=[(1, chpx)], paras=[(2, papx)]))
        for opts in ({"char": {"bold": True}}, {"para": {"alignment": "center"}}):
            with self.subTest(opts=opts), self.assertRaises(Failure):
                rewrite(doc, 0, 1, **opts)
        self.assertEqual(doc.binary.chars.at(0).raw, chpx)
        self.assertEqual(doc.binary.paras.at(1).raw, papx)

    def test_growing_uniform_text_preserves_script_hints_but_mixed_styles_use_first(self):
        first = struct.pack("<HI", 0x6816, 123)
        hint = struct.pack("<HIHB", 0x6816, 456, 0x286F, 1)
        source = document("ABC\r", chars=[(1, first), (2, hint), (3, first)])
        changed = _saved(source, 0, 3, "AB😺 suffix")
        self.assertEqual(changed.binary.chars.at(1).raw, hint)
        restored = _saved(changed.binary.source, 0, len("AB😺 suffix"), "ABC")
        self.assertEqual(restored.binary.chars.items, Binary(source).chars.items)
        bold = struct.pack("<HB", 0x0835, 1)
        mixed = document("ABC\r", chars=[(1, bold), (2, hint)])
        replaced = _saved(mixed, 0, 3, "longer").binary
        self.assertEqual([r.raw for r in replaced.chars.between(0, 6)], [bold])

    def test_repack_multiple_pages_and_preserve_uninterpreted_records(self):
        text = "AB\r" * 112
        # Distinct opaque run save IDs make accidental property swaps detectable.
        attrs = [(i, struct.pack("<HI", 0x6816, i)) for i in range(1, len(text) + 1)]
        paras = [(i, bytes(2) + (struct.pack("<HB", 0x2405, i % 2) if i % 2
                                else struct.pack("<HH", 0xA413, i)))
                 for i in range(3, len(text) + 1, 3)]
        source = document(text, chars=attrs, paras=paras)
        result = _saved(source, 0, 1, "新😺").binary
        self.assertGreater(len(positions(result.entry(12), 4)), 2)
        self.assertGreater(len(positions(result.entry(13), 4)), 2)
        self.assertEqual([(run.stop, run.raw) for run in result.chars.items],
                         [(i + 1, data) for i, data in attrs])
        self.assertEqual([(run.stop, run.raw) for run in result.paras.items],
                         [(i + 1, data) for i, data in paras])

    def test_repeated_growth_recycles_text_and_format_space(self):
        data = document("A\r")
        for n in range(1, 51):
            data, _ = rewrite(Document(data), 0, n, "A" * (n + 1))
        self.assertEqual(Binary(data).text, "A" * 51 + "\r")
        self.assertLess(len(data), 12 * 1024)

    def test_direct_property_write_removes_superseded_units_and_keeps_other_bytes(self):
        unknown = struct.pack("<HI", 0x6816, 144)
        attrs = unknown + struct.pack("<HB", 0x0835, 0)
        raw = bytes(2) + struct.pack("<HHHHHB", 0x4456, 77, 0x4458, 123, 0x245B, 1)
        data = document("x\r", chars=[(1, attrs)], paras=[(2, raw)])
        updated = _saved(data, 0, 1, char={"bold": True, "underline": "double"})
        self.assertTrue(updated.binary.chars.at(0).raw.startswith(unknown))
        self.assertEqual(updated.binary.chars.at(0).raw.count(b"\x35\x08"), 1)
        final = _saved(updated.binary.source, 0, 1, para={"space_before_pt": 4, "indent_left_pt": 7})
        props = dict(next(final.paragraphs()).props)
        self.assertNotIn(0x4456, props)
        self.assertNotIn(0x4458, props)
        self.assertEqual(props[0x245B], b"\0")
        self.assertEqual(props[0xA413], struct.pack("<H", 80))
        self.assertEqual(props[0x845E], struct.pack("<h", 140))
