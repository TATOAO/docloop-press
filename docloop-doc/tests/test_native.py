"""Reduced OLE fixtures, including discontiguous Word text and nonzero padding."""

import struct
import unittest

import olefile

from legacydoc.native import patch_doc


def _compound(word, table, which, *, data=None):
    """Build a small compound file with a single FAT and up to three streams."""
    end, free = olefile.ENDOFCHAIN, olefile.FREESECT
    header, directory = bytearray(512), bytearray(512)
    sectors = [None, directory]
    fat = [olefile.FATSECT, end]

    def store(data):
        first = len(sectors)
        sectors.extend(data[i:i + 512].ljust(512, b"~") for i in range(0, len(data), 512))
        fat.extend([*range(first + 1, len(sectors)), end])
        return first

    def entry(i, name, kind, first, size, child=free, left=free, right=free):
        encoded = (name + "\0").encode("utf-16-le")
        struct.pack_into("<64sHBBIII", directory, 128 * i, encoded, len(encoded),
                         kind, 1, left, right, child)
        struct.pack_into("<IQ", directory, 128 * i + 116, first, size)

    table_start = store(table)
    word_start = store(word)
    mini_fat, mini_size, root = end, 0, end
    if len(word) < 4096:
        count = (len(word) + 63) // 64
        mini_size, root, word_start = count * 64, word_start, 0
        mini_fat = store(struct.pack(f"<{count}I", *range(1, count), end).ljust(512, b"\xff"))
    entry(0, "Root Entry", 5, root, mini_size, child=1)
    entry(1, f"{which}Table", 2, table_start, len(table), left=3 if data is not None else free, right=2)
    entry(2, "WordDocument", 2, word_start, len(word))
    if data is not None:
        # Use a regular stream, leaving unused bytes after the final record.
        payload = data.ljust(4096, b"\0")
        entry(3, "Data", 2, store(payload), len(payload))
    if len(fat) > 128:
        raise ValueError("Test compound file requires more than one FAT")
    struct.pack_into("<8s16xHHHHH", header, 0, olefile.MAGIC, 62, 3, 0xFFFE, 9, 6)
    struct.pack_into("<9I", header, 40, 0, 1, 1, 0, 4096, mini_fat, mini_size > 0, end, 0)
    header[76:] = bytes(4) + b"\xff" * 432
    sectors[0] = struct.pack(f"<{len(fat)}I", *fat).ljust(512, b"\xff")
    return bytes(header) + b"".join(sectors)


