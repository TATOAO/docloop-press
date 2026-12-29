"""Independent PDF controls for the local raster comparator."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import pypdfium2 as pdfium
from PIL import ImageChops
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject, NumberObject

from legacydoc import visual
from legacydoc.errors import Failure
from legacydoc.files import digest
from legacydoc.fonts import FontSet
from legacydoc.model import Document
from legacydoc.render import render
from tests.fixtures import controls
from tests.font_fixture import write_font
from tests.test_pdf import raster


def pdf(path, *, mark=False, first_size=(100, 100)):
    doc = PdfWriter()
    doc.add_blank_page(*first_size)
    page = doc.add_blank_page(width=100, height=100)
    if mark:
        stream = DecodedStreamObject()
        stream.set_data(b"20 55 25 10 re f")
        page.replace_contents(stream)
    doc.write(path)


class VisualTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.left = self.work / "original version.pdf"
        self.right = self.work / "修改.pdf"
        pdf(self.left)
        pdf(self.right, mark=True)

    def compare(self, **options):
        return visual.compare_pdfs(self.left, self.right, deadline=time.monotonic() + 25,
                                   **options)

    def test_self_and_localized_change(self):
        same = visual.compare_pdfs(self.left, self.left, deadline=time.monotonic() + 25)
        self.assertEqual(same["diffs"], [])
        self.assertEqual(same["metrics"]["pixel_diff_ratio"]["value"], 0)
        report = self.compare(dpi=72)
        self.assertEqual(report["view"], {"revisions": "final", "comments": False})
        self.assertEqual(report["metrics"]["pixel_diff_ratio"],
                         {"value": .0125, "n": 20_000, "per_page": [0, .025]})
        diff, = report["diffs"]
        self.assertEqual(diff["kind"], "visual.region")
        self.assertEqual(diff["right"], {"page": 1, "bbox": [20, 35, 45, 45]})
        self.assertEqual(diff["evidence"]["changed_pixels"], 250)
        self.assertEqual(set(self.work.iterdir()), {self.left, self.right})

    def test_view_threshold_and_metrics(self):
        report = self.compare(view={"revisions": "original"}, threshold=255,
                              metrics=["page_count_delta"])
        self.assertEqual(report["view"], {"revisions": "original", "comments": False})
        self.assertEqual(report["metrics"], {"page_count_delta": {"value": 0}})
        self.assertEqual(report["diffs"], [])

    def test_blank_page_removed_even_with_no_metrics(self):
        doc = PdfWriter()
        doc.add_blank_page(width=100, height=100)
        doc.write(self.right)
        report = self.compare(metrics=[])
        self.assertEqual(report["metrics"], {})
        change, = report["diffs"]
        self.assertEqual(change["kind"], "layout.page_count")
        self.assertEqual(change["left"], {"page": 1})
        self.assertIsNone(change["right"])

    def test_comparison_uses_fixed_snapshots(self):
        original = digest(self.right.read_bytes())
        run = visual._measure

        def change_input(*args):
            self.right.write_bytes(self.left.read_bytes())
            return run(*args)

        with patch.object(visual, "_measure", change_input):
            report = self.compare()
        self.assertEqual(report["right"]["sha256"], original)
        self.assertEqual(report["metrics"]["visual_region_count"]["value"], 1)

    def test_public_errors(self):
        for params, expected in [({"threshold": 256}, "invalid_request"),
                                 ({"view": "final"}, "invalid_request"),
                                 ({"dpi": 0}, "invalid_request"),
                                 ({"metrics": ["text_cer"]}, "unsupported_feature")]:
            with self.subTest(params=params), self.assertRaises(Failure) as cm:
                self.compare(**params)
            self.assertEqual(cm.exception.code, expected)
        self.right.write_bytes(b"corrupt")
        with self.assertRaises(Failure) as cm:
            self.compare()
        self.assertEqual(cm.exception.code, "invalid_input")
        self.right.unlink()
        try:
            self.right.symlink_to(self.left)
        except OSError as exc:
            # A Windows account can lack permission to create symbolic links.
            if getattr(exc, "winerror", None) != 1314:
                raise
            self.right.write_bytes(self.left.read_bytes())
            self.enterContext(patch.object(type(self.right), "is_symlink", lambda p: p == self.right))
        with self.assertRaises(Failure) as cm:
            self.compare()
        self.assertEqual(cm.exception.code, "invalid_input")

    def test_independent_of_external_cli_and_deadlines(self):
        with patch.dict(os.environ, DOCLOOP_LOUPE_PIXEL=str(self.work), PATH=""):
            self.assertEqual(self.compare()["metrics"]["visual_region_count"]["value"], 1)
        with self.assertRaises(Failure) as cm:
            visual.compare_pdfs(self.left, self.right, deadline=time.monotonic() - 1)
        self.assertEqual(cm.exception.code, "timeout")
        # Expire the time budget during the first pair, without sleeps.
        with patch("legacydoc.validation.time") as clock, self.assertRaises(Failure) as cm:
            clock.monotonic.side_effect = [0, 0, 0, 2]
            visual.compare_pdfs(self.left, self.right, deadline=1)
        self.assertEqual(cm.exception.code, "timeout")

    def test_hashes_settings_and_serialized_locations(self):
        report = self.compare(dpi=288, threshold=12)
        self.assertEqual(report, self.compare(dpi=288, threshold=12))
        self.assertEqual(report, json.loads(json.dumps(report)))
        self.assertEqual(report["x-docloop-doc.dpi"], 288)
        self.assertEqual(report["x-docloop-doc.threshold"], 12)
        self.assertEqual(set(report["metrics"]), set(visual.PIXEL_METRICS))
        self.assertEqual(report["first_divergence"], "d0")
        self.assertTrue(report["diffs"][0]["root_cause"])
        for side in ("left", "right"):
            self.assertEqual(report[side], {"sha256": digest(getattr(self, side).read_bytes()),
                                             "page_count": 2})
            self.assertEqual(report["diffs"][0][side], {"page": 1, "bbox": [20, 35, 45, 45]})

    def test_reject_damaged_measurements(self):
        report = self.compare()
        values, diffs = report["metrics"], report["diffs"]
        for fault, broken in (
            ("schema", (values, [{"id": "d0"}])),
            ("metrics", ({}, diffs)),
            ("page", (values, [{**diffs[0], "right": {**diffs[0]["right"], "page": 2}}])),
            ("region", (values, [{**diffs[0], "left": {"page": 0}}])),
        ):
            with self.subTest(fault=fault), patch.object(visual, "_measure", return_value=broken):
                with self.assertRaises(Failure) as cm:
                    self.compare()
                self.assertEqual(cm.exception.code, "internal")


def draw(path, commands, size=(100, 100), *, rotation=0, unit=1):
    doc = PdfWriter()
    page = doc.add_blank_page(*size)
    page.rotate(rotation)
    page[NameObject("/UserUnit")] = NumberObject(unit)
    stream = DecodedStreamObject()
    stream.set_data(commands)
    page.replace_contents(stream)
    doc.write(path)


class RasterTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.left = Path(tmp.name) / "left.pdf"
        self.right = Path(tmp.name) / "right.pdf"

    def compare(self, dpi=72, threshold=0):
        return visual.compare_pdfs(self.left, self.right, deadline=time.monotonic() + 25,
                                   dpi=dpi, threshold=threshold)

    def test_regions_span_horizontal_and_adjacent_changes_including_last_row(self):
        draw(self.left, b"")
        draw(self.right, b"12 90 8 5 re f 30 90 2 5 re f 45 80 2 10 re f 8 0 2 4 re f")
        result = self.compare()
        a, b = result["diffs"]
        self.assertEqual(a["left"]["bbox"], [12, 5, 47, 20])
        self.assertEqual(b["left"]["bbox"], [8, 96, 10, 100])
        self.assertEqual(a["evidence"]["changed_pixels"], 70)
        self.assertEqual(b["evidence"]["changed_pixels"], 8)
        self.assertEqual(result["metrics"]["visual_region_count"]["value"], 2)
        self.assertEqual(result["metrics"]["pixel_diff_ratio"]["value"], 78 / 10_000)
        self.assertGreater(a["severity"], b["severity"])
        with patch.object(visual, "MAX_REGIONS", 1), self.assertRaises(Failure) as cm:
            self.compare()
        self.assertEqual(cm.exception.code, "unsupported_feature")

    def test_chroma_with_equal_luminance_and_strict_threshold(self):
        # A one-code blue change leaves Pillow L unchanged.
        draw(self.left, b"0 0 0 rg 5 5 2 3 re f")
        draw(self.right, b"0 0 0.004 rg 5 5 2 3 re f")
        result = self.compare()
        self.assertEqual(result["metrics"]["pixel_diff_ratio"]["value"], 0)
        self.assertEqual(result["diffs"][0]["evidence"]["changed_pixels"], 6)
        self.assertEqual(self.compare(threshold=1)["diffs"], [])

    def test_padded_extents_clipping_and_weighted_ratio(self):
        draw(self.left, b"20 20 50 10 re f", size=(100, 40))
        draw(self.right, b"0 0 40 10 re f", size=(40, 100))
        result = self.compare()
        extent, first, second = result["diffs"]
        self.assertEqual(extent["kind"], "layout.position")
        self.assertEqual(first["left"]["bbox"], [20, 10, 70, 20])
        self.assertEqual(first["right"]["bbox"], [20, 10, 40, 20])
        self.assertIsNone(second["left"])
        self.assertEqual(second["right"]["bbox"], [0, 90, 40, 100])
        self.assertEqual(result["metrics"]["pixel_diff_ratio"]["value"], 900 / 10_000)
        self.assertEqual(result, json.loads(json.dumps(result)))
        draw(self.left, b"", size=(100, 40))
        pdf(self.right, mark=True, first_size=(100, 40))
        result = self.compare()
        self.assertEqual(result["metrics"]["page_count_delta"]["value"], 1)
        self.assertIsNone(result["diffs"][-1]["left"])
        self.assertEqual(result["metrics"]["pixel_diff_ratio"],
                         {"value": 250 / 14_000, "n": 14_000, "per_page": [0, .025]})

    def test_rotation_and_subpoint_displacement(self):
        draw(self.left, b"10 70 4 8 re f", rotation=90)
        draw(self.right, b"10.25 70 4 8 re f", rotation=90)
        result = self.compare(dpi=288)
        changes = result["diffs"]
        self.assertEqual([d["left"]["bbox"] for d in changes],
                         [[70, 10, 78, 10.25], [70, 14, 78, 14.25]])
        self.assertEqual([d["evidence"]["changed_pixels"] for d in changes], [32, 32])
        self.assertEqual(result["metrics"]["pixel_diff_ratio"]["value"], 64 / 160_000)

    def test_strips_do_not_split_a_region(self):
        draw(self.left, b"", size=(2000, 1700))
        draw(self.right, b"200 185 500 30 re f", size=(2000, 1700))
        result = self.compare()
        change, = result["diffs"]
        self.assertEqual(change["left"]["bbox"], [200, 1485, 700, 1515])
        self.assertEqual(change["evidence"]["changed_pixels"], 15_000)
        self.assertEqual(result["metrics"]["pixel_diff_ratio"]["value"], 15_000 / 3_400_000)

    def test_pixel_limit_checks_union_before_rendering(self):
        draw(self.left, b"", size=(10_000, 1))
        draw(self.right, b"", size=(1, 10_000))
        with patch.object(visual, "_raster") as render, self.assertRaises(Failure) as cm:
            self.compare()
        self.assertEqual(cm.exception.code, "unsupported_feature")
        render.assert_not_called()

    def test_reject_custom_page_units(self):
        draw(self.left, b"")
        draw(self.right, b"", unit=2)
        with self.assertRaises(Failure) as cm:
            self.compare()
        self.assertEqual(cm.exception.code, "unsupported_feature")

    def test_reject_encrypted_pdf(self):
        draw(self.left, b"")
        doc = PdfWriter()
        doc.add_blank_page(100, 100)
        doc.encrypt("test")
        doc.write(self.right)
        with self.assertRaises(Failure) as cm:
            self.compare()
        self.assertEqual(cm.exception.code, "unsupported_feature")


class DocumentVisualTest(unittest.TestCase):
    """Keep logical review state separate from the pixels in each projection."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        work = Path(temp.name)
        source = work / "source"
        source.mkdir()
        write_font(source / "regular.ttf")
        fonts = FontSet.create(work / "fonts", source)
        docs = controls()
        cls.pdfs = {}
        for revision, names in (("final", docs), ("original", ("original", "pending"))):
            params = {"outputs": ["pdf"], "view": {"revisions": revision}}
            for name in names:
                dest = work / revision / name
                result = render(Document(docs[name]), params, fonts, dest,
                                {"provenance": {}, "warnings": []})
                cls.pdfs[revision, name] = dest / result["pdf"]["path"]

    def compare(self, left, right, revision="final"):
        a, b = self.pdfs[revision, left], self.pdfs[revision, right]
        return visual.compare_pdfs(a, b, deadline=time.monotonic() + 25, view={"revisions": revision})

    def test_pending_insertion_matches_the_corresponding_plain_text_view(self):
        for view, name in (("final", "accepted"), ("original", "original")):
            result = self.compare("pending", name, view)
            self.assertEqual(result["view"], {"revisions": view, "comments": False})
            self.assertEqual(result["diffs"], [])
            self.assertEqual(result["metrics"]["pixel_diff_ratio"]["value"], 0)
        self.assertGreater(self.compare("pending", "original")["metrics"]["pixel_diff_ratio"]["value"], 0)

    def test_changed_text_inside_a_shape_is_visible_and_localized(self):
        a, b = self.pdfs["final", "shape-100"], self.pdfs["final", "shape-900"]
        for path, text in ((a, "Total 100"), (b, "Total 900")):
            with PdfReader(path, strict=True) as doc:
                self.assertIn(text, doc.pages[0].extract_text())
        with pdfium.PdfDocument(a) as left, pdfium.PdfDocument(b) as right:
            change = ImageChops.difference(raster(left, 0, 144), raster(right, 0, 144))
        self.assertIsNotNone(change.getbbox())
        result = self.compare("shape-100", "shape-900")
        regions = result["diffs"]
        self.assertTrue(regions)
        for diff in regions:
            self.assertEqual(diff["kind"], "visual.region")
            self.assertEqual(diff["left"]["page"], 0)
            self.assertEqual(diff["left"], diff["right"])
        boxes = [diff["left"]["bbox"] for diff in regions]
        union = [op(b[i] for b in boxes) for i, op in enumerate((min, min, max, max))]
        self.assertEqual(union, [v / 2 for v in change.getbbox()])
        self.assertLess(union[2] - union[0], 20)
        self.assertLess(union[3] - union[1], 20)
