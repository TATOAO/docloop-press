"""Drive the real batch and convenience CLIs on a two-page binary Word file."""

import hashlib
import json
import os
import struct
import subprocess
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pypdfium2 as pdfium
from PIL import Image, ImageChops
from pypdf import PdfReader

from legacydoc.pdf import embedded_fonts
from legacydoc.protocol import publish
from legacydoc.validation import validate_schema
from tests.fixtures import controls, document
from tests.font_fixture import write_font
from tests.test_native import _doc
from tests.test_pdf import raster


def read(path):
    return json.loads(path.read_bytes())


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def embedded(folder):
    html = (folder / "index.html").read_text("utf-8")
    return json.loads(html.split('type="application/json">', 1)[1].split("</script>", 1)[0])


def fixture(text, family="Fixture"):
    """Set SttbfFfn to a single font in the synthetic two-stream document."""
    name = (family + "\0").encode("utf-16-le")
    ffn = struct.pack("<HHB", 1, 0, 39 + len(name)) + bytes(39) + name
    return document(text, entries={15: ffn})


def pending_changes():
    deleted = struct.pack("<HB", 0x0800, 1)
    inserted = struct.pack("<HB", 0x0801, 1)
    return document("beforeafter\r", chars=[(6, deleted), (11, inserted)])


def cli(*args):
    # Make a request for system font discovery or a sibling checkout fail.
    env = dict(os.environ, PATH="", PYTHONIOENCODING="ascii", DOCLOOP_SPEC="missing",
               DOCLOOP_DOC_FONTS="missing")
    executable = env.pop("DOCLOOP_TEST_EXE", None)
    if executable:
        if not Path(executable).is_absolute():
            raise ValueError("DOCLOOP_TEST_EXE must be an absolute path")
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
    command = [executable] if executable else [sys.executable, "-B", "-m", "legacydoc"]
    with TemporaryDirectory() if executable else nullcontext() as cwd:
        return subprocess.run([*command, *args], cwd=cwd, env=env, capture_output=True,
                              timeout=60, encoding="utf-8", check=False)


class WorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.work = Path(temp.name)
        cls.fonts = cls.work / "font set"
        cls.fonts.mkdir()
        font = cls.fonts / "fixture.ttf"
        write_font(font)
        cls.font_id = "sha256:" + hashlib.sha256(checksum(font).encode("ascii")).hexdigest()
        cls.doc = cls.work / "doc" / "fixture.doc"
        cls.doc.parent.mkdir()
        cls.original = fixture("First 2020\f\rSecond 2020\r")
        cls.doc.write_bytes(cls.original)

    def request(self, name, *args, code=0, status="ok"):
        out = self.work / name
        result = cli(*args, "--out", out)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(self.doc.read_bytes(), self.original)
        response = read(out / "response.json")
        validate_schema("common.schema.json#/$defs/Response", response)
        if code:
            self.assertEqual(list(out.iterdir()), [out / "response.json"])
            self.assertEqual(response["status"], "error")
            self.assertEqual(json.loads(result.stderr), response["error"])
        else:
            self.assertEqual(response["status"], status, response["warnings"])
            self.assertEqual(read(out / "result.json"), response["result"])
        return out, response

    def test_manifest_and_fontset(self):
        result = cli("describe")
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads(result.stdout)
        validate_schema("impl.schema.json", manifest)
        expected = read(Path(__file__).resolve().parents[1] / "docloop.impl.json")
        executable = os.environ.get("DOCLOOP_TEST_EXE")
        if executable and (Path(executable).parent / "docloop.impl.json").is_file():
            expected["entry"]["run"] = ["./" + Path(executable).name]
            self.assertEqual(read(Path(executable).parent / "docloop.impl.json"), expected)
        self.assertEqual(manifest, expected)
        result = cli("fontset", self.fonts)
        self.assertEqual(result.returncode, 0, result.stderr)
        inventory = json.loads(result.stdout)
        validate_schema("common.schema.json#/$defs/Fontset", inventory)
        self.assertEqual(inventory["id"], self.font_id)

    def test_automatic_font_discovery_is_shared_by_both_sides(self):
        source = self.work / "available"
        source.mkdir()
        for family in ("Left", "Right", "Unused"):
            write_font(source / f"{family}.ttf", family)

        def compare(flow, response, started):
            pair = [fixture("Test\r", family) for family in ("Left", "Right")]
            return flow.documents(pair, ("A", "B"), flow.out, dpi=24, html=False)

        out = self.work / "automatic"
        with (patch.dict(os.environ, DOCLOOP_DOC_FONTS=""),
              patch("legacydoc.fonts.discover", return_value=sorted(source.iterdir())) as discover):
            code, reply = publish(out, "comparator", compare)
        self.assertEqual(code, 0, reply)
        discover.assert_called_once_with()
        fontset = read(out / "fontset.json")
        self.assertEqual({f["families"][0] for f in fontset["files"]}, {"Left", "Right"})
        self.assertEqual(fontset["id"], reply["provenance"]["fontset"])

    def test_automatic_render_reports_only_genuinely_uncovered_characters(self):
        source = self.work / "two-fonts"
        source.mkdir()
        write_font(source / "preferred.ttf", "Arial")
        write_font(source / "fallback.ttf", "Unlisted", codepoints=map(ord, "甲"))
        path = self.work / "coverage.doc"
        path.write_bytes(fixture("A甲乙\r", "Arial"))

        def render(flow, response, started):
            return flow.document(self.work, "render", {"document": {"path": path.name}})

        auto, explicit = self.work / "auto", self.work / "explicit"
        with patch("legacydoc.fonts.discover", return_value=sorted(source.iterdir())) as discover:
            with patch.dict(os.environ, DOCLOOP_DOC_FONTS=""):
                code, actual = publish(auto, "renderer", render)
            with patch.dict(os.environ, DOCLOOP_DOC_FONTS=str(source)):
                other, expected = publish(explicit, "renderer", render)
        discover.assert_called_once_with()
        self.assertEqual((code, other), (0, 0))
        self.assertEqual(actual["warnings"], expected["warnings"])
        missing, = [w for w in actual["warnings"] if w.get("feature") == "x-docloop-doc.missing_glyphs"]
        self.assertEqual(missing["details"]["codepoints"], ["U+4E59"])
        self.assertEqual(actual["provenance"]["fontset"], expected["provenance"]["fontset"])
        self.assertEqual(actual["result"]["pdf"]["sha256"], expected["result"]["pdf"]["sha256"])

    def test_discovery_preserves_coverage_from_both_documents_in_one_snapshot(self):
        source = self.work / "installed"
        source.mkdir()
        write_font(source / "latin.ttf", "Arial")
        for name, text in (("Han", "甲"), ("Rare", "𠮷"), ("Other", "乙")):
            write_font(source / f"{name}.ttf", name, codepoints=map(ord, text))
        pair = [fixture("A甲\r", "Arial"), fixture("A𠮷\r", "Arial")]

        def compare(flow, response, started):
            return flow.documents(pair, ("A", "B"), flow.out, dpi=24, html=False)

        out = self.work / "coverage"
        with (patch.dict(os.environ, DOCLOOP_DOC_FONTS=""),
              patch("legacydoc.fonts.discover", return_value=sorted(source.iterdir())) as discover):
            code, reply = publish(out, "comparator", compare)
        self.assertEqual(code, 0, reply)
        discover.assert_called_once_with()
        files = read(out / "fontset.json")["files"]
        self.assertEqual({f["families"][0] for f in files}, {"Arial", "Han", "Rare"})
        for side, family in (("left", "Han"), ("right", "Rare")):
            pdf = out / side / read(out / side / "result.json")["pdf"]["path"]
            self.assertEqual(set(embedded_fonts(pdf)), {"Arial-Regular", family + "-Regular"})
        self.assertFalse(any(w.get("feature") == "x-docloop-doc.missing_glyphs" for w in reply["warnings"]))

    def test_cli_render_reproduced_by_batch_with_relative_paths(self):
        selected, first = self.request("selected", "render", self.doc, "--fonts", self.fonts,
                                       "--pages", "1", "--png", "--dpi", "96")
        params = {"document": {"path": r"doc\fixture.doc", "sha256": checksum(self.doc)},
                  "fontset": {"path": self.fonts.name, "id": self.font_id},
                  "pages": [1], "outputs": ["pdf", "png"], "dpi": 96}
        req = {"schema": "docloop.request/1", "id": "重复", "seed": 47,
               "interface": "renderer", "method": "render", "params": params}
        path = self.work / "request.json"
        path.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8-sig")
        repeated, second = self.request("batch", "run", "--request", path)
        self.assertEqual(second["id"], req["id"])
        self.assertEqual(second["provenance"]["seed"], req["seed"])
        self.assertEqual(second["provenance"]["fontset"], self.font_id)
        result = first["result"]
        self.assertEqual(result, second["result"])
        self.assertEqual(result["page_count"], 1)
        png, = result["png"]
        self.assertEqual(png["page"], 1)
        for ref in (png, result["pdf"]):
            for folder in (selected, repeated):
                self.assertEqual(checksum(folder / ref["path"]), ref["sha256"])
        pdf = selected / result["pdf"]["path"]
        self.assertEqual(PdfReader(pdf).pages[0].extract_text().strip(), "Second 2020")
        with pdfium.PdfDocument(pdf) as doc, Image.open(selected / png["path"]) as image:
            self.assertEqual(image.convert("RGB"), raster(doc, 0))

        params["fontset"]["id"] = "sha256:" + "0" * 64
        path.write_text(json.dumps(req), encoding="utf-8")
        _, failure = self.request("mismatch", "run", "--request", path, code=2)
        self.assertEqual(failure["error"]["code"], "invalid_input")

    def test_missing_face_is_reported_and_the_pdf_uses_the_supplied_font(self):
        source = self.work / "missing.doc"
        source.write_bytes(fixture("Text\r", "Fixture Missing"))
        out, response = self.request("fallback", "render", source, "--fonts", self.fonts,
                                     status="partial")
        warning, = [w for w in response["warnings"]
                    if w.get("feature") == "x-docloop-doc.font_substitution"]
        self.assertEqual(warning["code"], "environment")
        self.assertIn("Fixture Missing", warning["details"]["missing"])
        actual = embedded_fonts(out / response["result"]["pdf"]["path"])
        self.assertTrue(actual)
        self.assertEqual(actual, warning["details"]["embedded"])
        self.assertLessEqual(set(actual), set(read(out / "fontset.json")["files"][0]["postscript"]))

    def test_missing_characters_do_not_turn_an_edit_into_equality(self):
        source = self.work / "unsupported.doc"
        source.write_bytes(fixture("Test 甲\r"))
        folder, reply = self.request("glyphs", "edit", source, "--fonts", self.fonts,
                                     "--find", "甲", "--replace", "乙", status="partial")
        features = {warning.get("feature") for warning in reply["warnings"]}
        self.assertIn("x-docloop-doc.missing_glyphs", features)
        report = read(folder / "comparison/report.json")
        self.assertEqual([d["kind"] for d in report["diffs"]], ["content.replace"])
        notes = embedded(folder / "comparison")["notices"]
        self.assertTrue(any(n["important"] and "U+7532" in n["message"] for n in notes))
        self.assertTrue(any(n["important"] and "U+4E59" in n["message"] for n in notes))
        if not read(folder / "comparison/visual.json")["diffs"]:
            self.assertIn("x-docloop-doc.no_visible_change", {w["code"] for w in reply["warnings"]})

    def test_edit_and_compare_the_saved_bytes(self):
        out, response = self.request("edit", "edit", self.doc, "--fonts", self.fonts,
                                     "--find", "2020", "--replace", "2026", "--occurrence", "2",
                                     "--dpi", "144", "--output", "改后.doc")
        saved = out / "改后.doc"
        self.assertEqual(response["result"]["output"], {"path": saved.name, "sha256": checksum(saved)})
        changes = [(a, b) for a, b in zip(self.original, saved.read_bytes(), strict=True) if a != b]
        self.assertEqual(changes, [(ord("0"), ord("6"))])
        folder = out / "comparison"
        content = read(folder / "report.json")
        self.assertEqual(content["left"]["sha256"], checksum(self.doc))
        self.assertEqual(content["right"]["sha256"], checksum(saved))
        change, = content["diffs"]
        self.assertEqual(change["kind"], "content.replace")
        for side, char in (("left", "0"), ("right", "6")):
            item = change["evidence"][side]
            self.assertEqual(item["text"], char)
            self.assertEqual(item["range"], {"story": "word/document.xml",
                                             "path": "/body/p[1]", "start": 10, "end": 11})
        self.assertTrue((folder / "index.html").is_file())

        # Validate the page and region against pixels, independently of edit metadata.
        visual = read(folder / "visual.json")
        before, after = [folder / side / "document.pdf" for side in ("left", "right")]
        for pdf, year in [(before, "2020"), (after, "2026")]:
            self.assertEqual([p.extract_text().strip() for p in PdfReader(pdf).pages],
                             ["First 2020", "Second " + year])
        with pdfium.PdfDocument(before) as a, pdfium.PdfDocument(after) as b:
            self.assertEqual(raster(a, 0, 144), raster(b, 0, 144))
            diff = ImageChops.difference(raster(a, 1, 144), raster(b, 1, 144)).convert("L")
        self.assertIsNotNone(diff.getbbox())
        region, = visual["diffs"]
        self.assertEqual(region["kind"], "visual.region")
        for side in ("left", "right"):
            self.assertEqual(region[side], {"page": 1, "bbox": [v / 2 for v in diff.getbbox()]})
        self.assertEqual(region["evidence"]["changed_pixels"], sum(diff.histogram()[1:]))

        # Re-run each layer from the public command, without passing any edit instructions.
        other, _ = self.request("content", "compare", self.doc, saved, "--fonts", self.fonts,
                                "--content-only")
        self.assertEqual(read(other / "report.json"), content)
        self.assertFalse((other / "visual.json").exists())
        other, _ = self.request("visual", "compare", before, after, "--dpi", "144", "--no-html")
        self.assertEqual(read(other / "report.json"), visual)
        self.assertFalse((other / "index.html").exists())

    def test_ambiguous_edit_does_not_publish_or_compare(self):
        _, failure = self.request("ambiguous", "edit", self.doc, "--fonts", self.fonts,
                                  "--find", "2020", "--replace", "2026", code=3)
        self.assertEqual(failure["error"]["code"], "ambiguous_target")

    def test_replacing_mixed_formatting_discloses_the_inherited_style(self):
        source = self.work / "mixed.doc"
        source.write_bytes(document("old text\r", chars=[(1, struct.pack("<HB", 0x0835, 1))]))
        folder, reply = self.request("mixed", "apply", source, "--find", "old",
                                     "--replace", "longer", status="partial")
        warning, = reply["warnings"]
        self.assertEqual(warning["code"], "x-docloop-doc.replacement_format")
        self.assertEqual(warning["count"], 1)
        self.assertEqual(warning["first_anchor"],
                         {"story": "word/document.xml", "path": "/body/p[0]", "offset": 0})
        self.assertEqual(warning["details"], {"op_index": 0, "properties": ["bold"]})
        _, inspected = self.request("inherited", "inspect", folder / "edited.doc", "--detail", "format")
        block, = inspected["result"]["stories"][0]["blocks"]
        self.assertEqual(block["text"], "longer text")
        runs = [(run["start"], run["end"], run["char"]["bold"]) for run in block["runs"]]
        self.assertEqual(runs, [(0, 6, True), (6, 11, False)])

    def test_failed_comparison_discards_an_already_verified_edit(self):
        _, failure = self.request("discard", "edit", self.doc, "--fonts", self.work / "absent",
                                  "--find", "First", "--replace", "Saved", code=2)
        self.assertEqual(failure["error"]["code"], "invalid_input")
        self.assertIn("x-docloop-doc.save_method", failure["provenance"])

    def test_equal_final_pages_do_not_hide_different_revision_state(self):
        docs = controls()
        inputs = []
        for key in ("pending", "accepted"):
            path = self.work / f"review-{key}.doc"
            path.write_bytes(docs[key])
            inputs.append(path)
        folder, reply = self.request("review", "compare", *inputs, "--fonts", self.fonts,
                                     "--dpi", "48", "--no-html", status="partial")
        self.assertIn("x-docloop-doc.no_visible_change", {w["code"] for w in reply["warnings"]})
        self.assertEqual(read(folder / "visual.json")["diffs"], [])
        diff, = read(folder / "report.json")["diffs"]
        self.assertEqual(diff["kind"], "revision.delete")
        self.assertEqual(diff["evidence"]["left"]["text"], "0")
        self.assertEqual(reply["provenance"]["x-docloop-doc.comparison"]["changed_pages"], [])

    def test_inspect_and_compare_use_canonical_text_without_fonts(self):
        pending = self.work / "pending.doc"
        accepted = self.work / "accepted.doc"
        pending.write_bytes(pending_changes())
        accepted.write_bytes(document("after\r"))
        for view, projected, mapping in [("original", "before", [[0, 0, 6]]),
                                         ("final", "after", [[0, 6, 5]])]:
            folder, reply = self.request(view, "inspect", pending, "--view", view, status="partial")
            block, = reply["result"]["stories"][0]["blocks"]
            self.assertEqual(block["text"], projected)
            self.assertEqual(block["map"], mapping)
            self.assertEqual([r["type"] for r in block["revisions"]], ["del", "ins"])
            self.assertNotIn("fontset", reply["provenance"])
            self.assertFalse((folder / "fontset.json").exists())
        folder, reply = self.request("compare-revisions", "compare", pending, accepted,
                                     "--content-only", status="partial")
        self.assertNotIn("fontset", reply["provenance"])
        self.assertFalse(list(folder.rglob("*.pdf")))
        report = read(folder / "report.json")
        self.assertIn("revision.delete", [d["kind"] for d in report["diffs"]])
        block, = read(folder / "left/inspect.json")["stories"][0]["blocks"]
        self.assertEqual(block["text"], "beforeafter")
        self.assertIn("runs", block)

    def test_different_bytes_with_equal_inspections_warn(self):
        other = self.work / "unmodeled.doc"
        # Use a different physical address for the same text.
        original = self.work / "plain.doc"
        original.write_bytes(_doc((1100, "Test\r", False)))
        other.write_bytes(_doc((1200, "Test\r", False)))
        for suffix, right, status in [("self", original, "ok"), ("changed", other, "partial")]:
            out, reply = self.request("unmodeled-" + suffix, "compare", original, right,
                                      "--content-only", status=status)
            self.assertEqual(read(out / "report.json")["diffs"], [])
            expected = ["x-docloop-doc.unmodeled_difference"] if suffix == "changed" else []
            self.assertEqual([w["code"] for w in reply["warnings"]], expected)

    def test_non_atomic_operations_and_dry_run_without_fonts(self):
        ops = self.work / "operations.json"
        ops.write_text(json.dumps([
            {"op": "char.clear", "target": {"find": "First"}},
            {"op": "text.replace", "target": {"find": "First"}, "args": {"text": "Saved"}},
            {"op": "text.replace", "target": {"find": "Saved"}, "args": {"text": "Ready"}},
        ]), encoding="utf-8-sig")
        args = ("apply", self.doc, "--ops", ops, "--non-atomic")
        dry, simulated = self.request("dry", *args, "--dry-run", status="partial")
        out, applied = self.request("applied", *args, status="partial")
        self.assertFalse(list(dry.glob("*.doc")))
        self.assertIsNone(simulated["result"]["output"])
        self.assertNotIn("fontset", applied["provenance"])
        self.assertFalse((out / "fontset.json").exists())
        results = simulated["result"]["results"]
        self.assertEqual(results, applied["result"]["results"])
        self.assertEqual([op["status"] for op in results], ["skipped", "ok", "ok"])
        self.assertEqual(results[0]["error"]["code"], "unsupported_op")
        self.assertEqual((out / "edited.doc").read_bytes(), fixture("Ready 2020\f\rSecond 2020\r"))

    def test_review_distinguishes_applied_operations_from_comparison_spans(self):
        path = self.work / "non-atomic.json"
        first = {"op": "text.replace", "target": {"find": "Absent"}, "args": {"text": "Missing"}}
        second = {"op": "text.replace", "target": {"find": "First"}, "args": {"text": "Fixed"}}
        for name, ops in (("none-applied", [first]), ("one-applied", [first, second])):
            path.write_text(json.dumps(ops), encoding="utf-8")
            out, reply = self.request(name, "edit", self.doc, "--ops", path, "--fonts", self.fonts,
                                      "--non-atomic", status="partial")
            page = embedded(out / "comparison")
            skipped = page["notices"][0]
            self.assertTrue(skipped["important"])
            self.assertIn(f"Skipped 1 of {len(ops)}", skipped["message"])
            self.assertIn(reply["result"]["results"][0]["error"]["message"], skipped["message"])
            self.assertEqual(page["operations"]["applied"], len(ops) - 1)
            self.assertEqual(page["operations"]["total"], len(ops))
            if name == "one-applied":
                target, = page["operations"]["targets"]
                self.assertEqual(target["number"], 2)
                self.assertEqual(target["resolved"], reply["result"]["results"][1]["resolved"])
                self.assertEqual(page["content"]["total"], 1)
            else:
                self.assertEqual(page["content"]["total"], 0)
                self.assertEqual((out / "edited.doc").read_bytes(), self.original)
