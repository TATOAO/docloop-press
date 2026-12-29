"""Offline checks for the additional public-pair replay. No publisher files required."""

import io
import json
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.errors import DependencyError

from acceptance import additional
from acceptance.inputs import pairs
from legacydoc.files import digest
from tests.fixtures import document
from tests.font_fixture import write_font
from tests.test_fidelity import make_pdf


class AdditionalManifest(unittest.TestCase):
    def test_exact_order_pins_and_no_overlap_with_prior_public_pairs(self):
        manifest = additional.load_manifest()
        # Pin the ordered inventory without depending on checkout line endings.
        packed = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()
        self.assertEqual(digest(packed), "a0152b1abbcb12a6fc5920fd11cfcbb45ac5ed7bbbc5224d1ee179c4e733add5")
        cases = list(manifest["cases"].values())
        self.assertEqual(len(cases), 20)
        self.assertEqual(sum(c["pdf"]["pages"] for c in cases), 55)
        self.assertEqual(len({c["issuer"] for c in cases}), 8)
        self.assertEqual(Counter(c["language"] for c in cases),
                         {"en": 12, "zh-Hant": 6, "zh-Hans": 1, "ja": 1})
        files = [c[ext] for c in cases for ext in ("doc", "pdf")]
        self.assertEqual(sum(item["bytes"] for item in files), 3_324_892)
        previous = {c[ext]["sha256"] for c in pairs().values() for ext in ("doc", "pdf")}
        self.assertTrue(previous.isdisjoint(item["sha256"] for item in files))

    def test_post_freeze_inventory_is_fixed_and_distinct_from_both_prior_groups(self):
        manifest = additional.load_manifest(additional.POST_FREEZE)
        packed = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()
        self.assertEqual(digest(packed), "692500f081a4b020dcadccbb519034df12b25bad59b19fdbd7099eaba0353ab4")
        cases = list(manifest["cases"].values())
        self.assertEqual(len(cases), 18)
        self.assertEqual(sum(c["pdf"]["pages"] for c in cases), 30)
        self.assertEqual(len({c["issuer"] for c in cases}), 14)
        self.assertEqual(Counter(c["language"] for c in cases), {"en": 10, "zh-Hant": 5, "ja": 3})
        files = [c[ext] for c in cases for ext in ("doc", "pdf")]
        self.assertEqual(sum(item["bytes"] for item in files), 4_396_983)
        for prior in (pairs(), additional.load_manifest()["cases"]):
            hashes = {c[ext]["sha256"] for c in prior.values() for ext in ("doc", "pdf")}
            self.assertTrue(hashes.isdisjoint(item["sha256"] for item in files))
            self.assertTrue(manifest["cases"].keys().isdisjoint(prior))

    def test_after_review_selection_is_fixed_and_disjoint_from_all_development_pairs(self):
        manifest = additional.load_manifest(additional.AFTER_REVIEW)
        packed = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()
        self.assertEqual(digest(packed), "5f38d24abad08cd523bef03b31e49e1fe074cbba10dc7dc3648fa50b490e82ed")
        cases = manifest["cases"]
        self.assertEqual(len(cases), 20)
        self.assertEqual(len({c["issuer"] for c in cases.values()}), 20)
        self.assertEqual(sum(c["pdf"]["pages"] for c in cases.values()), 40)
        self.assertEqual(Counter(c["language"] for c in cases.values()),
                         {"ja": 6, "zh-Hant": 5, "en": 4, "fr": 2, "pt": 2, "pl": 1})
        files = [c[ext] for c in cases.values() for ext in ("doc", "pdf")]
        self.assertEqual(sum(item["bytes"] for item in files), 5_126_663)
        for prior in (pairs(), additional.load_manifest()["cases"],
                      additional.load_manifest(additional.POST_FREEZE)["cases"]):
            hashes = {c[ext]["sha256"] for c in prior.values() for ext in ("doc", "pdf")}
            self.assertTrue(hashes.isdisjoint(item["sha256"] for item in files))
            self.assertTrue(cases.keys().isdisjoint(prior))

    def test_invalid_public_inputs_rejected_before_any_fetch(self):
        for key, value in (("url", "http://example.invalid"), ("bytes", 1_000_001), ("sha256", "x")):
            manifest = additional.load_manifest()
            next(iter(manifest["cases"].values()))["pdf"][key] = value
            with (self.subTest(key=key), patch.object(additional, "parse_json", return_value=manifest),
                  self.assertRaises(ValueError)):
                additional.load_manifest()


