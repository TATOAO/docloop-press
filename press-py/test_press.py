"""Run every check through the manifest command, including independent PDF inspection."""

import hashlib
import json
import shutil
import subprocess
import unittest
import zipfile
from pathlib import Path

import reportlab
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "test-output"
MANIFEST = json.loads((ROOT / "docloop.impl.json").read_text("utf-8"))
ENTRY = MANIFEST["entry"]["run"]
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
FAMILY = "Bitstream Vera Sans"
SAMPLE = f"""
<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:before="120" w:after="240"/></w:pPr>
<w:r><w:rPr><w:rFonts w:ascii="{FAMILY}"/><w:sz w:val="28"/></w:rPr>
<w:t>First café</w:t><w:br/><w:t>Next line</w:t><w:br w:type="page"/><w:t>Page two</w:t>
</w:r></w:p>
<w:sectPr><w:pgSz w:w="10000" w:h="12000"/>
<w:pgMar w:left="1200" w:top="1200" w:right="1200" w:bottom="1200"/></w:sectPr>"""


def write_docx(path, body, prefix=""):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", """
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Override PartName="/word/document.xml"
 ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>""")
        archive.writestr("_rels/.rels", """
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Target="word/document.xml"
 Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"/>
</Relationships>""")
        archive.writestr("word/document.xml",
                         f'{prefix}<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')


def hash_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class RenderTest(unittest.TestCase):
    def render(self, name, body=SAMPLE, *, prefix="", code=0, deadline=10000, **overrides):
        work = WORK / name
        if work.exists():
            shutil.rmtree(work)
        fonts = work / "fonts"
        fonts.mkdir(parents=True)
        ttf = fonts / "Vera.ttf"
        shutil.copyfile(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf", ttf)
        document = work / "sample.docx"
        write_docx(document, body, prefix)
        fontset = "sha256:" + hashlib.sha256(hash_file(ttf).encode("ascii")).hexdigest()
        params = {"document": {"path": ".\\sample.docx", "sha256": hash_file(document)},
                  "fontset": {"path": "fonts", "id": fontset}, "outputs": ["pdf"]}
        params.update(overrides)
        if params["fontset"] is None:
            params.pop("fontset")
        request = {"schema": "docloop.request/1", "interface": "renderer", "method": "render",
                   "id": name, "deadline_ms": deadline, "params": params}
        (work / "request.json").write_text(json.dumps(request), encoding="utf-8-sig")
        response = self.invoke(work, "out", code)
        if code == 0:
            self.assertEqual(response["provenance"]["fontset"], fontset)
            self.assertEqual(response["provenance"]["inputs"]["document"], "sha256:" + hash_file(document))
        return response

    def invoke(self, work, name, code=0):
        out = work / name
        out.mkdir()
        cmd = [*ENTRY, "run", "--request", work / "request.json", "--out", out]
        process = subprocess.run(cmd, cwd=ROOT, timeout=20)
        response = json.loads((out / "response.json").read_text("utf-8"))
        self.assertEqual(process.returncode, code, response)
        self.assertEqual(response["id"], work.name)
        if code:
            self.assertEqual(response["status"], "error")
            self.assertFalse((out / "document.pdf").exists())
        else:
            result = response["result"]
            self.assertEqual(result["pdf"]["sha256"], hash_file(out / "document.pdf"))
            (out / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return response

    def test_describe(self):
        self.assertEqual(json.loads(subprocess.check_output([*ENTRY, "describe"], cwd=ROOT)), MANIFEST)

    def test_sample(self):
        result = self.render("sample")
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["result"]["page_count"], 2)
        self.assertEqual(result["result"]["view"], {"revisions": "final", "comments": False})
        work = WORK / "sample"
        pdf = PdfReader(work / "out/document.pdf")
        self.assertEqual(len(pdf.pages), 2)
        first = pdf.pages[0]
        self.assertEqual((first.mediabox.width, first.mediabox.height), (500, 600))
        self.assertEqual(first.extract_text().splitlines(), ["First café", "Next line"])
        self.assertEqual(pdf.pages[1].extract_text().strip(), "Page two")
        positions = []
        first.extract_text(visitor_text=lambda s, cm, tm, font, size:
                           positions.append((tm[4], tm[5], size)) if s.strip() else None)
        self.assertTrue(200 < positions[0][0] < 250)
        self.assertEqual(positions[0][1:], (520, 14))
        for font in first["/Resources"]["/Font"].values():
            self.assertIn("BitstreamVeraSans", font.get_object()["/BaseFont"])
            self.assertIn("/FontFile2", font.get_object()["/FontDescriptor"])
        for key in ("/CreationDate", "/ModDate"):
            self.assertTrue(pdf.metadata[key].startswith("D:20000101000000+00"))
        self.invoke(work, "repeat")
        self.assertEqual((work / "out/document.pdf").read_bytes(),
                         (work / "repeat/document.pdf").read_bytes())
        self.render("changed", SAMPLE.replace("Page two", "Changed"))
        self.assertNotEqual(pdf.trailer["/ID"], PdfReader(WORK / "changed/out/document.pdf").trailer["/ID"])

    def test_final(self):
        self.render("revisions", """
