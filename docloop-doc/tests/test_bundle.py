"""Test release helpers without installing the optional bundler."""

import json
import os
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from tools import bundle


class BundleTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / bundle.NAME
        self.folder.mkdir()

    def test_interpreter_license_locations_and_override(self):
        stdlib = self.root / "Lib"
        stdlib.mkdir()
        with patch.object(bundle.sysconfig, "get_path", return_value=str(stdlib)), \
                patch.object(bundle.sys, "base_prefix", str(self.root)):
            with self.assertRaisesRegex(FileNotFoundError, "--python-license"):
                bundle._license()
            windows = self.root / "LICENSE.txt"
            windows.touch()
            self.assertEqual(bundle._license(), windows)
            unix = stdlib / "LICENSE.txt"
            unix.touch()
            self.assertEqual(bundle._license(), unix)
            self.assertEqual(bundle._license(windows), windows)
            with self.assertRaises(FileNotFoundError):
                bundle._license(self.root / "absent")

    def test_manifest_points_at_relocated_executable(self):
        original = (bundle.ROOT / "docloop.impl.json").read_bytes()
        expected = json.loads(original)
        path = self.folder / "docloop.impl.json"
        for exe in ("docloop-doc", "docloop-doc.exe"):
            with self.subTest(executable=exe), patch.object(bundle, "EXECUTABLE", exe):
                expected["entry"]["run"] = ["./" + exe]
                self.assertEqual(bundle._manifest(path), expected)
                self.assertEqual(json.loads(path.read_bytes()), expected)
        self.assertEqual((bundle.ROOT / "docloop.impl.json").read_bytes(), original)

    def test_quick_start_uses_the_local_executable_on_both_shells(self):
        for exe, command in (("docloop-doc", "./docloop-doc"), ("docloop-doc.exe", r".\docloop-doc.exe")):
            with self.subTest(executable=exe), patch.object(bundle, "EXECUTABLE", exe):
                bundle._guide(self.folder)
                guide = (self.folder / "START-HERE.txt").read_text(encoding="utf-8")
                for operation in ("--help", "describe", "inspect", "render", "edit"):
                    self.assertIn(f"{command} {operation}", guide)
                self.assertIn("change/comparison/index.html", guide)

    def test_archive_has_one_root_and_preserves_relative_links(self):
        archive = self.root / "bundle.zip"
        lib = self.folder / "_internal"
        lib.mkdir()
        binary = lib / "binary"
        binary.write_bytes(b"\0bin")
        if os.name == "posix":
            binary.chmod(0o755)
            (self.folder / "current").symlink_to("_internal", target_is_directory=True)
            (self.folder / "file").symlink_to("_internal/binary")
        bundle._archive(self.folder, archive)
        with ZipFile(archive) as reader:
            self.assertEqual(reader.read("docloop-doc/_internal/binary"), b"\0bin")
            if os.name == "posix":
                mode = reader.getinfo("docloop-doc/_internal/binary").external_attr >> 16
                self.assertEqual(mode & 0o777, 0o755)
                for name, target in (("current", b"_internal"), ("file", b"_internal/binary")):
                    key = f"docloop-doc/{name}"
                    self.assertTrue(stat.S_ISLNK(reader.getinfo(key).external_attr >> 16))
                    self.assertEqual(reader.read(key), target)
                self.assertEqual(len(reader.infolist()), 3)
        with self.assertRaises(FileExistsError):
            bundle._archive(self.folder, archive)
        if os.name == "posix":
            (self.folder / "external").symlink_to("../bundle.zip")
            with self.assertRaisesRegex(ValueError, "external build link"):
                bundle._archive(self.folder, self.root / "bad.zip")