class AdditionalRun(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / "cache"
        self.out = self.root / "result"
        self.fonts = self.root / "fonts"
        self.fonts.mkdir()
        write_font(self.fonts / "fixture.ttf")
        self.doc = document("Test\r")
        self.pdf = make_pdf(self.root / "ref.pdf", "(Test) Tj ET 14 50 30 2 re f BT").read_bytes()

    def _run(self, *flags):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            status = additional.main(["--cache", self.cache.as_posix(), "--out", self.out.as_posix(),
                                      "--fonts", self.fonts.as_posix(), *flags])
        summary = self.out / "summary.json"
        self.assertEqual(list(self.out.iterdir()), [summary])
        data = json.loads(summary.read_bytes())
        self.assertTrue(data["advisory"] and data["complete"])
        return status, data

    def _fixture(self):
        manifest = additional.load_manifest()
        case = {"issuer": "Example", "language": "en"}
        for ext, data in (("doc", self.doc), ("pdf", self.pdf)):
            case[ext] = {"url": f"https://example.invalid/test.{ext}",
                         "sha256": digest(data), "bytes": len(data)}
        case["pdf"]["pages"] = 1
        manifest["cases"] = {"fixture": case}
        return patch.object(additional, "load_manifest", return_value=manifest)

    def _populate(self):
        self.cache.mkdir()
        (self.cache / "fixture.doc").write_bytes(self.doc)
        (self.cache / "fixture.pdf").write_bytes(self.pdf)

    def test_offline_by_default_and_both_missing_files_reported_for_every_pair(self):
        with patch("acceptance.inputs._download") as download:
            status, data = self._run()
            download.assert_not_called()
        self.assertEqual(status, 1)
        self.assertFalse(self.cache.exists())
        self.assertEqual(data["totals"]["failed_pairs"], 20)
        self.assertEqual(data["totals"]["unmeasured"], 20)
        self.assertEqual(data["totals"]["publisher_pages"], 55)
        for row in data["cases"].values():
            self.assertEqual(set(row["failures"]), {"doc_input", "pdf_input"})
        with self.assertRaises(SystemExit):  # The first report cannot be replaced.
            self._run()

    def test_post_freeze_switch_uses_the_selected_digest_and_keeps_every_failure(self):
        with patch("acceptance.inputs._download") as download:
            status, data = self._run("--post-freeze")
            download.assert_not_called()
        self.assertEqual(status, 1)
        self.assertEqual(data["manifest_sha256"], digest(additional.POST_FREEZE.read_bytes()))
        self.assertEqual(data["selected"], list(additional.load_manifest(additional.POST_FREEZE)["cases"]))
        self.assertEqual(data["totals"]["failed_pairs"], 18)
        self.assertEqual(data["totals"]["unmeasured"], 18)

    def test_after_review_switch_preserves_offline_failures_and_rejects_mixed_sets(self):
        with patch("acceptance.inputs._download") as download:
            with self.assertRaises(SystemExit) as exc:
                self._run("--post-freeze", "--after-review")
            self.assertEqual(exc.exception.code, 2)
            self.assertFalse(self.out.exists())
            status, data = self._run("--after-review")
            download.assert_not_called()
        self.assertEqual(status, 1)
        self.assertEqual(data["manifest_sha256"], digest(additional.AFTER_REVIEW.read_bytes()))
        self.assertEqual(data["selected"], list(additional.load_manifest(additional.AFTER_REVIEW)["cases"]))
        self.assertEqual(data["totals"]["failed_pairs"], 20)
        self.assertEqual(data["totals"]["unmeasured"], 20)

    def test_missing_pdf_backend_is_recorded_and_fails_the_run(self):
        self._populate()
        with (self._fixture(), patch.object(additional, "check_pdf", side_effect=DependencyError("backend")),
              patch.object(additional, "publisher") as compare):
            status, data = self._run()
            compare.assert_not_called()
        self.assertEqual(status, 1)
        self.assertEqual(data["totals"]["render"], 1)
        self.assertEqual(data["totals"]["publisher"], 0)
        self.assertEqual(data["cases"]["fixture"]["failures"], {"publisher": "DependencyError: backend"})

    def test_fetch_requires_the_explicit_flag(self):
        with patch("acceptance.inputs._download") as download, self.assertRaises(SystemExit) as exc:
            self._run("--fet")
        self.assertEqual(exc.exception.code, 2)
        download.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_explicit_fetch_runs_real_cli_and_keeps_visual_differences_advisory(self):
        with self._fixture(), patch("acceptance.inputs._download", side_effect=[self.doc, self.pdf]):
            status, data = self._run("--fetch")
        self.assertEqual(status, 0, data)
        row = data["cases"]["fixture"]
        self.assertGreater(row["inspect"]["paragraphs"], 0)
        self.assertEqual(row["render"]["page_count"], 1)
        self.assertEqual(row["publisher"]["alnum_overlap"], 1)
        self.assertEqual(data["totals"]["pixel_identical"], 0)
        self.assertEqual((self.cache / "fixture.doc").read_bytes(), self.doc)
        self.assertEqual((self.cache / "fixture.pdf").read_bytes(), self.pdf)

    def test_bad_pdf_hash_does_not_block_doc_operations_or_trigger_a_refetch(self):
        self._populate()
        path = self.cache / "fixture.pdf"
        path.write_bytes(b"wrong")
        with self._fixture(), patch("acceptance.inputs._download") as download:
            status, data = self._run("--fetch")
            download.assert_not_called()
        self.assertEqual(status, 1)
        self.assertEqual(path.read_bytes(), b"wrong")
        self.assertEqual(data["totals"]["inspect"], 1)
        self.assertEqual(data["totals"]["render"], 1)
        self.assertEqual(data["totals"]["publisher"], 0)
        self.assertIn("SHA-256", data["cases"]["fixture"]["failures"]["pdf_input"])

    def test_encryption_is_reported_even_when_both_doc_operations_fail(self):
        writer = PdfWriter()
        writer.add_blank_page(600, 800)
        writer.encrypt("test")
        stream = io.BytesIO()
        writer.write(stream)
        self.pdf = stream.getvalue()
        self._populate()
        with (self._fixture(), patch.object(additional, "_cli", side_effect=RuntimeError("failed")),
              patch.object(additional, "publisher") as compare):
            status, data = self._run()
            compare.assert_not_called()
        self.assertEqual(status, 1)
        errors = data["cases"]["fixture"]["failures"]
        self.assertEqual(set(errors), {"inspect", "render", "publisher"})
        self.assertIn("unsupported_feature: Encrypted", errors["publisher"])

    def test_failed_inspection_cannot_hide_render_or_missing_ink(self):
        self._populate()

        def cli(out, operation, name, *args, cwd, fonts):
            self.assertEqual(list(cwd.iterdir()), [cwd / name])
            self.assertEqual((cwd / name).read_bytes(), self.doc)
            if operation == "inspect":
                raise ValueError("inspection failed")
            self.assertEqual(fonts, self.fonts)
            out.mkdir()
            candidate = make_pdf(out / "document.pdf", "(Test) Tj")
            return {
                "status": "partial", "warnings": [{"code": "test"}],
                "provenance": {"inputs": {"document": "sha256:" + digest(self.doc)},
                               "fontset": "fixture"},
                "result": {"page_count": 1, "pdf": {"sha256": digest(candidate.read_bytes())}},
            }

        with self._fixture(), patch.object(additional, "_cli", side_effect=cli):
            status, data = self._run()
        self.assertEqual(status, 1)
        row = data["cases"]["fixture"]
        self.assertEqual(set(row["failures"]), {"inspect"})
        self.assertEqual(data["totals"]["partial_renders"], 1)
        self.assertEqual(row["publisher"]["spatial_3pt_ratio"], 1)
        self.assertLess(row["publisher"]["reference_ink"]["within_3pt"], 1)
        self.assertEqual(data["totals"]["within_3pt"], 0)
