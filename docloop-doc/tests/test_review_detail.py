"""Independent raster checks for the small paired details in offline reviews."""

import base64
import hashlib
import io
import json
import math
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pypdfium2 as pdfium
from PIL import Image, ImageOps
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, RectangleObject

from legacydoc import review


def pdf(path, drawing, *, size=(200, 100), rotation=0, count=1, marked=0, crop=None):
    doc = PdfWriter()
    for n in range(count):
        page = doc.add_blank_page(*size)
        if n != marked:
            continue
        stream = DecodedStreamObject()
        stream.set_data(drawing)
        page.replace_contents(stream)
        if crop:
            page.cropbox = RectangleObject(crop)
        page.rotate(rotation)
    doc.write(path)


def region(box=(85, 54, 91, 62), page=0):
    location = {"page": page, "bbox": list(box)}
    return {"kind": "visual.region", "left": location, "right": deepcopy(location)}


def decode(data):
    with Image.open(io.BytesIO(data)) as image:
        return image.convert("RGB")


class DetailTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.left, self.right = self.work / "a.pdf", self.work / "b.pdf"

    def review(self, diffs):
        def summary(path):
            return {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

        visual = {"left": summary(self.left), "right": summary(self.right),
                  "metrics": {}, "diffs": diffs}
        expected = deepcopy(visual)
        out = self.work / f"{len(list(self.work.iterdir()))}.html"
        review.write_review(out, self.left, self.right, visual, None, "A", "B", dpi=18)
        page = out.read_text("utf-8")
        embedded = page.split('type="application/json">', 1)[1].split("</script>", 1)[0]
        data = json.loads(embedded)
        self.assertEqual(visual, expected)
        self.assertEqual(data["visual"], expected)
        self.assertIsNone(data["content"])
        return data

    def test_tiny_visual_change_on_fourth_page_at_independent_scale(self):
        pdf(self.left, b"85 38 4 8 re f", count=5, marked=3)
        pdf(self.right, b"87 38 4 8 re f", count=5, marked=3)
        data = self.review([region(page=3)])
        self.assertEqual(list(data["details"]), ["0"])
        detail = data["details"]["0"]
        self.assertEqual(detail["frame"], [56, 46, 64, 24])
        # Full-page previews are only 18 dpi. The same measured rectangle
        # has a 288 dpi crop on both sides, even without a logical edit.
        for i, png in enumerate(detail["png"]):
            page = decode(base64.b64decode(data["sides"][i]["pages"][3]["png"]))
            self.assertEqual(page.size, (50, 25))
            image = decode(base64.b64decode(png))
            self.assertEqual(image.size, (256, 96))
            ink = ImageOps.invert(image.convert("L")).getbbox()
            self.assertEqual(ink, (116 + i * 8, 32, 132 + i * 8, 64))

    def test_fractional_page_edges_and_rotation_match_full_raster(self):
        corners = (b"0 0 16 14 re f 0 90 20 19 re f "
                   b"188 2 14 16 re f 186 89 16 19 re f")
        for angle in (0, 90, 180, 270):
            pdf(self.left, corners, size=(203.5, 110.25), rotation=angle,
                crop=(1, 2, 201.37, 107.13))
            with pdfium.PdfDocument(self.left) as doc, closing(doc[0]) as page:
                w, h = page.get_size()
                with closing(page.render(scale=4)) as bitmap:
                    full = bitmap.to_pil().convert("RGB")
                for x0 in (0, w - 6):
                    for y0 in (0, h - 6):
                        with self.subTest(angle=angle, x=x0, y=y0):
                            box = [x0, y0, x0 + 6, y0 + 6]
                            frame, data = review._detail_crop(page, box)
                            x, y, width, height = (int(v * 4) for v in frame)
                            self.assertTrue(0 <= x <= full.width - width)
                            self.assertTrue(0 <= y <= full.height - height)
                            expected = full.crop((x, y, x + width, y + height))
                            self.assertIsNotNone(ImageOps.invert(expected.convert("L")).getbbox())
                            self.assertEqual(decode(data), expected)

    def test_tiny_page_and_large_page_only_allocate_a_bounded_detail(self):
        pdf(self.left, b"0 0 2 3 re f", size=(12.25, 10.75))
        with pdfium.PdfDocument(self.left) as doc, closing(doc[0]) as page:
            frame, png = review._detail_crop(page, [0, 7.75, 2, 10.75])
            self.assertEqual(frame, [0, 0, 12.25, 10.75])
            self.assertEqual(decode(png).size, (49, 43))

        pdf(self.right, b"6000 11000 20 8 re f", size=(11000, 13000))
        with pdfium.PdfDocument(self.right) as doc, closing(doc[0]) as page:
            render = page.render

            def bounded(*, scale, crop):
                # Check before allocation. A full 288 dpi bitmap would exceed 6 GiB.
                left, bottom, right, top = (math.ceil(v * scale) for v in crop)
                self.assertLessEqual(11000 * scale - left - right, 480)
                self.assertLessEqual(13000 * scale - top - bottom, 176)
                return render(scale=scale, crop=crop)

            with patch.object(page, "render", bounded):
                _, png = review._detail_crop(page, [6000, 1992, 6020, 2000])
            self.assertEqual(decode(png).size, (256, 96))

    def test_region_count_and_png_budget_are_independent_of_page_previews(self):
        for path in (self.left, self.right):
            pdf(path, b"85 38 4 8 re f")
        with pdfium.PdfDocument(self.left) as doc, closing(doc[0]) as page:
            _, one = review._detail_crop(page, region()["left"]["bbox"])
        diffs = [region() for _ in range(13)]
        self.assertEqual(len(self.review(diffs)["details"]), 10)
        with patch.object(review, "_DETAIL_BUDGET", len(one)):
            self.assertEqual(list(self.review(diffs)["details"]), ["0"])
        with patch.object(review, "_DETAIL_BUDGET", len(one) - 1):
            data = self.review(diffs)
            self.assertEqual(data["details"], {})
            self.assertTrue(all(side["pages"][0]["png"] for side in data["sides"]))

    def test_only_comparable_small_windows_are_embedded(self):
        pdf(self.left, b"", size=(100, 100))
        pdf(self.right, b"", size=(140, 100))
        different = region()
        different["right"]["bbox"][0] -= 1
        diffs = [dict(region(), kind="layout.position"), dict(region(), right=None),
                 different, region((0, 0, 99, 10)), region((1, 0, 10, 80)),
                 region((95, 1, 99, 6)), region((45, 2, 52, 8))]
        # The penultimate box abuts only the left page's edge. Its two crops
        # would show different coordinates at the same display position.
        self.assertEqual(list(self.review(diffs)["details"]), ["6"])
        self.assertEqual(self.review([])["details"], {})
