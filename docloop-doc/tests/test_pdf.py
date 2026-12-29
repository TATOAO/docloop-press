"""PDF publication tests with synthetic embedded fonts and independent PDF probes."""

import hashlib
import unittest
from contextlib import closing
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pypdfium2 as pdfium
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from legacydoc.canvas import Canvas
from legacydoc.errors import Failure
from legacydoc.fonts import FontSet
from legacydoc.model import Document
from legacydoc.pdf import embedded_fonts, font_inventory, prepare_pdf
from legacydoc.render import render
from tests.fixtures import controls, document
from tests.font_fixture import write_font


def raster(pdf, index, dpi=96):
    with closing(pdf[index]) as page, closing(page.render(scale=dpi / 72)) as bitmap:
        return bitmap.to_pil().convert("RGB")


def sample_pdf(work, fonts, year):
    """Vary volatile metadata between exports while keeping the page streams identical."""
    char = {"font": "Fixture", "size_pt": 12}
    with closing(Canvas(fonts)) as canvas:
        for number in ("one", "two", "three"):
            page = canvas.page(200, 120)
            page.text(10, 20, f"Page {number}", char)
            if number == "one":
                page.text(10, 40, "Hello", {**char, "bold": True})
                page.text(40, 40, ", world!", char)
        writer = PdfWriter(clone_from=BytesIO(canvas.pdf()))
    date = f"D:{year}0405013200Z"
    writer.add_metadata({"/Title": "Example", "/CreationDate": date, "/ModDate": date})
    writer.xmp_metadata = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/">'
        f'<xmp:CreateDate>{year}-04-05T01:32:00Z</xmp:CreateDate>'
        f'<xmp:ModifyDate>{year}-04-05T01:32:00Z</xmp:ModifyDate></rdf:Description>'
        '</rdf:RDF></x:xmpmeta>'
    ).encode()
    writer.generate_file_identifiers()
    target = work / f"{year}.pdf"
    data = BytesIO()
    writer.write(data)
    # A private checksum is scoped to the bytes before the trailer.
    prefix, trailer = data.getvalue().rsplit(b"\ntrailer\n<<", 1)
    value = hashlib.md5(prefix + b"\n", usedforsecurity=False).hexdigest().upper().encode()
    target.write_bytes(prefix + b"\ntrailer\n<< /DocChecksum /" + value + b"\n" + trailer)
    return target


class NativePdfTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.work = Path(temp.name)
        source = cls.work / "source"
        source.mkdir()
        write_font(source / "regular.ttf")
        write_font(source / "bold.ttf", bold=True)
        cls.fonts = FontSet.create(cls.work / "fonts", source)
        cls.first, cls.second = [sample_pdf(cls.work, cls.fonts, year) for year in (2022, 2024)]

    def test_repeated_exports_and_pixel_equivalence(self):
        self.assertNotEqual(self.first.read_bytes(), self.second.read_bytes())
        first, second = self.work / "a", self.work / "b"
        a = prepare_pdf(self.first, first, png=True)
        b = prepare_pdf(self.second, second, png=True)
        self.assertEqual(a, b)
        self.assertEqual(a["page_count"], 3)
        for ref in [a["pdf"], *a["png"]]:
            data = (first / ref["path"]).read_bytes()
            self.assertEqual(data, (second / ref["path"]).read_bytes())
            self.assertEqual(ref["sha256"], hashlib.sha256(data).hexdigest())
        target = first / "document.pdf"
        data = target.read_bytes()
        self.assertEqual(len(data), self.first.stat().st_size)
        doc = PdfReader(target, strict=True)
        self.assertEqual(doc.metadata.creation_date, datetime(2000, 1, 1, tzinfo=UTC))
        self.assertEqual(doc.metadata.title, "Example")
        self.assertIn("Hello", doc.pages[0].extract_text())
        if "/Metadata" in doc.root_object:
            xml = doc.root_object["/Metadata"].get_data()
            self.assertIn(b"<xmp:CreateDate>2000-01-01T00:00:00", xml)
            self.assertIn(b"<xmp:ModifyDate>2000-01-01T00:00:00", xml)
        prefix = data[:data.rindex(b"\ntrailer") + 1]
        if "/DocChecksum" in doc.trailer:
            value = hashlib.md5(prefix, usedforsecurity=False).hexdigest().upper()
            self.assertEqual(str(doc.trailer["/DocChecksum"]), "/" + value)
        self.assertIn(hashlib.sha256(prefix).hexdigest()[:32].upper().encode(), data[len(prefix):])
        embedded, missing = font_inventory(target)
        self.assertFalse(missing)
        self.assertTrue(embedded)
        self.assertEqual(embedded, embedded_fonts(self.first))
        self.assertTrue(all("+" not in name[:7] for name in embedded))
        with pdfium.PdfDocument(self.first) as original, pdfium.PdfDocument(target) as published:
            for i in range(3):
                self.assertEqual(raster(original, i), raster(published, i))

    def test_page_selection_order_and_png_indexes(self):
        out = self.work / "selection"
        result = prepare_pdf(self.first, out, png=True, dpi=110, pages=[2, 0])
        self.assertEqual(result["page_count"], 2)
        self.assertEqual([p["page"] for p in result["png"]], [2, 0])
        self.assertEqual(result, prepare_pdf(self.second, self.work / "repeat", png=True,
                                             dpi=110, pages=[2, 0]))
        target = out / "document.pdf"
        with pdfium.PdfDocument(self.first) as original, pdfium.PdfDocument(target) as selected:
            self.assertEqual(len(selected), 2)
            for index, page in enumerate([2, 0]):
                expected = raster(original, page, 110)
                self.assertEqual(raster(selected, index, 110), expected)
                name = result["png"][index]["path"]
                self.assertEqual(name, f"pages/{page:04d}.png")
                with Image.open(out / name) as image:
                    self.assertEqual(image.convert("RGB"), expected)
                    self.assertEqual(image.size, (306, 184))  # 200 by 120 pt at 110 dpi.

    def test_render_selection_retains_fields_and_audits_only_selected_fonts(self):
        field = "Page \x13 PAGE \x14 0 \x15 of \x13 NUMPAGES \x14 0 \x15"
        data = document(f"{field}\f\rExcluded 甲\f\r{field}\r")
        params = {"outputs": ["pdf", "png"], "dpi": 72}
        full = {"provenance": {}, "warnings": []}
        selected = {"provenance": {}, "warnings": []}
        all_pages = render(Document(data), params, self.fonts, self.work / "all", full)
        order = [2, 0]
        out = self.work / "selected"
        result = render(Document(data), {**params, "pages": order}, self.fonts, out, selected)
        self.assertEqual(result["page_count"], 2)
        self.assertEqual(result["png"], [all_pages["png"][i] for i in order])
        with PdfReader(out / "document.pdf", strict=True) as doc:
            self.assertEqual([p.extract_text() for p in doc.pages], ["Page 3 of 3", "Page 1 of 3"])
        self.assertIn("x-docloop-doc.missing_glyphs", [w.get("feature") for w in full["warnings"]])
        self.assertNotIn("x-docloop-doc.missing_glyphs", [w.get("feature") for w in selected["warnings"]])
        self.assertEqual(selected["provenance"]["x-docloop-doc.pdf_fonts"],
                         embedded_fonts(out / "document.pdf"))

    def test_render_projection_and_comment_echo(self):
        data = controls()["pending"]
        for revision, expected in (("final", "Amount 100"), ("original", "Amount 10")):
            out = self.work / revision
            params = {"outputs": ["pdf"], "view": {"revisions": revision, "comments": True}}
            result = render(Document(data), params, self.fonts, out, {"provenance": {}, "warnings": []})
            self.assertEqual(result["view"], {"revisions": revision, "comments": False})
            with PdfReader(out / "document.pdf", strict=True) as doc:
                self.assertEqual(doc.pages[0].extract_text(), expected)
                self.assertEqual(doc.metadata.modification_date, datetime(2000, 1, 1, tzinfo=UTC))
            self.assertNotIn("png", result)
            self.assertFalse((out / "pages").exists())

    def test_render_errors_before_publication(self):
        doc = Document(document("Only one page\r"))
        out = self.work / "rejected"
        for params, deadline, expected in (
            ({"pages": [1]}, None, "invalid_request"),
            ({"view": {"revisions": "markup", "markup_mode": "inline"}}, None, "unsupported_feature"),
            ({"outputs": ["pdf", "layout"]}, None, "unsupported_feature"),
            ({"outputs": ["png"]}, None, "invalid_request"),
            ({}, -1, "timeout"),
        ):
            with self.subTest(params=params), self.assertRaises(Failure) as cm:
                render(doc, params, self.fonts, out, {"provenance": {}, "warnings": []}, deadline)
            self.assertEqual(cm.exception.code, expected)
            self.assertFalse(out.exists())


class PdfProbesTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.path = self.work / "probe.pdf"
        self.out = self.work / "out"

    def test_normalization_is_scoped_to_real_fields(self):
        writer = PdfWriter()
        writer.add_metadata({"/Title": "embedded endobj",
                             "/CreationDate": "D:20240405013200+08'00'",
                             "/ModDate": "D:20240405013200Z"})
        title = b'2024-04-05T01:32:00+08:00 xmp:CreateDate="2024-04-05T01:32:00Z"'
        original_id = b"01234567-89ab-cdef-0123-456789abcdef"
        writer.xmp_metadata = (
            b'<rdf:Description xmp:ModifyDate="2024-04-05T01:32:00.100Z">'
            b'<dc:title>' + title + b'</dc:title>'
            b'<dc:date><rdf:Seq><rdf:li>2024-04-05T01:32:00+08:00</rdf:li></rdf:Seq></dc:date>'
            b'<xmpMM:DocumentID>uuid:' + original_id + b'</xmpMM:DocumentID>'
            b'</rdf:Description>')
        content = b"% /CreationDate(D:20240405013200Z) /ID [<12><12>]\n1 1 20 20 re f\n"
        stream = DecodedStreamObject()
        stream.set_data(content)
        writer.add_blank_page(72, 72).replace_contents(stream)
        writer.add_blank_page(72, 72)
        writer.generate_file_identifiers()
        writer.write(self.path)
        raw = self.path.read_bytes()
        for pages in (None, [0]):
            directory = self.work / str(pages)
            result = prepare_pdf(self.path, directory, pages=pages)
            doc = PdfReader(directory / "document.pdf", strict=True)
            self.assertEqual(doc.metadata.creation_date.year, 2000)
            self.assertEqual(doc.metadata.modification_date.year, 2000)
            self.assertEqual(doc.pages[0]["/Contents"].get_data(), content)
            xml = doc.root_object["/Metadata"].get_data()
            self.assertIn(title, xml)
            self.assertIn(b'2000-01-01T00:00:00.000Z', xml)
            self.assertIn(b'2000-01-01T00:00:00+00:00', xml)
            self.assertNotIn(original_id, xml)
            self.assertRegex(xml, rb"uuid:[0-9a-f-]{36}<")
            self.assertEqual(self.path.read_bytes(), raw)
            self.assertEqual(result, prepare_pdf(directory / "document.pdf", directory / "again"))

    def test_unembedded_font_inventory(self):
        writer = PdfWriter()
        page = writer.add_blank_page(72, 72)
        font = DictionaryObject({NameObject("/BaseFont"): NameObject("/Helvetica")})
        page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
        writer.write(self.path)
        self.assertEqual(font_inventory(self.path), ([], ["Helvetica"]))

    def test_limits_and_invalid_requests(self):
        writer = PdfWriter()
        writer.add_blank_page(10000, 10000)
        writer.write(self.path)
        for pages in ([], [1], [-1], [0, 0], [True], "0"):
            with self.subTest(pages=pages), self.assertRaises(Failure) as cm:
                prepare_pdf(self.path, self.out, pages=pages)
            self.assertEqual(cm.exception.code, "invalid_request")
        with self.assertRaises(Failure) as cm:
            prepare_pdf(self.path, self.out, png=True)
        self.assertEqual(cm.exception.code, "unsupported_feature")
        self.assertFalse(self.out.exists())
        self.path.write_bytes(b"%PDF-1.7\ncorrupt")
        with self.assertRaises(Failure) as cm:
            prepare_pdf(self.path, self.out)
        self.assertEqual(cm.exception.code, "invalid_input")
        self.assertFalse(self.out.exists())

    def test_never_overwrite(self):
        writer = PdfWriter()
        writer.add_blank_page(72, 72)
        writer.write(self.path)
        self.out.mkdir()
        target = self.out / "document.pdf"
        target.write_bytes(b"existing")
        with self.assertRaises(Failure) as cm:
            prepare_pdf(self.path, self.out)
        self.assertEqual(cm.exception.code, "invalid_request")
        self.assertEqual(target.read_bytes(), b"existing")
