"""Exercise font selection against generated mixtures of faces and collections."""

import hashlib
import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import reportlab
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont
from pypdf import PdfReader

from errors import Failure
from fontset import Fontset
from test_press import ENTRY, FAMILY, ROOT, SAMPLE, hash_file, write_docx

VERA = Path(reportlab.__file__).parent / "fonts"


def synthetic(family, *, cff=False, flags=0, postscript=None):
    builder = FontBuilder(1000, isTTF=not cff)
    glyphs = [".notdef", "A"]
    builder.setupGlyphOrder(glyphs)
    builder.setupCharacterMap({65: "A"})
    if cff:
        chars = {name: T2CharStringPen(500, None).getCharString() for name in glyphs}
        builder.setupCFF(family, {}, chars, {})
    else:
        builder.setupGlyf({name: TTGlyphPen(None).glyph() for name in glyphs})
    builder.setupHorizontalMetrics({name: (500, 0) for name in glyphs})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": family, "styleName": "Regular", "psName": postscript or family})
    builder.setupOS2(fsType=flags)
    builder.setupPost()
    return builder.font


class FontsetTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.fonts = self.work / "fonts"
        self.fonts.mkdir()

    def fontset_id(self):
        digests = sorted(hash_file(file) for file in self.fonts.iterdir())
        return "sha256:" + hashlib.sha256("\n".join(digests).encode("ascii")).hexdigest()

    def render(self, family, expected, code=0):
        write_docx(self.work / "input.docx", SAMPLE.replace(FAMILY, family))
        request = {"schema": "docloop.request/1", "id": "mixed", "interface": "renderer",
                   "method": "render", "params": {"document": {"path": "input.docx"},
                   "fontset": {"path": "fonts", "id": expected}, "outputs": ["pdf"]}}
        path = self.work / "request.json"
        path.write_text(json.dumps(request), encoding="utf-8")
        out = self.work / "out"
        out.mkdir()
        process = subprocess.run([*ENTRY, "run", "--request", path, "--out", out], cwd=ROOT, timeout=30)
        response = json.loads((out / "response.json").read_text("utf-8"))
        self.assertEqual(process.returncode, code, response)
        return response

    def test_mixed_directory(self):
        shutil.copyfile(VERA / "VeraIt.ttf", self.fonts / "first.TTF")
        collection = TTCollection()
        collection.fonts = [TTFont(VERA / file) for file in ("VeraBd.ttf", "Vera.ttf")]
        ttc = self.fonts / "collection.ttc"
        collection.save(ttc)
        synthetic("CFF", cff=True).save(self.fonts / "single.OTF")
        collection.fonts = [synthetic("CFFCollection", cff=True)]
        collection.save(self.fonts / "collection.otc")
        expected = self.fontset_id()
        response = self.render(FAMILY.swapcase(), expected)
        self.assertEqual(response["status"], "ok", response)
        self.assertEqual(response["provenance"]["fontset"], expected)
        self.assertEqual(response["provenance"]["x-press-py.fonts"], [
            {"index": 1, "postscript": "BitstreamVeraSans-Roman", "sha256": hash_file(ttc)}])
        page = PdfReader(self.work / "out/document.pdf").pages[0]
        self.assertIn("First café", page.extract_text())
        fonts = [font.get_object()["/BaseFont"] for font in page["/Resources"]["/Font"].values()]
        self.assertEqual(len(fonts), 1)
        self.assertIn("BitstreamVeraSans-Roman", fonts[0])

    def test_changed_unused_file(self):
        shutil.copyfile(VERA / "Vera.ttf", self.fonts / "font.ttf")
        cff = self.fonts / "other.otf"
        synthetic("CFF", cff=True).save(cff)
        expected = self.fontset_id()
        synthetic("ChangedCFF", cff=True).save(cff)
        response = self.render(FAMILY, expected, code=2)
        self.assertEqual(response["error"]["code"], "invalid_input")

    def test_changed_after_indexing(self):
        path = self.fonts / "font.ttf"
        shutil.copyfile(VERA / "Vera.ttf", path)
        fonts = Fontset(self.fonts, self.fontset_id(), self.fail, time.monotonic() + 10)
        self.assertEqual(fonts.provenance(), [])
        shutil.copyfile(VERA / "VeraBd.ttf", path)
        with self.assertRaisesRegex(Failure, "changed after verification"):
            fonts.select(FAMILY)

    def test_unsupported_face(self):
        synthetic("Unavailable", cff=True).save(self.fonts / "font.otf")
        shutil.copyfile(VERA / "Vera.ttf", self.fonts / "regular.ttf")
        response = self.render("Unavailable", self.fontset_id())
        self.assertEqual(response["status"], "partial")
        self.assertIn("TrueType", response["warnings"][0]["message"])
        self.assertIn(FAMILY, response["warnings"][0]["message"])

    def test_duplicate_postscript_name_does_not_block_other_faces(self):
        synthetic("First", postscript="SharedPS").save(self.fonts / "first.ttf")
        synthetic("Second", postscript="SharedPS").save(self.fonts / "second.ttf")
        synthetic("Third").save(self.fonts / "third.ttf")
        fonts = Fontset(self.fonts, self.fontset_id(), self.fail, time.monotonic() + 10)
        self.assertEqual(fonts.select("First").face.name, b"SharedPS")
        self.assertIsNone(fonts.load(fonts.by_name["second"][0]))
        self.assertEqual(fonts.select("Third").face.name, b"Third")

    def test_restricted(self):
        for flag in (0x0002, 0x0100, 0x0200):
            synthetic(f"Blocked{flag}", flags=flag).save(self.fonts / f"{flag}.ttf")
        response = self.render("Blocked2", self.fontset_id(), code=3)
        self.assertEqual(response["error"]["code"], "unsupported_feature")
        self.assertIn("permission", response["error"]["message"])
        self.assertFalse((self.work / "out/document.pdf").exists())
