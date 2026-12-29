"""Exercise the installed module, source script and protocol helpers."""

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from legacydoc import protocol
from legacydoc.__main__ import _parse
from legacydoc.errors import Failure
from legacydoc.validation import SUPPORTED_OPS, remaining, validate_schema


class EntryTest(unittest.TestCase):
    def test_round_trip_budget_and_explicit_deadlines(self):
        for args, expected in [
            (["render", "a.doc"], 120_000),
            (["apply", "a.doc", "--ops", "edit.json"], 120_000),
            (["edit", "a.doc", "--ops", "edit.json"], 300_000),
            (["compare", "a.doc", "b.doc"], 300_000),
        ]:
            command = ["legacydoc", *args, "--out", "results"]
            with patch.object(sys, "argv", command):
                self.assertEqual(_parse().deadline_ms, expected)
            with patch.object(sys, "argv", [*command, "--deadline-ms", "5000"]):
                self.assertEqual(_parse().deadline_ms, 5000)
        self.assertEqual(protocol.envelope("apply", {})["deadline_ms"], 120_000)
        self.assertIsNone(remaining(None))
        with patch("legacydoc.validation.time.monotonic", return_value=12.5):
            self.assertEqual(remaining(15), 2.5)
            with self.assertRaises(Failure) as error:
                remaining(12.5)
            self.assertEqual(error.exception.code, "timeout")

    def test_manifest_command_and_script(self):
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / "docloop.impl.json").read_bytes())
        validate_schema("impl.schema.json", manifest)
        self.assertEqual(manifest, protocol.MANIFEST)
        executable, *args = manifest["entry"]["run"]
        self.assertEqual(executable, "python")
        self.assertEqual(set(protocol.OPS), SUPPORTED_OPS)
        self.assertEqual(set(protocol.catalog()), SUPPORTED_OPS)
        # Run without a package manager, other repositories or external tools.
        with TemporaryDirectory() as temp:
            env = dict(os.environ, PATH="", DOCLOOP_SPEC=temp)
            for command, cwd in [(args, root), (["-B", root / "doc.py"], temp)]:
                result = subprocess.run([sys.executable, *command, "describe"], check=True,
                                        cwd=cwd, env=env, capture_output=True, timeout=20)
                self.assertEqual(json.loads(result.stdout), manifest)
                self.assertEqual(result.stderr, b"")

    def test_help_version_and_description_do_not_load_runtime_dependencies(self):
        root = Path(__file__).resolve().parents[1]
        for command in ("--help", "--version", "describe"):
            result = subprocess.run([sys.executable, "-B", "-S", "-m", "legacydoc", command],
                                    cwd=root, check=True, capture_output=True, timeout=20)
            self.assertEqual(result.stderr, b"")
            if command == "--version":
                self.assertIn(protocol.MANIFEST["version"], result.stdout.decode("utf-8"))

    def test_protocol_helpers(self):
        params = {"document": {"path": "one.doc"}, "outputs": ["pdf"]}
        env = protocol.envelope("render", params)
        self.assertEqual(env["interface"], "renderer")
        with self.assertRaises(Failure):
            protocol.check_request(env)
        self.assertEqual(protocol.check_request(env, automatic_fonts=True)["outputs"], ["pdf"])
        reply = protocol.response(env)
        self.assertEqual(reply["id"], env["id"])
        reply["error"] = Failure("invalid_request", "Missing fonts").as_dict()
        finished = protocol.finish(reply, None, time.monotonic())
        self.assertTrue(protocol.validator("common.Response").is_valid(finished))
        with self.assertRaises(Failure) as error:
            protocol.validate("common.Response", {"status": "ok"}, result=True)
        self.assertEqual(error.exception.code, "internal")

    def test_platform_names(self):
        for system, machine, tag in [("Darwin", "arm64", "macos-arm64"),
                                     ("Windows", "AMD64", "windows-x64"),
                                     ("Windows", "ARM64", "windows-arm64"),
                                     ("Linux", "aarch64", "linux-arm64"),
                                     ("Linux", "x86_64", "linux-x64")]:
            with (patch("platform.system", return_value=system),
                  patch("platform.machine", return_value=machine)):
                host = protocol.response({})["provenance"]["host"]
                self.assertEqual(host["platform"], tag)

    def test_operation_limit_kept_in_script_and_batch(self):
        op = {"op": "text.delete", "target": {"find": "abc"}}
        params = {"document": {"path": "one.doc"}, "output": "two.doc", "ops": [op] * 501}
        with self.assertRaises(Failure) as error:
            protocol.check_ops(params)
        self.assertEqual(error.exception.code, "unsupported_feature")
        with self.assertRaises(Failure) as error:
            protocol.check_request(protocol.envelope("apply", params))
        self.assertEqual(error.exception.code, "unsupported_feature")
