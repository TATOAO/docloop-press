"""Compare the binary Data records carried by stored Word field results."""

import struct
import unittest

from legacydoc.errors import Failure
from legacydoc.files import digest
from legacydoc.model import Document
from legacydoc.save import rewrite
from tests.fixtures import document
from tests.test_drawings import _blip, _picture_data, _png
from tests.test_layout import render
from tests.test_model import compare


def _record(value):
    return struct.pack("<IH62x", 68 + len(value), 68) + value


def _fields(text, kind, props, data):
    # Plcfld and sprmCFSpec on each field character. All test fields have a
    # separator, and each ADDIN field marks its result private.
    positions, descriptors, chars = [], bytearray(), []
    depth = 0
    for i, ch in enumerate(text):
        if ch not in "\x01\x13\x14\x15":
            continue
        if not chars or chars[-1][0] < i:
            chars.append((i, b""))
        chars.append((i + 1, b"\x55\x08\x01" + props.get(i, b"")))
        if ch == "\x01":
            continue
        positions.append(i)
        depth += (ch == "\x13") - (ch == "\x15")
        end = 0x80 | (0x40 if depth else 0) | (0x20 if kind == 0x51 else 0)
        descriptors.extend((ord(ch), {"\x13": kind, "\x14": 0, "\x15": end}[ch]))
    table = struct.pack(f"<{len(positions) + 1}I", *positions, len(text))
    return document(text, entries={16: table + descriptors}, chars=chars, data=bytes(data))


def _addin(*records, text="A\x13 ADDIN \x14\x01\x15B\r", padding=0):
    data, props = bytearray(padding), {}
    for i, record in zip((i for i, ch in enumerate(text) if ch == "\x01"), records, strict=True):
        props[i] = struct.pack("<HBHI", 0x0806, 1, 0x6A03, len(data))
        data.extend(record)
    return _fields(text, 0x51, props, data)


class ResultPayloadTests(unittest.TestCase):
    def test_same_printed_text_distinct_private_binary_result(self):
        items = [_record(value) for value in (b"first", b"other")]
        left, right = map(_addin, items)
        for source in (left, right):
            doc = Document(source)
            self.assertEqual(doc.warnings, [])
            self.assertEqual(render(doc)[0].contents, "AB")
        diff, = compare(left, right)
        self.assertEqual(diff["kind"], "structure.object")
        evidence = diff["evidence"]
        self.assertEqual([evidence[side]["fields"][0]["payload_sha256"]
                          for side in ("left", "right")], list(map(digest, items)))
        self.assertEqual(compare(left, _addin(items[0], padding=24)), [])

    def test_instruction_and_result_data_both_contribute(self):
        text = "A\x13 ADDIN \x01\x14\x01\x15B\r"
        a, b = _record(b"one"), _record(b"two")
        source = _addin(a, b, text=text)
        for pair in ((b, b), (a, a), (b, a)):
            with self.subTest(pair=pair):
                change, = compare(source, _addin(*pair, text=text))
                self.assertEqual(change["kind"], "structure.object")

    def test_result_picture_without_cfdata_remains_a_drawing(self):
        text = "A\x13 INCLUDEPICTURE \x14\x01\x15B\r"
        props = {text.index("\x01"): struct.pack("<HI", 0x6A03, 3)}
        data = _picture_data(_blip(_png("blue")))
        doc = Document(_fields(text, 0x43, props, data))
        p = next(doc.paragraphs())
        self.assertEqual(doc.warnings, [])
        self.assertEqual(p.text, "A\ufffcB")
        self.assertIsNone(p.fields[0].payload)
        self.assertEqual(p.objects[0]["width_pt"], 40)

    def test_binary_result_has_the_same_size_limit_as_instruction_data(self):
        oversized = struct.pack("<IH", 8 * 1024**2 + 1, 68)
        with self.assertRaisesRegex(Failure, "Oversized field payload"):
            Document(_addin(oversized))

    def test_nested_payload_belongs_to_the_inner_field_across_an_edit(self):
        text = "A\x13 ADDIN \x14\x13 ADDIN \x14\x01\x15\x15B\r"
        # Custom bytes may resemble a checkbox. They have no FFData schema.
        record = _record(struct.pack("<IHHH", 0xFFFFFFFF, 1 | (25 << 2), 0, 24))
        doc = Document(_addin(record, text=text), editing=True)
        saved, _ = rewrite(doc, 0, 1, "Lead")
        reopened = Document(saved)
        outer, inner = next(reopened.paragraphs()).fields
        self.assertIsNone(outer.payload)
        self.assertIsNone(inner.form)
        self.assertEqual(inner.payload, digest(record))
        self.assertEqual(render(reopened)[0].contents, "LeadB")