def _doc(*pieces, which=1, mini=False, tail=0):
    """Each piece is (offset, text, compressed). 'tail' counts non-body CPs."""
    word, table = bytearray(3073 if mini else 4100), bytearray(4096)
    struct.pack_into("<HH6xH", word, 0, 0xA5EC, 0xC1, 0x1000 | (which << 9))
    struct.pack_into("<H", word, 32, 14)
    struct.pack_into("<HI", word, 62, 22, len(word))
    struct.pack_into("<H", word, 152, 93)
    struct.pack_into("<II", word, 154 + 31 * 8, 0, 500)
    cps, pcds = [0], bytearray()
    for offset, text, compressed in pieces:
        data = text.encode("cp1252" if compressed else "utf-16-le")
        word[offset:offset + len(data)] = data
        cps.append(cps[-1] + len(text.encode("utf-16-le")) // 2)
        fc = offset * 2 | 0x40000000 if compressed else offset
        pcds.extend(struct.pack("<HIH", 0, fc, 0))
    struct.pack_into("<i4xi", word, 76, cps[-1] - tail, max(0, tail - 1))
    plc = struct.pack(f"<{len(cps)}I", *cps) + pcds
    clx = b"\x01\x02\x00\x00\x00\x02" + struct.pack("<I", len(plc)) + plc
    struct.pack_into("<II", word, 154 + 33 * 8, 512, len(clx))
    table[512:512 + len(clx)] = clx
    return _compound(word, table, which)


class NativeTest(unittest.TestCase):
    def test_fragmented_mixed_encoding_and_sector_boundary(self):
        old = _doc((2556, "Part – 1", True), (1532, "中文文本\r", False), which=0)
        new = _doc((2556, "Part — 2", True), (1532, "合同编号\r", False), which=0)
        self.assertEqual(patch_doc(old, ["Part – 1中文文本"], ["Part — 2合同编号"]), new)

    def test_mini_sectors_repeated_cells_and_surrogate_pairs(self):
        old = _doc((1082, "甲方\x07甲方\x07\x07🙀合同\r", False), mini=True)
        new = _doc((1082, "甲方\x07乙方\x07\x07😸协议\r", False), mini=True)
        self.assertEqual(patch_doc(old, ["甲方", "甲方", "🙀合同"], ["甲方", "乙方", "😸协议"]), new)

    def test_unrelated_field_header_and_float_unchanged(self):
        prefix, tail = "\x13 DATE \x14Jan\x15\r\x08", "Draft\r\r"
        old = _doc((1200, prefix + "Draft\r" + tail, False), tail=len(tail))
        new = _doc((1200, prefix + "Final\r" + tail, False), tail=len(tail))
        self.assertEqual(patch_doc(old, ["Jan", "\ufffcDraft"], ["Jan", "\ufffcFinal"]), new)
        self.assertIsNone(patch_doc(old, ["Jan", "\ufffcDraft"], ["Feb", "\ufffcDraft"]))

    def test_count_a_field_result_when_matching_a_literal_paragraph(self):
        source = _doc((1100, "\x13 DATE \x14Jan\x15\rJan\r", True))
        self.assertIsNone(patch_doc(source, ["Jan"], ["Feb"]))
        self.assertIsNone(patch_doc(source, ["Jan", "Jan"], ["Feb", "Jan"]))
        self.assertEqual(patch_doc(source, ["Jan", "Jan"], ["Jan", "Feb"]),
                         _doc((1100, "\x13 DATE \x14Jan\x15\rFeb\r", True)))

    def test_leave_a_printable_custom_note_reference_intact(self):
        from tests.fixtures import document

        for kind, slot in (("footnotes", 2), ("endnotes", 46)):
            def sample(text, kind=kind, slot=slot):
                return document(text + "\r", stories={kind: "*Note\r\r"}, entries={
                    slot: struct.pack("<IIH", 2, 14, 0), slot + 1: struct.pack("<III", 0, 6, 7),
                })

            with self.subTest(kind=kind):
                self.assertIsNone(patch_doc(sample("AB*CD"), ["AB*CD"], ["AB#CD"]))
                self.assertEqual(patch_doc(sample("AB*CD"), ["AB*CD"], ["EF*CD"]), sample("EF*CD"))

    def test_decline_ambiguous_unrepresentable_or_structural_edits(self):
        old = _doc((1100, "Note\rNote\r", True))
        for before, after in [
            (["Note"], ["Text"]), (["Not"], ["One"]), (["Note", "Note"], ["Note"]),
            (["Note", "Note"], ["Note", "Notes"]), (["Note", "Note"], ["Note", "币种单位"]),
            (["Note", "Note"], ["Note", "€100"]), (["Note", "Note"], ["\rABC", "Note"]),
            (["Note", "Note"], ["Note", "\ufffcObj"]), (["Note", "Note"], ["Note", "Note"]),
        ]:
            with self.subTest(before=before, after=after):
                self.assertIsNone(patch_doc(old, before, after))
        emoji = _doc((1120, "☀😸\r", False))
        self.assertIsNone(patch_doc(emoji, ["☀😸"], ["😇♪"]))

    def test_reject_malformed_protected_and_aliased_streams(self):
        source = _doc((1100, "Note\r", True))
        self.assertEqual(patch_doc(source, ["Note"], ["Text"]), _doc((1100, "Text\r", True)))
        word = 11 * 512  # Header, FAT, directory, then the eight table sectors.
        invalid = [b"", b"{\\rtf1}", source[:200], source[:-512]]
        for offset, value in [(word + 11, 0x13), (word + 32, 0), (word + 76, 7),
                              (3 * 512 + 7, 2), (4 * 512 + 5, 9), (4 * 512 + 14, 250),
                              (512 + 4 * 13, 13)]:
            invalid.append(source[:offset] + bytes([value]) + source[offset + 1:])
        for i, image in enumerate(invalid):
            with self.subTest(i=i):
                self.assertIsNone(patch_doc(image, ["Note"], ["Text"]))
        shared = _doc((1100, "Note\r", True), (1100, "Note\r", True))
        self.assertIsNone(patch_doc(shared, ["Note", "Note"], ["Text", "Note"]))


if __name__ == "__main__":
    unittest.main()
