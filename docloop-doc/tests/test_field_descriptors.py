"""Field state can change with identical instructions and identical result text."""

import struct
import unittest

from legacydoc.errors import Failure
from legacydoc.lines import break_lines
from legacydoc.model import Document
from legacydoc.save import rewrite
from tests.fixtures import document
from tests.test_lines import Metrics, _text
from tests.test_model import compare


def source(text, flags, kind=33, separator=255):
    cps, records = [], bytearray()
    flags = iter(flags)
    cp = 0
    for char in text:
        if char in "\x13\x14\x15":
            cps.append(cp)
            records.extend((ord(char) | 0x80, kind if char == "\x13" else
                            separator if char == "\x14" else next(flags)))
        cp += 2 if ord(char) > 65535 else 1
    plc = struct.pack(f"<{len(cps) + 1}I", *cps, cp + 1) + records
    return document(text + "\r", entries={16: plc})


def display(data):
    doc = Document(data)
    paragraph = next(doc.paragraphs())
    line, = break_lines(doc, paragraph, 300, Metrics(), page_number=4)
    return _text(line)


class FieldDescriptorTests(unittest.TestCase):
    def test_locked_counter_keeps_its_cached_result_across_growth(self):
        text = "A😀\x13 PAGE \x1412\x15!"
        live = source(text, [0x80])
        locked = source(text, [0x90])
        self.assertEqual(display(live), "A😀4!")
        self.assertEqual(display(locked), "A😀12!")
        change, = compare(live, locked)
        self.assertEqual(change["kind"], "structure.object")
        field, = change["evidence"]["right"]["fields"]
        self.assertEqual((field["offset"], field["kind"], field["state"]), (2, 33, ["locked"]))
        saved, _ = rewrite(Document(locked), 0, 1, "Start ")
        self.assertEqual(display(saved), "Start 😀12!")
        self.assertEqual(next(Document(saved).paragraphs()).fields[0].summary()["state"], ["locked"])

    def test_private_result_is_inspectable_but_never_painted(self):
        text = "x\x13 REF item \x14hidden\x13 PAGE \x1412\x15!\x13 PAGE \x15\x15y"
        public = source(text, [0xC0, 0x40, 0x80])
        private = source(text, [0xC0, 0x40, 0xA0])
        self.assertEqual(display(public), "xhidden4!4y")
        self.assertEqual(display(private), "xy")
        self.assertEqual(next(Document(private).paragraphs()).text, "xhidden12!y")
        diff, = compare(public, private)
        self.assertEqual(diff["evidence"]["right"]["fields"][0]["state"], ["private_result"])

    def test_uncached_locked_counter_and_ignored_separator_byte(self):
        text = "a\x13PAGE\x15b"
        self.assertEqual(display(source(text, [0x10])), "ab")
        text = "a\x13PAGE\x141\x15b"
        live = source(text, [0x80])
        self.assertFalse(compare(live, source(text, [0x80], separator=0)))
        for other in (source(text, [0x8C]), source(text, [0x80], kind=12)):
            change, = compare(live, other)
            self.assertEqual(change["kind"], "structure.object")

    def test_disagreement_between_descriptor_and_text_warns_and_blocks_write(self):
        plc = struct.pack("<II", 1, 3) + b"\x13\x02"
        doc = Document(document("ab\r", entries={16: plc}))
        self.assertEqual(doc.warnings[0]["code"], "x-docloop-doc.field_table")
        with self.assertRaises(Failure):
            rewrite(doc, 1, 2, "c")

    def test_field_vanish_hides_cached_text_and_an_uncached_counter(self):
        hidden = struct.pack("<HB", 0x0802, 1)
        for text, location, visible in (("A\x13 REF tag \x14X\x15B", "X", "AXB"), ("A\x13 PAGE \x15B", "\x13", "A4B")):
            with self.subTest(text=text):
                index = text.index(location)
                plain = document(text + "\r")
                hidden_doc = document(text + "\r", chars=[(index, b""), (index + 1, hidden)])
                self.assertEqual(display(plain), visible)
                self.assertEqual(display(hidden_doc), "AB")
                change, = compare(plain, hidden_doc)
                self.assertEqual(change["kind"], "format.char" if location == "X" else "structure.object")
                self.assertEqual(next(Document(hidden_doc).paragraphs()).text, visible.replace("4", ""))
