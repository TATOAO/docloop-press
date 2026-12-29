"""The same bundled contracts govern convenience and batch commands."""

import os
import unittest
from copy import deepcopy
from unittest.mock import patch

from legacydoc.errors import Failure
from legacydoc.validation import (
    SUPPORTED_OPS,
    validate_ops,
    validate_request,
    validate_schema,
)

DOCUMENT = {"path": "input.doc"}
FONTSET = {"id": "sha256:" + "a" * 64, "path": "fonts"}
BLOCK = {"story": "word/document.xml", "path": "/body/p[1]"}
POSITION = {**BLOCK, "offset": 2}
FIND = {"find": "中文", "occurrence": 1, "within": BLOCK}
DELETE = {"op": "text.delete", "target": FIND}
SIDE = {"kind": "render_bundle", "pdf": {"path": "side.pdf"}}


def request(method, **params):
    interface = {"render": "renderer", "compare": "comparator"}.get(method, "editor")
    if interface != "comparator":
        params.setdefault("document", DOCUMENT)
    if method == "apply":
        params.setdefault("output", "修改稿.doc")
    return {"schema": "docloop.request/1", "id": "test", "interface": interface,
            "method": method, "params": params}


class ValidationTest(unittest.TestCase):
    def reject(self, data, code="invalid_request", index=None):
        with self.assertRaises(Failure) as failure:
            validate_request(data)
        self.assertEqual(failure.exception.code, code)
        self.assertEqual(failure.exception.op_index, index)

    def test_envelope_and_inspection(self):
        data = request("inspect", scope=BLOCK, view="canonical", detail="format")
        accepted = validate_request(data)
        self.assertEqual(accepted, data)
        self.assertIsNot(accepted["params"]["scope"], BLOCK)
        for extra in ({"id": ""}, {"deadline_ms": 0}, {"deadline_ms": True},
                      {"interface": "renderer"}, {"seed": 0.2}, {"unknown": "x"}):
            with self.subTest(extra=extra):
                self.reject({**data, **extra})
        self.reject(request("inspect", scope={"story": "body"}))
        self.reject(request("inspect", document={"path": "x.doc", "sha256": "bogus"}))
        self.reject(request("inspect", detail="markdown"))

    def test_invalid_json_scalars_include_keys_and_extensions(self):
        for value in ("a\0b", "\ud800", "\udfff", float("inf"), float("nan"), {"\ud800": 1}):
            with self.subTest(value=value):
                self.reject(request("inspect", document={**DOCUMENT, "x-a.value": value}))
        with self.assertRaises(Failure):
            validate_ops([{"op": "text.replace", "target": FIND, "args": {"text": "\ud800"}}])

    def test_normalize_integer_values_before_indexing(self):
        op = {"op": "text.delete", "target": {**BLOCK, "start": 0.0, "end": 1.0}}
        self.assertIs(type(validate_ops([op])[0]["target"]["start"]), int)
        self.assertIs(type(op["target"]["start"]), float)
        self.reject(request("apply", ops=[DELETE, {**op, "target": {**op["target"], "end": 1.5}}]),
                    index=1)
        data = request("render", outputs=["pdf", "png"], pages=[2.0, 0], dpi=96.0, fontset=FONTSET)
        params = validate_request(data)["params"]
        self.assertIs(type(params["pages"][0]), int)
        self.assertIs(type(params["dpi"]), int)

    def test_batch_render_needs_a_fontset_and_normalizes_projection(self):
        data = request("render", outputs=["pdf"], fontset=FONTSET)
        self.assertEqual(validate_request(data)["params"]["view"],
                         {"revisions": "final", "comments": False})
        self.assertNotIn("view", data["params"])
        data["params"]["view"] = {"revisions": "original", "comments": True}
        self.assertEqual(validate_request(data)["params"]["view"],
                         {"revisions": "original", "comments": False})
        for fonts in ({}, {"id": FONTSET["id"]}, {"path": "fonts"}, {**FONTSET, "path": ""}):
            self.reject(request("render", outputs=["pdf"], fontset=fonts))
            with self.assertRaises(Failure):
                validate_request(request("render", outputs=["pdf"], fontset=fonts),
                                 automatic_fonts=True)
        self.reject(request("render", outputs=["pdf"]))
        self.reject(request("render", outputs=["png"], fontset=FONTSET))
        for pages in ([], [0, 0], [True], [-1]):
            self.reject(request("render", outputs=["pdf"], fontset=FONTSET, pages=pages))
        for extra in ({"view": {"revisions": "markup", "markup_mode": "inline"}},
                      {"options": {"x-a.option": True}}, {"outputs": ["pdf", "layout"]}):
            self.reject(request("render", **{"outputs": ["pdf"], "fontset": FONTSET, **extra}),
                        "unsupported_feature")

    def test_supported_catalog_targets_and_arguments(self):
        ops = [
            {"op": "text.insert", "target": POSITION, "args": {"text": "⭐"}},
            DELETE,
            {"op": "text.replace", "target": {"start": POSITION, "end": {**POSITION, "offset": 4}},
             "args": {"text": "修改"}, "expect": {"text": "原稿"}},
            {"op": "text.replace_all", "target": None,
             "args": {"find": "item", "replace": "line", "whole_word": True}},
            {"op": "char.set", "target": FIND, "args": {"color": "aa00cc", "bold": True}},
            {"op": "para.set", "target": {**BLOCK, "start": 1, "end": 3},
             "args": {"alignment": "justify", "line_spacing": {"rule": "single"}}},
            {"op": "para.split", "target": POSITION},
            {"op": "para.insert", "target": BLOCK, "args": {"position": "before"}},
            {"op": "break.insert", "target": POSITION, "args": {"kind": "line"}},
            {"op": "table.cell_text", "target": {**BLOCK, "path": "/body/tbl[0]"},
             "args": {"row": 2, "col": 0, "text": "42"}},
        ]
        self.assertEqual({item["op"] for item in ops}, SUPPORTED_OPS)
        self.assertEqual(validate_ops(ops), ops)
        self.assertEqual(validate_request(request("apply", ops=ops))["params"]["ops"], ops)

    def test_catalog_validation_and_partial_edits(self):
        for op in (
            {"op": "text.insert", "target": FIND, "args": {"text": "hello"}},
            {"op": "text.replace", "target": FIND},
            {"op": "text.replace_all", "target": BLOCK, "args": {"find": "a", "replace": "b"}},
            {"op": "char.set", "target": FIND, "args": {"color": "auto\n"}},
            {"op": "char.set", "target": FIND, "args": {"underline": "triple"}},
            {"op": "para.set", "target": FIND, "args": {"unknown": 1}},
            {"op": "table.cell_text", "target": BLOCK, "args": {"row": -1, "col": 0, "text": ""}},
        ):
            with self.subTest(op=op):
                self.reject(request("apply", ops=[DELETE, op]), index=1)
        unsupported = {"op": "char.clear", "target": FIND}
        self.reject(request("apply", ops=[unsupported]), "unsupported_op", index=0)
        ops = [DELETE, unsupported, {**DELETE, "args": {"unknown": 1}}, DELETE]
        original = deepcopy(ops)
        checked = validate_request(request("apply", ops=ops, atomic=False))["params"]["ops"]
        self.assertEqual(validate_ops(ops, atomic=False), checked)
        self.assertEqual(ops, original)
        self.assertEqual([checked[0], checked[3]], [DELETE, DELETE])
        self.assertEqual(checked[1]["_error"]["code"], "unsupported_op")
        self.assertEqual(checked[2]["_error"]["code"], "invalid_request")
        self.assertEqual(checked[2]["_error"]["op_index"], 2)

    def test_invalid_requests_cannot_inject_private_fields_or_enable_tracking(self):
        self.reject(request("apply", ops=[]))
        self.reject(request("apply", ops=[{**DELETE, "_error": {"code": "timeout"}}],
                            atomic=False), index=0)
        self.reject(request("apply", ops=[DELETE], atomic=False,
                            track={"author": "agent", "date": "2026-01-01T00:00:00Z"}),
                    "unsupported_op")
        for output in ("../escape.doc", "name.docx", "NUL.doc", "out\\file.doc"):
            self.reject(request("apply", ops=[DELETE], output=output))

    def test_compare_checks_views_metrics_and_threshold(self):
        params = {"mode": "render", "left": SIDE, "right": {**SIDE, "view": {"revisions": "final"}}}
        data = request("compare", **params, metrics=["pixel_diff_ratio"],
                       outputs=["report.json", "index.html"], options={"x-loupe-pixel.threshold": 2})
        result = validate_request(data)["params"]
        self.assertEqual(result["left"]["view"], result["right"]["view"])
        self.assertNotIn("view", SIDE)
        self.reject(request("compare", **{**params, "right": {**SIDE, "view": {"revisions": "original"}}}))
        for value in (True, 3.5, -1, 256):
            self.reject(request("compare", **params, options={"x-loupe-pixel.threshold": value}))
        for extra in ({"metrics": ["ssim_min"]}, {"options": {"x-a.value": 0}},
                      {"outputs": ["extra.zip"]}, {"tolerance": {"position_pt": 1}}):
            self.reject(request("compare", **params, **extra), "unsupported_feature")
        docx = {"kind": "docx", "document": {"path": "a.docx"}}
        self.reject(request("compare", mode="content", left=docx, right=docx), "unsupported_feature")

    def test_bundled_schemas_and_catalog_are_independent_of_other_repositories(self):
        with patch.dict(os.environ, DOCLOOP_SPEC="unused"), patch("socket.socket.connect") as connect:
            validate_request(request("inspect"))
            validate_request(request("apply", ops=[DELETE]))
            with self.assertRaises(Failure) as failure:
                validate_schema("missing.schema.json", {})
            self.assertEqual(failure.exception.code, "environment")
            connect.assert_not_called()

    def test_inline_breaks_and_baseline_shifts(self):
        breaks = [{"op": "break.insert", "target": POSITION, "args": {"kind": kind}}
                  for kind in ("line", "page", "column")]
        ops = [*breaks, {"op": "char.set", "target": FIND, "args": {"position_pt": 1.5}}]
        self.assertEqual(validate_ops(ops), ops)
        section = {**breaks[0], "args": {"kind": "section_even"}}
        self.reject(request("apply", ops=[section]), "unsupported_op", index=0)

    def test_threshold_accepts_the_native_name_and_rejects_duplicates(self):
        params = {"mode": "render", "left": SIDE, "right": SIDE}
        options = {"x-docloop-doc.threshold": 60}
        validate_request(request("compare", **params, options=options))
        self.reject(request("compare", **params, options={**options, "x-loupe-pixel.threshold": 0}))
