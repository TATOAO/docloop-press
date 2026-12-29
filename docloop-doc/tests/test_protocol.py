"""The batch envelope, portable paths and all-or-error artifact publication."""

import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from legacydoc.errors import Failure
from legacydoc.protocol import batch, publish
from legacydoc.validation import validate_schema


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "request.json"

    def failure(self, out, result, code, error):
        status, response = result
        self.assertEqual(status, code, response)
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["error"]["code"], error)
        self.assertIsNone(response["result"])
        self.assertEqual(list(out.iterdir()), [out / "response.json"])
        data = (out / "response.json").read_bytes()
        self.assertEqual(json.loads(data.decode("utf-8")), response)
        validate_schema("common.schema.json#/$defs/Response", response)
        return response

    def test_malformed_requests_have_structured_errors(self):
        fields = (b'"schema":"docloop.request/1","interface":"editor","method":"inspect",'
                  b'"params":{"document":{"path":"missing.doc"}}}')
        for index, raw in enumerate([
            b"\xff", b"null", b'{"id":"a","id":"b",' + fields, rb'{"id":"\udead",' + fields,
            b'{"id":"a","seed":NaN,' + fields, b'{"interface":"editor","method":"render"}',
        ]):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                out = self.root / str(index)
                self.failure(out, batch(self.path, out), 2, "invalid_request")

    def test_invalid_document_and_identity_survive_a_bom(self):
        source = self.root / "input" / "文档.doc"
        source.parent.mkdir()
        request = {"schema": "docloop.request/1", "id": "检查", "interface": "editor",
                   "method": "inspect", "params": {"document": {"path": r"input\文档.doc"}}}
        for index, data in enumerate([b"PK\x03\x04", b"{\\rtf1 text}", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"]):
            with self.subTest(data=data):
                source.write_bytes(data)
                self.path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8-sig")
                out = self.root / str(index)
                response = self.failure(out, batch(self.path, out), 2, "invalid_input")
                self.assertEqual(response["id"], "检查")
                self.assertEqual(response["provenance"]["interface"], "editor/1")
                self.assertEqual(source.read_bytes(), data)

    def test_mismatched_hash_prevents_import(self):
        source = self.root / "source.doc"
        source.write_bytes(b"changed")
        request = {"schema": "docloop.request/1", "id": "verify", "interface": "editor",
                   "method": "inspect", "params": {"document": {"path": source.name,
                                                                "sha256": "0" * 64}}}
        self.path.write_text(json.dumps(request), encoding="utf-8")
        out = self.root / "out"
        response = self.failure(out, batch(self.path, out), 2, "invalid_input")
        self.assertIn("SHA-256", response["error"]["message"])

    def test_expiry_after_staging_discards_nested_artifacts(self):
        def expired(flow, response, started):
            (flow.out / "edited.doc").write_bytes(b"discard me")
            (flow.out / "comparison").mkdir()
            (flow.out / "comparison/report.json").write_bytes(b"{}")
            flow.deadline = started
            return {"edited": True}

        out = self.root / "out"
        self.failure(out, publish(out, "editor", expired), 4, "timeout")

    def test_copy_failure_rolls_back_the_actual_publication(self):
        def staged(flow, response, started):
            (flow.out / "edited.doc").write_bytes(b"discard me")
            (flow.out / "comparison").mkdir()
            (flow.out / "comparison/report.json").write_bytes(b"{}")
            return {"edited": True}

        out = self.root / "out"
        copy = shutil.copyfileobj
        copied = []

        def interrupted(source, target):
            copied.append(Path(target.name).name)
            if len(copied) == 2:
                target.write(source.read(1))
                raise OSError("simulated partial write")
            copy(source, target)

        with patch("legacydoc.protocol.shutil.copyfileobj", side_effect=interrupted):
            self.failure(out, publish(out, "editor", staged), 1, "environment")
        self.assertEqual(len(copied), 3)
        self.assertEqual(copied[-1], "response.json")

    def test_nonempty_and_linked_destinations_are_never_reused(self):
        empty = self.root / "empty"
        empty.mkdir()
        linked = self.root / "linked"
        try:
            linked.symlink_to(empty, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # Windows restricts creating symlinks without Developer Mode.
            linked.mkdir()
            is_link = Path.is_symlink
            self.enterContext(patch.object(Path, "is_symlink", lambda p: p == linked or is_link(p)))
        old = self.root / "old"
        old.mkdir()
        artifact = old / "response.json"
        artifact.write_bytes(b"previous")
        for out in (linked, old, artifact):
            with self.subTest(out=out), self.assertRaises(Failure) as caught:
                batch(self.path, out)
            self.assertEqual(caught.exception.code, "invalid_request")
        self.assertEqual(artifact.read_bytes(), b"previous")
        self.assertEqual(list(empty.iterdir()), [])
