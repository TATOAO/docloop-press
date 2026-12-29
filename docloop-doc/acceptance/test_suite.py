"""Offline controls for publisher downloads, document evidence and reporting."""

import hashlib
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from acceptance.extra_edits import _extra_report, _format_inverse
from acceptance.fontset import collect
from acceptance.inputs import _https, _SecureRedirect, pairs, source
from acceptance.streams import audit, raw
from acceptance.suite import _stage, totals
from acceptance.verify import _check_content, publisher
from tests.fixtures import document
from tests.test_fidelity import make_pdf


class PublicInputs(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        self.item = {"url": "https://example.invalid/file", "bytes": 6,
                     "sha256": hashlib.sha256(b"sample").hexdigest()}

    def test_pinned_cases_and_public_coverage(self):
        cases = pairs()
        self.assertEqual(len(cases), 43)
        for ext in ("doc", "pdf"):
            for field in ("url", "sha256"):
                self.assertEqual(len({case[ext][field] for case in cases.values()}), 43)
        items = list(cases.values())
        self.assertEqual(sum(c["pdf"]["pages"] for c in items), 149)
        self.assertEqual(sum("extra_ops" in c for c in items), 10)
        self.assertEqual(sum(c.get("expect_error") == "unsupported_feature" for c in items), 6)
        for case in items:
            if "expect_error" in case:
                self.assertNotIn("expected_pages", case)
                continue
            op = case["op"]
            self.assertNotEqual(op["expect"]["text"], op["args"]["text"])
            self.assertEqual(len(op["expect"]["text"]), len(op["args"]["text"]))
            self.assertTrue(case["expected_pages"])
            for page in case["expected_pages"]:
                self.assertTrue(1 <= page <= case["pdf"]["pages"])

    def test_no_download_by_default_and_no_overwrite(self):
        path = self.cache / "sample.doc"
        with patch("acceptance.inputs._download") as download:
            with self.assertRaisesRegex(ValueError, "Missing"):
                source(self.cache, "sample", "doc", self.item)
            path.write_bytes(b"tamper")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                source(self.cache, "sample", "doc", self.item, fetch=True)
            self.assertEqual(path.read_bytes(), b"tamper")
            download.assert_not_called()
            path.unlink()
            for data in (b"wrong!", b"sample+", b"sam"):
                download.return_value = data
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    source(self.cache, "sample", "doc", self.item, fetch=True)
                self.assertFalse(path.exists())

    def test_https_only_including_redirects(self):
        for url in ("http://example.invalid", "file:///folder", "https://user@example.invalid"):
            with self.assertRaises(ValueError):
                _https(url)
            with self.assertRaises(ValueError):
                _SecureRedirect().redirect_request(None, None, 301, "", {}, url)

    def test_resume_or_restart_and_recheck_cached_hash(self):
        class Response(io.BytesIO):
            def __init__(self, data, status):
                super().__init__(data)
                self.status = status

            def getheader(self, name):
                return "bytes 3-5/6"

        with patch("acceptance.inputs.build_opener") as factory:
            get = factory.return_value.open
            for ext, tail, status in (("doc", b"ple", 206), ("pdf", b"sample", 200)):
                get.side_effect = [Response(b"sam", 200), Response(tail, status)]
                path = source(self.cache, "sample", ext, self.item, fetch=True)
                self.assertEqual(path.read_bytes(), b"sample")
                self.assertEqual(get.call_args.args[0].get_header("Range"), "bytes=3-")
                self.assertEqual(source(self.cache, "sample", ext, self.item), path)
            self.assertEqual(get.call_count, 4)

    def test_font_list_matches_the_advertised_id(self):
        manifest = json.loads(Path(__file__).with_name("fonts.json").read_bytes())
        digests = [v for files in manifest["packages"].values() for v in files.values()]
        self.assertEqual(len(set(digests)), 42)
        calculated = hashlib.sha256("\n".join(sorted(digests)).encode()).hexdigest()
        self.assertEqual(manifest["fontset"], "sha256:" + calculated)

    def test_font_collection_checks_content_before_copying(self):
        manifest = {"packages": {"fixture": {"sample.ttf": self.item["sha256"]}}}
        out = self.cache / "selected"
        wrong, right = self.cache / "a", self.cache / "b"
        wrong.mkdir()
        right.mkdir()
        (wrong / "sample.ttf").write_bytes(b"wrong")
        (right / "sample.ttf").write_bytes(b"sample")
        (right / "unrelated.ttf").write_bytes(b"sample")
        with self.assertRaisesRegex(ValueError, "Missing"):
            collect([wrong], out, manifest)
        self.assertFalse(out.exists())
        collect([wrong, right], out, manifest)
        self.assertEqual(list(out.iterdir()), [out / "sample.ttf"])
        self.assertEqual((out / "sample.ttf").read_bytes(), b"sample")
        with self.assertRaises(FileExistsError):
            collect([right], out, manifest)

    def test_unmeasured_cases_remain_in_totals(self):
        row = {"failures": {}}
        with _stage(row, "inputs"):
            raise ValueError("Wrong digest")
        result = totals({"example": row, "controls": {"failures": {}}})
        self.assertEqual((result["pairs"], result["failed_pairs"], result["publisher"]), (1, 1, 0))
        self.assertTrue(result["controls_passed"])


class Evidence(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_independent_field_and_raw_story_checks(self):
        field = "\x13 SEQ count \\h\x15"
        instructions = struct.pack("<III", 0, len(field) - 1, 40) + bytes.fromhex("130c9504")
        ops = [{"op": "text.replace", "expect": {"text": "20"}, "args": {"text": "draft"}}]
        original, edited = self.root / "a.doc", self.root / "b.doc"

        def fixture(value, *, entries=None, header="Title\r"):
            return document(field + value + "\r", entries=entries or {16: instructions},
                            stories={"headers": header})

        original.write_bytes(fixture("20"))
        edited.write_bytes(fixture("draft"))
        self.assertEqual(audit(original, edited, ops)["sequence_fields"], 1)
        edited.write_bytes(fixture("draft", header="Wrong\r"))
        with self.assertRaisesRegex(ValueError, "stories"):
            audit(original, edited, ops)
        edited.write_bytes(document("draft\r", stories={"headers": "Title\r"}))
        with self.assertRaisesRegex(ValueError, "descriptors"):
            audit(original, edited, ops)
        edited.write_bytes(fixture("draft", entries={16: b"\1" + instructions[1:]}))
        with self.assertRaisesRegex(ValueError, "positions"):
            raw(edited)

    def test_insert_must_follow_the_selected_paragraph(self):
        source, saved = self.root / "a.doc", self.root / "b.doc"
        op = {"op": "para.insert", "target": {"story": "word/document.xml", "path": "/body/p[1]"},
              "args": {"position": "after", "text": "insert"}}
        source.write_bytes(document("one\rtwo\rthree\r"))
        saved.write_bytes(document("one\rtwo\rinsert\rthree\r"))
        self.assertEqual(audit(source, saved, [op])["start_scalar"], 8)
        saved.write_bytes(document("one\rinsert\rtwo\rthree\r"))
        with self.assertRaisesRegex(ValueError, "paragraph"):
            audit(source, saved, [op])

    def test_a_correct_format_report_cannot_replace_the_saved_property(self):
        where = {"story": "story", "path": "p", "start": 0, "end": 1}
        op = {"op": "char.set", "target": where, "args": {"bold": True}, "expect": {"text": "x"}}
        right = {"range": where, "properties": op["args"]}
        diff = {"kind": "format.char", "evidence": {"right": right}}
        (self.root / "report.json").write_text(json.dumps({"diffs": [diff]}))
        run = {"start": 0, "end": 1, "char": {"bold": False}}
        block = {"type": "p", "path": "p", "text": "x", "runs": [run]}
        snapshot = {"stories": [{"story": "story", "blocks": [block]}]}
        for side in ("left", "right"):
            (self.root / side).mkdir()
            (self.root / side / "inspect.json").write_text(json.dumps(snapshot))
        with self.assertRaisesRegex(ValueError, "reopened"):
            _extra_report(self.root, [op])
        run["char"]["bold"] = True
        (self.root / "right/inspect.json").write_text(json.dumps(snapshot))
        self.assertEqual(_extra_report(self.root, [op]), ["format.char"])

    def test_mixed_run_inverse_uses_changed_properties_inside_the_selection(self):
        runs = [{"start": 0, "end": 5, "char": {"bold": True, "spacing_pt": 1}},
                {"start": 5, "end": 9, "char": {"bold": True, "spacing_pt": 0}}]
        snapshot = {"stories": [{"story": "story", "blocks": [
            {"type": "p", "path": "label", "runs": runs}]}]}
        where = {"story": "story", "path": "label", "start": 3, "end": 8}
        inverse = _format_inverse(snapshot, where)
        self.assertEqual(inverse, [{"op": "char.set", "target": {**where, "start": 5},
                                    "args": {"spacing_pt": 0}}])
        self.assertEqual(_format_inverse(snapshot, {**where, "end": 5}), [])

    def test_right_range_on_an_identical_later_word_is_rejected(self):
        def item(index, text):
            where = {"story": "story", "path": "p", "start": index, "end": index + 1}
            return {"range": where, "text": text}

        wrong = {"kind": "content.replace", "evidence": {"left": item(0, "a"), "right": item(2, "b")}}
        with self.assertRaises(ValueError):
            _check_content({"diffs": [wrong]}, {("story", "p"): "a b"}, {("story", "p"): "b b"})

    def test_identical_text_does_not_hide_a_missing_line(self):
        a = make_pdf(self.root / "a.pdf", "(Test) Tj ET 14 50 30 2 re f BT")
        b = make_pdf(self.root / "b.pdf", "(Test) Tj")
        same = publisher(a, a, self.root)
        self.assertTrue(same["within_3pt"] and same["no_visual_diffs"])
        missing = publisher(a, b, self.root)
        self.assertEqual(missing["spatial_3pt_ratio"], 1)
        self.assertLess(missing["reference_ink"]["within_3pt"], 1)
        self.assertFalse(missing["within_3pt"])
        self.assertFalse(missing["no_visual_diffs"])