<w:p><w:ins w:id="1"><w:r><w:t>Visible</w:t></w:r></w:ins>
<w:del w:id="2"><w:r><w:delText>Deleted</w:delText></w:r></w:del>
<w:r><w:rPr><w:vanish/></w:rPr><w:t>Hidden</w:t></w:r></w:p>""")
        self.assertEqual(PdfReader(WORK / "revisions/out/document.pdf").pages[0].extract_text().strip(),
                         "Visible")

    def test_wrap_and_paginate(self):
        body = '<w:p><w:r><w:t>' + "A long line " * 500 + '</w:t></w:r></w:p>'
        result = self.render("wrapped", body)
        self.assertGreater(result["result"]["page_count"], 1)
        text = " ".join(page.extract_text() for page in PdfReader(WORK / "wrapped/out/document.pdf").pages)
        self.assertEqual(text.split(), ["A", "long", "line"] * 500)

    def test_warnings(self):
        result = self.render("partial", "<w:tbl/>" + SAMPLE.replace(FAMILY, "Absent"),
                             outputs=["pdf", "layout"])
        self.assertEqual(result["status"], "partial")
        warnings = {item["feature"]: item for item in result["warnings"]}
        self.assertEqual(warnings["w:rFonts"]["code"], "environment")
        self.assertIn(FAMILY, warnings["w:rFonts"]["message"])
        self.assertIn("Absent", warnings["w:rFonts"]["message"])
        self.assertIn("w:tbl", warnings)
        self.assertIn("x-press-py.output.layout", warnings)

    def test_invalid(self):
        self.assertEqual(self.render("missing", fontset=None, code=2)["error"]["code"], "invalid_request")
        bad = {"path": "fonts", "id": "sha256:" + "0" * 64}
        self.assertEqual(self.render("badfonts", fontset=bad, code=2)["error"]["code"], "invalid_input")
        bad = {"path": "sample.docx", "sha256": "f" * 64}
        self.assertEqual(self.render("badhash", document=bad, code=2)["error"]["code"], "invalid_input")
        dtd = '<!DOCTYPE test [<!ENTITY data "forbidden">]>'
        self.assertEqual(self.render("entity", prefix=dtd, code=2)["error"]["code"], "invalid_input")
        self.assertEqual(self.render("broken", "<w:p>", code=2)["error"]["code"], "invalid_input")
        self.assertEqual(self.render("timeout", deadline=1, code=4)["error"]["code"], "timeout")
        self.assertEqual(self.render("original", view={"revisions": "original"}, code=3)["error"]["code"],
                         "unsupported_feature")


if __name__ == "__main__":
    unittest.main()
