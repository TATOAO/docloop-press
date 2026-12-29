"""CP, FC and Unicode positions must never be interchangeable."""

import struct
import unittest

from legacydoc.binary import Binary, Coordinates, compressed, encode, positions
from legacydoc.errors import Failure
from tests.test_native import _doc


class BinaryTests(unittest.TestCase):
    def test_piece_order_is_logical_and_offsets_are_utf16(self):
        image = _doc((2557, "one — ", True), (1086, "文😺\r", False), which=0)
        doc = Binary(image)
        self.assertEqual(doc.text, "one — 文😺\r")
        self.assertEqual(doc.coords.cp(8), 9)
        self.assertEqual(doc.coords.index(10), 9)
        self.assertEqual(doc.stories["body"], (0, 9))
        self.assertEqual([p.fc for p in doc.pieces], [2557, 1086])
        self.assertEqual(doc.chars.at(7).start, 6)
        with self.assertRaises(Failure):
            doc.coords.index(8)

    def test_code_unit_boundaries(self):
        coords = Coordinates("😊😺a猫😺")
        self.assertEqual([coords.cp(i) for i in range(6)], [0, 2, 4, 5, 6, 8])
        for i in range(6):
            self.assertEqual(coords.index(coords.cp(i)), i)
        for i in (-1, 1, 3, 7, 9):
            with self.assertRaises(Failure):
                coords.index(i)

    def test_subdocuments_do_not_leak_into_body(self):
        text = "Body\rFoot\rHead\rNote\rEnd\rBox\rTop\r\r"
        image = bytearray(_doc((1100, text, False), tail=len(text) - 5))
        struct.pack_into("<3i4x4i", image, 11 * 512 + 76, 5, 5, 5, 5, 4, 4, 4)
        doc = Binary(bytes(image))
        self.assertEqual([doc.text[a:b] for a, b in doc.stories.values()],
                         ["Body\r", "Foot\r", "Head\r", "Note\r", "End\r", "Box\r", "Top\r"])

    def test_reject_malformed_plc_and_shared_text(self):
        with self.assertRaises(Failure):
            positions(bytes(9), 4)
        with self.assertRaises(Failure):
            positions(struct.pack("<III", 0, 0, 12), 4, strict=True)
        with self.assertRaises(Failure):
            Binary(_doc((1100, "One\r", True), (1102, "Two\r", True)))

    def test_compressed_bytes_use_the_word_mapping(self):
        self.assertEqual(compressed(b"\x80\x82\x92\x8e\x9e"), "\x80‚’\x8e\x9e")
        self.assertEqual(encode(compressed(bytes(range(256))), 1), bytes(range(256)))
        with self.assertRaises(ValueError):
            encode("€", 1)
        with self.assertRaises(ValueError):
            encode("\x82", 1)
