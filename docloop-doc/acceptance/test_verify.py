"""Positive and deliberately incorrect publisher, re-open and pixel controls."""
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from acceptance.ink import _covered, coverage
from acceptance.verify import (
    _check_content,
    _check_visual,
    _one_edit,
    _printed_pages,
    _requested_range,
    _standalone,
)
from tests.test_fidelity import make_pdf

KEY = ("word/document.xml", "/body/p[1]")
WHERE = {"story": KEY[0], "path": KEY[1], "start": 4, "end": 8}


class PublishedPairTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.left, self.right = Path(tmp.name) / "left.pdf", Path(tmp.name) / "right.pdf"

    def test_directional_ink_includes_lines_and_missing_pages(self):
        item = "(Text) Tj ET 100 120 220 4 re f BT"
        make_pdf(self.left, item, "(More) Tj")
        make_pdf(self.right, item)
        ink = coverage(self.left, self.right)
        self.assertGreater(ink["reference"]["pixels"], 3000)
        self.assertLess(ink["reference"]["within_1pt"], 1)
        self.assertEqual(ink["candidate"]["within_1pt"], 1)
        self.assertEqual(ink["pages"][1]["reference"]["within_3pt"], 0)
        self.assertIsNone(ink["pages"][1]["candidate"]["within_3pt"])

    def test_ink_radius_in_points_and_no_edge_wrapping(self):
        mask = Image.new("L", (22, 30))
        mask.putpixel((0, 0), 255)
        for offset in (0, 1, 2, 3, 4, 5, 6, 7, 21):
            peer = Image.new("L", (24, 22))
            peer.putpixel((offset, offset), 255)
            self.assertEqual(_covered(mask, peer), (1, int(offset <= 2), int(offset <= 6)))

    def test_all_printed_occurrences_including_shared_footer(self):
        make_pdf(self.left, "(A 2020) Tj", "(B 2020) Tj")
        make_pdf(self.right, "(A 2026) Tj", "(B 2026) Tj")
        self.assertEqual(_printed_pages(self.left, self.right, "2020", "2026"), [1, 2])
        with self.assertRaises(ValueError):
            _printed_pages(self.left, self.left, "2020", "2026")
        make_pdf(self.right, "(A 2026) Tj", "(X 2026) Tj")
        with self.assertRaises(ValueError):
            _printed_pages(self.left, self.right, "2020", "2026")

    def test_address_is_independent_of_reported_occurrence(self):
        footer = ("word/footer1.xml", "/p[0]")
        original = {KEY: "20202020", footer: "2020"}
        target = {"find": "2020", "occurrence": 2}
        op = {"op": "text.replace", "target": target, "expect": {"text": "2020"},
              "args": {"text": "2026"}}
        self.assertEqual(_requested_range(original, op), WHERE)
        with self.assertRaises(ValueError):
            _one_edit(original, {**original, KEY: "20262020"}, WHERE, "2020", "2026")
        del target["occurrence"]
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            _requested_range(original, op)
        target["within"] = {"story": footer[0]}
        self.assertEqual(_requested_range(original, op),
                         {"story": footer[0], "path": footer[1], "start": 0, "end": 4})
        target["occurrence"] = 2
        with self.assertRaises(ValueError):
            _requested_range(original, op)

    def test_literal_range_uses_doctext_offsets_after_crlf_and_hyphens(self):
        typed = "A\r\nB\u2011C\u00adD"
        op = {"op": "text.replace", "target": {"find": typed},
              "expect": {"text": typed}, "args": {"text": "new"}}
        self.assertEqual(_requested_range({KEY: ".A\vB\x1eC\x1fD."}, op),
                         {**WHERE, "start": 1, "end": 8})

    def test_table_selector_checks_the_requested_cell(self):
        key = (KEY[0], "/body/tbl[1]/tr[2]/tc[3]/p[0]")
        original = {key: "甲"}
        op = {"op": "table.cell_text", "target": {"story": key[0], "path": "/body/tbl[1]"},
              "expect": {"text": "甲"}, "args": {"row": 2, "col": 3, "text": "乙"}}
        self.assertEqual(_requested_range(original, op),
                         {"story": key[0], "path": key[1], "start": 0, "end": 1})
        op["args"]["col"] = 1
        with self.assertRaisesRegex(ValueError, "cell"):
            _requested_range(original, op)

    def test_distinguishes_unrelated_edits_and_false_evidence(self):
        before, after = {KEY: "ABC 2020"}, {KEY: "ABC 2026"}
        _one_edit(before, after, WHERE, "2020", "2026")
        with self.assertRaises(ValueError):
            _one_edit(before, {KEY: "ABC 2026!"}, WHERE, "2020", "2026")
        address = {**WHERE, "start": 7}
        hunk = {"kind": "content.replace", "evidence": {
            "left": {"range": address, "text": "0"},
            "right": {"range": address, "text": "6"}}}
        _check_content({"diffs": [hunk]}, before, after)
        for changes in ([], [hunk, hunk], [dict(hunk, kind="format.char")]):
            with self.assertRaises(ValueError):
                _check_content({"diffs": changes}, before, after)
        stale = deepcopy(hunk)
        stale["evidence"]["right"]["text"] = "9"
        with self.assertRaises(ValueError):
            _check_content({"diffs": [stale]}, before, after)

    def test_expected_pages_match_regions_and_pixel_ratios(self):
        diff = {"kind": "visual.region", "left": {"page": 1}, "right": {"page": 1},
                "evidence": {"changed_pixels": 5}}
        visual = {"diffs": [diff], "metrics": {"pixel_diff_ratio": {"per_page": [0, 0.01]}}}
        _check_visual(visual, [2])
        with self.assertRaises(ValueError):
            _check_visual(visual, [1])
        visual["metrics"]["pixel_diff_ratio"]["per_page"][0] = 0.2
        with self.assertRaises(ValueError):
            _check_visual(visual, [2])

    def test_compare_restarts_with_only_renamed_doc_inputs(self):
        out = self.left.parent
        source = out / "draft.doc"
        source.write_bytes(b"original")
        stored = out / "edit/comparison"
        paths = ("report.json", "visual.json", "left/inspect.json", "right/inspect.json",
                 "left/document.pdf", "right/document.pdf")
        for folder in (stored, out / "standalone"):
            for name in paths:
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(name.encode())
        (out / "edit/edited.doc").write_bytes(b"modified")

        def run(dest, command, left, right, *args, cwd, fonts):
            self.assertEqual(dest, out / "standalone")
            self.assertEqual((command, args), ("compare", ("--no-html", "--dpi", 192)))
            self.assertEqual(set(cwd.iterdir()), {cwd / left, cwd / right})
            self.assertEqual((cwd / left).read_bytes(), b"original")
            self.assertEqual((cwd / right).read_bytes(), b"modified")
            self.assertFalse({left, right} & {"draft.doc", "edited.doc"})

        with patch("acceptance.verify._cli", side_effect=run):
            self.assertEqual(set(_standalone(source, out, 192)), set(paths))
            for name in paths:
                path = out / "standalone" / name
                path.write_bytes(b"stale")
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                    _standalone(source, out, 192)
                path.write_bytes(name.encode())


if __name__ == "__main__":
    unittest.main()
