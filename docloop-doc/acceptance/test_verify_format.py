"""False positives for format-only edits must fail even with a real pixel change."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from acceptance.formatting import _toggle, check_label, check_toggle
from tests.test_fidelity import make_pdf


def run(start, end, bold=False, color="000000"):
    return {"start": start, "end": end, "char": {"bold": bold, "color": color}}


class FormatCheck(unittest.TestCase):
    def test_split_merge_and_no_op(self):
        split = [run(0, 2), run(2, 5, True), run(5, 6)]
        self.assertEqual(_toggle([run(0, 6)], 2, 5, "bold", True), split)
        self.assertEqual(_toggle(split, 2, 5, "bold", False), [run(0, 6)])
        colors = [run(0, 2), run(2, 5, color="ABCDEF")]
        self.assertEqual(_toggle(colors, 0, 4, "bold", True),
                         [run(0, 2, True), run(2, 4, True, "ABCDEF"), run(4, 5, False, "ABCDEF")])
        for start, end, key in ((0, 4, "bold"), (0, 1, "italic"), (5, 7, "bold")):
            with self.assertRaises(ValueError):
                _toggle(split, start, end, key, True)

    def test_exact_property_evidence_and_no_unrelated_drift(self):
        paragraph = {"runs": [run(0, 2)], "text": "甲乙"}
        original = {"block": paragraph, "sections": [1]}
        saved = deepcopy(original)
        saved["block"]["runs"] = [run(0, 2, True)]
        where = {"story": "word/document.xml", "path": "/body/p[1]", "start": 0, "end": 2}
        evidence = {side: {"range": where, "text": "甲乙", "properties": {"bold": value}}
                    for side, value in (("left", False), ("right", True))}
        diff = {"kind": "format.char", "evidence": evidence}

        def verify(*diffs):
            check_toggle(original, saved, paragraph, {"diffs": diffs}, where, "甲乙", {"bold": True})

        verify(diff)
        snapshot = deepcopy(original)
        for changes in ((), (diff, diff), ({**diff, "kind": "format.para"},)):
            with self.assertRaises(ValueError):
                verify(*changes)
        saved["sections"].append(2)
        with self.assertRaisesRegex(ValueError, "inspection"):
            verify(diff)
        saved["sections"].pop()
        evidence["right"]["properties"] = {"italic": True}
        with self.assertRaisesRegex(ValueError, "evidence"):
            verify(diff)
        self.assertEqual(original, snapshot)

    def test_box_must_enclose_expected_label_on_each_side(self):
        with tempfile.TemporaryDirectory() as temp:
            left = make_pdf(Path(temp) / "a.pdf", "(AB CD) Tj")
            right = make_pdf(Path(temp) / "b.pdf", "0.4 g (AB CD) Tj")
            box = {"page": 0, "bbox": [71, 65, 89, 84]}
            visual = {"diffs": [{"left": box, "right": dict(box)}]}
            check_label(left, right, "AB", visual, [1])
            for text in ("CD", "A", "ABCD", "AB CD"):
                with self.assertRaises(ValueError):
                    check_label(left, right, text, visual, [1])
            visual["diffs"][0]["right"]["bbox"] = [93, 65, 115, 84]
            with self.assertRaisesRegex(ValueError, "outside"):
                check_label(left, right, "AB", visual, [1])
            make_pdf(right, "(AB CE) Tj")
            with self.assertRaisesRegex(ValueError, "Printed text"):
                check_label(left, right, "AB", visual, [1])

    def test_wrapped_label_requires_contiguous_disjoint_ranges_in_reading_order(self):
        with tempfile.TemporaryDirectory() as temp:
            text = "(A) Tj 0 -20 Td (B) Tj 0 -20 Td (A) Tj"
            left = make_pdf(Path(temp) / "a.pdf", text)
            right = make_pdf(Path(temp) / "b.pdf", "0.4 g " + text)

            def region(y, other=None):
                def box(top):
                    return {"page": 0, "bbox": [71, top, 82, top + 14]}
                return {"left": box(y), "right": box(y if other is None else other)}

            first, second, third = map(region, (65, 85, 105))
            check_label(left, right, "AB", {"diffs": [second, first]}, [1])
            for label, diffs in (
                ("AB", [first]),
                ("AA", [first, first]),
                ("AA", [first, third]),
                ("AB", [first, region(125)]),
                ("BA", [first, second]),
                ("A", [region(65, 105)]),
                ("ABA", [region(65, 105), second, region(105, 65)]),
            ):
                with self.subTest(label=label, diffs=diffs), self.assertRaises(ValueError):
                    check_label(left, right, label, {"diffs": diffs}, [1])
            with self.assertRaises(ValueError):
                check_label(left, right, "AB", {"diffs": [first, second]}, [1, 2])
