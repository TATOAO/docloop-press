"""Content comparison on editor/1 snapshots, independent of the office runtime."""

import json
import os
import random
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from legacydoc.content import compare_content
from legacydoc.errors import Failure

MAIN = "word/document.xml"
LEFT, RIGHT = "a" * 64, "b" * 64


def paragraphs(*texts):
    return [{"type": "p", "path": f"/body/p[{i}]", "text": t} for i, t in enumerate(texts)]


def document(*texts):
    return {"stories": [{"story": MAIN, "blocks": paragraphs(*texts)}]}


def table(*rows, path="/body/tbl[0]"):
    children = []
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            cell = f"{path}/tr[{r}]/tc[{c}]"
            for i, text in enumerate(value if isinstance(value, list) else [value]):
                children.append({"type": "p", "path": f"{cell}/p[{i}]", "text": text})
    return {"type": "tbl", "path": path, "rows": len(rows), "cols": len(rows[0]), "children": children}


def run(start, end, **char):
    return {"start": start, "end": end, "char": char}


def sides(diff):
    return diff["evidence"]["left"], diff["evidence"]["right"]


class ContentComparisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = Path(os.getenv("DOCLOOP_SPEC", Path(__file__).resolve().parents[1] / "legacydoc/spec"))
        base = "https://docloop.invalid/schemas/"
        registry = Registry().with_resources(
            (base + name, Resource.from_contents(json.loads((spec / "schemas" / name).read_bytes())))
            for name in ("common.schema.json", "diff.schema.json")
        )
        cls.validator = Draft202012Validator({"$ref": base + "diff.schema.json#/$defs/Report"},
                                             registry=registry)
        cls.span = Draft202012Validator({"$ref": base + "common.schema.json#/$defs/SpanRange"},
                                        registry=registry)

    def compare(self, left, right, **opts):
        result = compare_content(left, right, LEFT, RIGHT, **opts)
        self.validator.validate(result)
        self.assertEqual(result["mode"], "content")
        self.assertEqual(result["left"], {"sha256": LEFT})
        self.assertEqual(result["right"], {"sha256": RIGHT})
        self.assertEqual(result["first_divergence"], "d0" if result["diffs"] else None)
        for i, diff in enumerate(result["diffs"]):
            self.assertEqual(diff["id"], f"d{i}")
            for side in sides(diff):
                if side and "range" in side:
                    self.span.validate(side["range"])
                    self.assertLessEqual(side["range"]["start"], side["range"]["end"])
        return result

    def test_identical_even_if_run_boundaries_or_file_hashes_differ(self):
        left = document("First", "", "Last")
        right = deepcopy(left)
        left["stories"][0]["blocks"][0]["runs"] = [run(0, 5, bold=True)]
        right["stories"][0]["blocks"][0]["runs"] = [run(0, 2, bold=True), run(2, 5, bold=True)]
        report = self.compare(left, right)
        self.assertFalse(report["diffs"])
        self.assertTrue(all(m["value"] == 0 for m in report["metrics"].values()))

    def test_unicode_context_and_right_hand_offsets(self):
        report = self.compare(document("🎉数额100 元，至明日"), document("🎉数额1000 元，至今日"))
        self.assertEqual(report["metrics"]["x-docloop-doc.text_changes"]["value"], 2)
        add, change = report["diffs"]
        self.assertEqual(add["kind"], "content.insert")
        self.assertEqual(change["kind"], "content.replace")
        self.assertEqual([(s["text"], s["range"]["start"], s["range"]["end"]) for s in sides(add)],
                         [("", 6, 6), ("0", 6, 7)])
        left, right = sides(change)
        self.assertEqual((left["text"], right["text"]), ("明", "今"))
        self.assertEqual(left["range"], {"story": MAIN, "path": "/body/p[0]", "start": 10, "end": 11})
        self.assertEqual(right["range"]["start"], 11)
        self.assertEqual(right["before"], "🎉数额1000 元，至")
        self.assertEqual(right["after"], "日")

    def test_sequence_alignment_and_empty_paragraphs(self):
        left, right = document("A", "B", "C", "", "D"), document("", "A", "C", "", "New", "D")
        diffs = self.compare(left, right)["diffs"]
        self.assertEqual([d["kind"] for d in diffs], ["content.insert", "content.delete", "content.insert"])
        self.assertEqual([[s["text"] if s else None for s in sides(d)] for d in diffs],
                         [[None, ""], ["B", None], [None, "New"]])
        self.assertTrue(all(d["evidence"]["unit"] == "paragraph" for d in diffs))
        self.assertEqual(sides(diffs[-1])[1]["range"]["path"], "/body/p[4]")

    def test_multiple_stories_and_repeated_text(self):
        left, right = document("copy", "copy", "copy"), document("copy", "Copy", "copy")
        header = {"type": "p", "text": "heading", "path": "/p[0]"}
        left["stories"].append({"story": "word/header1.xml", "blocks": [header]})
        x, y = self.compare(left, right)["diffs"]
        self.assertEqual(sides(x)[0]["range"]["path"], "/body/p[1]")
        self.assertEqual(sides(x)[0]["text"], "c")
        self.assertEqual(sides(y)[0]["range"]["story"], "word/header1.xml")
        self.assertIsNone(sides(y)[1])

    def test_tables_do_not_match_text_across_cells(self):
        left, right = document(), document()
        old, new = table((["a", "second"], "b")), table((["b", "a", "second"], "c"))
        nested = "/body/tbl[0]/tr[0]/tc[1]/tbl[0]"
        old["children"].append(table(("USD",), path=nested))
        new["children"].append(table(("CNY",), path=nested))
        left["stories"][0]["blocks"].append(old)
        right["stories"][0]["blocks"].append(new)
        a, b, c = self.compare(left, right)["diffs"]
        self.assertEqual(a["kind"], "content.insert")
        self.assertEqual(sides(a)[1]["range"]["path"], "/body/tbl[0]/tr[0]/tc[0]/p[0]")
        self.assertEqual(sides(b)[0]["range"]["path"], "/body/tbl[0]/tr[0]/tc[1]/p[0]")
        self.assertEqual(sides(c)[1]["range"]["path"], nested + "/tr[0]/tc[0]/p[0]")

    def test_table_structure_insert_delete_and_change(self):
        left, right = document(), document()
        right["stories"][0]["blocks"].append(table(("Name",), ("Value",)))
        for a, b in ((left, right), (right, left)):
            result = self.compare(a, b)
            self.assertEqual(result["metrics"]["x-docloop-doc.table_changes"]["value"], 1)
            self.assertEqual(result["diffs"][0]["kind"], "structure.table")
            self.assertEqual(result["metrics"]["x-docloop-doc.text_changes"]["value"], 2)
        left["stories"][0]["blocks"].append(table(("Value",)))
        structure, insert = self.compare(left, right)["diffs"]
        self.assertEqual([s["rows"] for s in sides(structure)], [1, 2])
        self.assertEqual(sides(insert)[1]["text"], "Name")

    def test_text_box_children_of_moved_paragraph(self):
        left, right = document("\ufffc"), document("inserted", "\ufffc")
        for doc, text in ((left, "Old"), (right, "New")):
            block = doc["stories"][0]["blocks"][-1]
            block["children"] = [{"type": "p", "text": text, "path": block["path"] + "/txbx[0]/p[0]"}]
        inserted, change = self.compare(left, right)["diffs"]
        self.assertEqual(inserted["kind"], "content.insert")
        self.assertEqual(change["kind"], "content.replace")
        self.assertEqual(sides(change)[0]["range"]["path"], "/body/p[0]/txbx[0]/p[0]")
        self.assertEqual(sides(change)[1]["range"]["path"], "/body/p[1]/txbx[0]/p[0]")

    def test_char_format_after_insertion_and_para_changes(self):
        left, right = document("abcde"), document("aXbcde")
        left["stories"][0]["blocks"][0].update(
            style="Normal", para={"alignment": "left", "space_after_pt": 6},
            runs=[run(0, 5, bold=False, color="123456")],
        )
        right["stories"][0]["blocks"][0].update(
            style="Heading", para={"alignment": "center", "space_after_pt": 6},
            runs=[run(0, 2, bold=False, color="123456"), run(2, 4, bold=True, color="123456"),
                  run(4, 5, bold=True, color="123456"), run(5, 6, bold=False, color="123456")],
        )
        result = self.compare(left, right)
        self.assertEqual(result["metrics"]["x-docloop-doc.format_changes"]["value"], 3)
        self.assertEqual([d["kind"] for d in result["diffs"]],
                         ["format.style", "format.para", "content.insert", "format.char"])
        self.assertEqual(sides(result["diffs"][1])[0]["properties"], {"alignment": "left"})
        a, b = sides(result["diffs"][-1])
        self.assertEqual((a["text"], b["text"]), ("bcd", "bcd"))
        self.assertEqual((a["range"]["start"], b["range"]["start"]), (1, 2))
        self.assertEqual((a["properties"], b["properties"]), ({"bold": False}, {"bold": True}))
        self.assertEqual(self.compare(left, right, formatting=False)["diffs"], [dict(result["diffs"][2], id="d0")])

    def test_projection_offsets_and_formatting(self):
        left, right = document("aZc"), document("aBc")
        left["stories"][0]["blocks"][0].update(
            map=[[0, 2, 1], [1, 6, 1], [2, 9, 1]], runs=[run(9, 10, italic=True)],
        )
        right["stories"][0]["blocks"][0].update(runs=[])
        text, fmt = self.compare(left, right)["diffs"]
        self.assertEqual(sides(text)[0]["range"], {"story": MAIN, "path": "/body/p[0]", "start": 6, "end": 7})
        self.assertEqual(sides(fmt)[0]["range"]["start"], 9)
        self.assertEqual(sides(fmt)[0]["text"], "c")

    def test_one_weight_change_across_a_replaced_character(self):
        left, right = document("第一条 正文"), document("第壹条 正文")
        left["stories"][0]["blocks"][0]["runs"] = [run(0, 3, bold=True)]
        right["stories"][0]["blocks"][0]["runs"] = [run(0, 1, bold=False), run(1, 3, bold=False)]
        with patch("legacydoc.content._MAX_CHANGES", 2):
            fmt, text = self.compare(left, right)["diffs"]
        self.assertEqual([fmt["kind"], text["kind"]], ["format.char", "content.replace"])
        self.assertEqual([s["text"] for s in sides(text)], ["一", "壹"])
        self.assertEqual([s["text"] for s in sides(fmt)], ["第一条", "第壹条"])
        self.assertEqual([s["properties"] for s in sides(fmt)], [{"bold": True}, {"bold": False}])
        self.assertEqual(self.compare(left, right, formatting=False)["diffs"], [dict(text, id="d0")])

    def test_replacement_uses_aligned_properties_or_uniform_whole_spans(self):
        for old, new in [("xyz", "abc"), ("2020", "2026 (draft)"), ("red", "蓝")]:
            with self.subTest(old=old, new=new):
                left, right = document(old), document(new)
                left["stories"][0]["blocks"][0]["runs"] = [run(0, len(old), italic=True)]
                right["stories"][0]["blocks"][0]["runs"] = [run(0, len(new), italic=False)]
                for a, b, expected in [(left, right, [old, new]), (right, left, [new, old])]:
                    changes = self.compare(a, b)["diffs"]
                    self.assertCountEqual([v["kind"] for v in changes], ["content.replace", "format.char"])
                    fmt = next(v for v in changes if v["kind"] == "format.char")
                    self.assertEqual([v["text"] for v in sides(fmt)], expected)

    def test_no_format_pairing_across_insertions_or_ambiguous_replacements(self):
        left, right = document("ab"), document("aXb")
        left["stories"][0]["blocks"][0]["runs"] = []
        right["stories"][0]["blocks"][0]["runs"] = [run(0, 3, bold=True)]
        head, insertion, tail = self.compare(left, right)["diffs"]
        self.assertEqual([head["kind"], insertion["kind"], tail["kind"]],
                         ["format.char", "content.insert", "format.char"])
        self.assertEqual([sides(v)[1]["text"] for v in (head, insertion, tail)], ["a", "X", "b"])
        right["stories"][0]["blocks"][0].update(text="xyz", runs=[run(1, 2, bold=True)])
        only, = self.compare(left, right)["diffs"]
        self.assertEqual(only["kind"], "content.replace")

    def test_inline_limit_also_counts_distinct_character_changes(self):
        left, right = document("abcde"), document("abcde")
        left["stories"][0]["blocks"][0]["runs"] = []
        right["stories"][0]["blocks"][0]["runs"] = [run(i, i + 1, bold=True) for i in (0, 2, 4)]
        with patch("legacydoc.content._MAX_CHANGES", 2), self.assertRaises(Failure) as failure:
            compare_content(left, right, LEFT, RIGHT)
        self.assertEqual(failure.exception.code, "unsupported_feature")

    def test_char_format_only_and_property_order(self):
        left, right = document("abcde"), document("abcde")
        left["stories"][0]["blocks"][0]["runs"] = []
        right["stories"][0]["blocks"][0]["runs"] = [run(1, 3, italic=True, bold=True)]
        a, b = deepcopy(left), deepcopy(right)
        result = self.compare(left, right)
        self.assertEqual(result, self.compare(left, right))
        self.assertEqual((a, b), (left, right))
        diff, = result["diffs"]
        self.assertEqual(diff["kind"], "format.char")
        self.assertEqual(sides(diff)[0]["text"], "bc")
        self.assertEqual(list(sides(diff)[1]["properties"]), ["bold", "italic"])

    def test_long_repeated_paragraph_and_bounded_context(self):
        text = "abcd" * 25_000
        left, right = document("X" + text + "Y"), document("Z" + text + "A")
        a, b = self.compare(left, right)["diffs"]
        self.assertEqual(sides(a)[0]["text"], "X")
        self.assertEqual(sides(b)[0]["range"]["start"], len(text) + 1)
        self.assertEqual(len(sides(b)[0]["before"]), 32)

    def test_random_changes_reconstruct_text_with_small_windows(self):
        rng = random.Random(47)
        with patch("legacydoc.content._WINDOW", 8):
            for _ in range(200):
                old, new = ("".join(rng.choices("abc漢😀\t", k=rng.randrange(64))) for _ in range(2))
                report = compare_content(document(old), document(new), LEFT, RIGHT)
                restored = old
                for diff in reversed(report["diffs"]):
                    a, b = sides(diff)
                    p, q = a["range"]["start"], a["range"]["end"]
                    self.assertEqual(a["text"], old[p:q])
                    self.assertEqual(b["text"], new[b["range"]["start"]:b["range"]["end"]])
                    restored = restored[:p] + b["text"] + restored[q:]
                self.assertEqual(restored, new)

    def test_excessive_changes_fail_instead_of_silent_truncation(self):
        with patch("legacydoc.content._MAX_CHANGES", 2), self.assertRaises(Failure) as failure:
            compare_content(document(), document("1", "2", "3"), LEFT, RIGHT)
        self.assertEqual(failure.exception.code, "unsupported_feature")
