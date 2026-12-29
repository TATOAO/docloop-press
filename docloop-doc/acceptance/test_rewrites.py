"""Negative controls for the optional full rewrite audit."""

import unittest
from copy import deepcopy

from acceptance.rewrites import _format_check, _jobs, _restyle

ADDRESS = {"story": "word/document.xml", "path": "/body/p[0]", "start": 1, "end": 3}
ORIGINAL = {"op": "text.replace", "target": {"find": "bc"},
            "expect": {"text": "bc"}, "args": {"text": "BC"}}
NORMAL = {"color": "auto", "underline": "none"}
CHANGED = {"color": "A34787", "underline": "single"}


def _run(start, end, char):
    return {"start": start, "end": end, "char": char}


def _source():
    return {"stories": [{"story": ADDRESS["story"], "blocks": [
        {"type": "p", "path": ADDRESS["path"], "text": "abcd", "runs": [_run(0, 4, NORMAL)],
         "para": {"alignment": "right", "space_after_pt": 0}},
        {"type": "p", "path": "/body/p[1]", "text": "untouched"},
    ]}]}


def _report(kind, where, props, replacement):
    return {"diffs": [{"kind": kind, "evidence": {
        "left": {"range": where, "properties": props},
        "right": {"range": where, "properties": replacement},
    }}]}


class RewriteAuditTests(unittest.TestCase):
    def test_jobs_keep_the_same_target_and_table_indices(self):
        table = {**ORIGINAL, "op": "table.cell_text", "target": {"path": "/body/tbl[0]"},
                 "args": {"row": 2, "col": 1, "text": "BC"}}
        jobs = dict(_jobs(table, ADDRESS))
        self.assertEqual(jobs["growth"], {**table, "args": {"row": 2, "col": 1, "text": "BC (v2)"}})
        self.assertEqual(table["args"]["text"], "BC")
        for key in ("char", "para"):
            self.assertEqual(jobs[key]["target"], ADDRESS)
            self.assertEqual(jobs[key]["expect"], ORIGINAL["expect"])

    def test_character_run_prediction_preserves_interior_styles_and_merges_neighbors(self):
        bold = dict(NORMAL, bold=True)
        runs = [_run(0, 2, NORMAL), _run(2, 3, bold), _run(3, 4, NORMAL), _run(4, 6, CHANGED)]
        self.assertEqual(_restyle(runs, 1, 4, CHANGED), [
            _run(0, 1, NORMAL), _run(1, 2, CHANGED), _run(2, 3, dict(CHANGED, bold=True)), _run(3, 6, CHANGED),
        ])

    def test_inspection_detects_collateral_change_even_when_report_looks_correct(self):
        op = dict(_jobs(ORIGINAL, ADDRESS))["char"]
        before, after = _source(), _source()
        report = _report("format.char", ADDRESS, NORMAL, CHANGED)
        after["stories"][0]["blocks"][0]["runs"] = [_run(0, 1, NORMAL), _run(1, 3, CHANGED), _run(3, 4, NORMAL)]
        _format_check(before, after, op, report)
        after["stories"][0]["blocks"][1]["text"] = "wrong"
        with self.assertRaisesRegex(ValueError, "inspection"):
            _format_check(before, after, op, report)
        self.assertEqual(before, _source())

    def test_paragraph_evidence_omits_unchanged_alignment_and_covers_whole_paragraph(self):
        op = dict(_jobs(ORIGINAL, ADDRESS))["para"]
        before = _source()
        after = deepcopy(before)
        after["stories"][0]["blocks"][0]["para"].update(op["args"])
        report = _report("format.para", dict(ADDRESS, start=0, end=4), {"space_after_pt": 0}, {"space_after_pt": 7.5})
        _format_check(before, after, op, report)
        for change in ({"range": ADDRESS}, {"properties": op["args"]}, {"properties": {}}):
            bad = deepcopy(report)
            bad["diffs"][0]["evidence"]["right"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                _format_check(before, after, op, bad)
