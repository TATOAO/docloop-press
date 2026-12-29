"""Offline controls for the independent publisher-PDF checks."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    RectangleObject,
)

from acceptance.fidelity import _align, _spatial, measure


def make_pdf(path, *contents, crop=None, rotate=0, cmap=False):
    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    if cmap:
        # Test extracted CJK text, a ligature and a full-width numeral
        # independently of the availability of CJK fonts on the test host.
        mapping = DecodedStreamObject()
        mapping.set_data(b"""begincmap
        1 begincodespacerange <00> <FF> endcodespacerange
        4 beginbfchar <41> <4E2D> <42> <6587> <43> <FB01> <44> <FF11> endbfchar
        endcmap""")
        font[NameObject("/ToUnicode")] = writer._add_object(mapping)
    for commands in contents:
        page = writer.add_blank_page(width=600, height=800)
        if crop:
            page.cropbox = RectangleObject(crop)
        page.rotate(rotate)
        page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F"): font})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F 12 Tf 72 720 Td {commands} ET".encode("ascii"))
        page.replace_contents(stream)
    writer.write(path)
    return path


class FidelityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a, self.b = Path(tmp.name) / "a.pdf", Path(tmp.name) / "b.pdf"

    def test_cjk_self_and_edit(self):
        make_pdf(self.a, "(ABCD) Tj", cmap=True)
        result = measure(self.a, self.a)
        self.assertEqual((result["reference_chars"], result["matched_chars"]), (5, 5))
        self.assertEqual(result["center_median_pt"], 0)
        self.assertEqual(result["center_p95_pt"], 0)
        self.assertEqual(result["spatial_1pt_matches"], 5)
        make_pdf(self.b, "(BBCD) Tj", cmap=True)
        edited = measure(self.a, self.b)
        self.assertEqual(edited["alnum_edits"], 1)
        self.assertEqual(edited["alnum_similarity"], 0.8)
        self.assertEqual(edited["matched_chars"], 4)
        self.assertEqual(edited["spatial_3pt_ratio"], 0.8)

    def test_large_glyph_boxes_are_flagged_and_still_compared(self):
        make_pdf(self.a, "/F 1 Tf 12 0 0 12 72 720 Tm (ABCD) Tj", cmap=True)
        make_pdf(self.b, "(ABCD) Tj", cmap=True)
        normal = measure(self.a, self.b)
        self.assertEqual(normal["reference_wide_box_chars"], 0)
        self.assertEqual(normal["candidate_wide_box_chars"], 0)
        with patch("acceptance.fidelity.raw.FPDFText_GetFontSize", return_value=0.05):
            flagged = measure(self.a, self.b)
        self.assertEqual(flagged["reference_wide_box_chars"], 5)
        self.assertEqual(flagged["pages"][0]["candidate_wide_box_chars"], 5)
        for key in ("alnum_overlap", "center_p95_pt", "spatial_3pt_ratio", "matched_chars"):
            self.assertEqual(normal[key], flagged[key])

    def test_shift_and_crop(self):
        make_pdf(self.a, "(Token42) Tj")
        make_pdf(self.b, "7 -2 Td (Token42) Tj", crop=[4, 0, 600, 798])
        result = measure(self.a, self.b)
        self.assertEqual(result["alnum_similarity"], 1)
        self.assertEqual(result["pages"][0]["size_delta_pt"], [-4, -2])
        self.assertAlmostEqual(result["center_median_pt"], 3, places=4)
        self.assertAlmostEqual(result["center_p95_pt"], 3, places=4)
        self.assertEqual(result["spatial_1pt_ratio"], 0)
        make_pdf(self.b, "(Token42) Tj", rotate=90)
        rotated = measure(self.a, self.b)
        self.assertEqual(rotated["pages"][0]["size_delta_pt"], [200, -200])
        self.assertGreater(rotated["center_median_pt"], 500)

    def test_repagination_and_trailing_blank(self):
        make_pdf(self.a, "(AB) Tj", "(C) Tj", "")
        make_pdf(self.b, "(A) Tj", "(BC) Tj")
        result = measure(self.a, self.b)
        self.assertEqual(result["alnum_overlap"], 1)
        self.assertEqual(result["alnum_edits"], 2)
        self.assertEqual(result["alnum_denominator"], 4)
        self.assertEqual(result["alnum_similarity"], 0.5)
        self.assertEqual(result["reference_coverage"], 2 / 3)
        self.assertEqual(result["candidate_coverage"], 2 / 3)
        self.assertEqual(result["spatial_1pt_ratio"], 0.25)
        self.assertIsNone(result["pages"][2]["candidate_size_pt"])
        self.assertIsNone(result["pages"][2]["alnum_similarity"])

    def test_no_character_evidence(self):
        make_pdf(self.a, "(! ?.) Tj 3 Tr (hidden) Tj 7 Tr (clip) Tj 0 Tr 800 0 Td (outside) Tj")
        make_pdf(self.b, "")
        result = measure(self.a, self.b)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["matched_chars"], 0)
        for key in ("alnum_similarity", "alnum_overlap", "center_p95_pt", "reference_coverage",
                    "spatial_3pt_ratio"):
            self.assertIsNone(result[key])
        make_pdf(self.b, "", "(extra) Tj")
        extra = measure(self.a, self.b)
        self.assertEqual(extra["alnum_similarity"], 0)
        self.assertEqual(extra["alnum_edits"], 5)
        self.assertEqual(extra["candidate_coverage"], 0)
        self.assertIsNone(extra["reference_coverage"])

    def test_spatial_pairs_are_unique_inclusive_and_order_independent(self):
        left = [(2, 2), (2, 2), (5, 0), (9, 0), (12, 2)]
        right = [(9, 0), (6, 0), (3, 2), (2, 2), (12, 2)]
        # B is exactly 1 pt away. Only one of the two As can use (2, 2).
        self.assertEqual(_spatial("AABCD", "CBXAD", left, right), (4, 4))
        right[0] = (9, 3)
        self.assertEqual(_spatial("AABCD", "CBXAD", left, right), (3, 4))
        self.assertEqual(_spatial("AABCD", "DAXBC", left, right[::-1]), (3, 4))
        self.assertEqual(_spatial("AABCD", "AABCD", left, left), (5, 5))

    def test_dense_overprints_have_a_bound(self):
        points = [(i / 1000, 0) for i in range(501)]
        self.assertEqual(_spatial("X" * 501, "X" * 501, points, points), (501, 501))
        self.assertIsNone(_spatial("X" * 501, "X" * 500, points, points[:-1]))

    def test_dense_unequal_text_keeps_exact_distance(self):
        edits, offsets = _align("A" * 10001, "A" * 10000 + "B", [], [])
        self.assertEqual(edits, 1)
        self.assertIsNone(offsets)
