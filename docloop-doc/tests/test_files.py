"""Portable input snapshots and edit barriers on independent binary fixtures."""

import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from legacydoc.errors import Failure
from legacydoc.files import output_name, parse_json, read_file, screen_doc
from tests.fixtures import document


def variables(*names):
    """Encode the parallel StwUser name and value tables."""
    def xst(text):
        raw = text.encode("utf-16-le")
        return struct.pack("<H", len(raw) // 2) + raw

    return (struct.pack("<3H", 0xFFFF, len(names), 4)
            + b"".join(xst(name) + bytes(4) for name in names)
            + b"".join(xst(f"项 {i} 🐾") for i in range(len(names))))


def extra_entry(name, kind=2):
    """Link an empty third child into the synthetic CFB root."""
    data = bytearray(document("Text\r"))
    directory = 2 * 512
    struct.pack_into("<I", data, directory + 2 * 128 + 72, 3)
    raw = (name + "\0").encode("utf-16-le")
    struct.pack_into("<64sHBBiii", data, directory + 3 * 128, raw, len(raw), kind, 1, -1, -1, -1)
    return bytes(data)


class FileTests(unittest.TestCase):
    def test_portable_output_name(self):
        for name in ("CONIN$.doc", "conout$.doc", "LPT².doc", "com¹ .copy.doc", "AUX.doc",
                     ".doc", "x.doc:private.doc", "draft\udfff.doc", "文" * 84 + ".doc", None):
            with self.subTest(name=name), self.assertRaises(Failure) as error:
                output_name(name)
            self.assertEqual(error.exception.code, "invalid_request")
        for name in ("公司合同.DOC", "conifer.doc", "COM10.doc", "文" * 83 + ".doc"):
            self.assertEqual(output_name(name), name)

    def test_json_overflow_and_duplicate_members(self):
        self.assertEqual(parse_json(b"\xef\xbb\xbf[1.5e2]"), [150])
        for data in (b"[-1e999]", b"[NaN]", b'{"fields":{"x":0,"x":1}}'):
            with self.subTest(data=data), self.assertRaises(Failure) as error:
                parse_json(data)
            self.assertEqual(error.exception.code, "invalid_request")

    def test_read_only_regular_files_with_a_stable_size(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.doc"
            path.write_bytes(b"data")
            self.assertEqual(read_file(path, 4), b"data")
            with self.assertRaises(Failure) as large:
                read_file(path, 3)
            self.assertEqual(large.exception.code, "unsupported_feature")
            with self.assertRaises(Failure) as directory:
                read_file(path.parent, 4)
            self.assertEqual(directory.exception.code, "invalid_input")
            state = path.stat()
            for changed in [SimpleNamespace(st_size=3, st_mtime_ns=state.st_mtime_ns),
                            SimpleNamespace(st_size=4, st_mtime_ns=state.st_mtime_ns + 1)]:
                with (patch("legacydoc.files.os.fstat", side_effect=[state, changed]),
                      self.assertRaises(Failure) as error):
                    read_file(path, 4)
                self.assertEqual(error.exception.code, "invalid_input")

    def test_compound_content_is_screened_before_interpretation(self):
        self.assertEqual(screen_doc(extra_entry("ObjectPool", 1))["format"], "MS-DOC")
        for name in ("MaCrOs", "VBA", "ActiveX", "\x01Ole10Native", "EncryptedPackage",
                     "\x05DigitalSignature", "ObjectPool"):
            with self.subTest(name=name), self.assertRaises(Failure) as error:
                screen_doc(extra_entry(name))
            self.assertEqual(error.exception.code, "unsupported_feature")

    def test_signed_or_unknown_variable_records_block_editing(self):
        plain = variables("Title", "作者")
        screen_doc(document("Text\r", entries={60: plain}), editing=True)
        for table in (variables("Sign"), variables("作者", "SigAgile"), variables("SIGV3"),
                      variables("Title", "title"), variables(""), plain[:-1], plain + bytes(1),
                      plain[:4] + bytes(2) + plain[6:]):
            image = document("Text\r", entries={60: table})
            with self.subTest(table=table), self.assertRaises(Failure) as error:
                screen_doc(image, editing=True)
            self.assertEqual(error.exception.code, "unsupported_feature")

    def test_edit_restrictions_and_unlocked_tracking(self):
        tracking = bytearray(616)
        tracking[5] = 0x80
        screen_doc(document("Text\r", entries={31: tracking}), editing=True)
        for offset, mask in ((6, 16), (7, 2), (7, 64), (594, 0x22), (598, 8)):
            dop = tracking.copy()
            dop[offset] |= mask
            self.check_locked(document("Text\r", entries={31: dop}))
        for mask in (4, 8):
            image = bytearray(document("Text\r"))
            image[11 * 512 + 11] |= mask  # Read-only recommendation or write reservation.
            self.check_locked(bytes(image))

    def check_locked(self, image):
        self.assertEqual(screen_doc(image)["format"], "MS-DOC")
        with self.assertRaises(Failure) as error:
            screen_doc(image, editing=True)
        self.assertEqual(error.exception.code, "unsupported_feature")
