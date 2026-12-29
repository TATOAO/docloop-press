"""Publish bounded, deterministic PDF and PNG artifacts from a page canvas."""

from __future__ import annotations

import hashlib
import math
import re
from contextlib import closing
from io import BytesIO
from pathlib import Path
from uuid import UUID

import pypdfium2 as pdfium
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError
from pypdf.generic import IndirectObject, NameObject, read_object

from .errors import Failure
from .files import PDF_LIMIT, digest, read_file
from .validation import remaining

MAX_PAGES = 1000
MAX_AXIS = 50_000
MAX_PAGE_PIXELS = 32_000_000
_PDF_ERRORS = (PyPdfError, pdfium.PdfiumError, ValueError, KeyError, IndexError,
               TypeError, AttributeError, OverflowError, RecursionError)
_DATE = b"D:20000101000000Z"
_XMP_FIELDS = re.compile(
    rb"<dc:date>.*?</dc:date>|<rdf:Description\b[^>]*>|"
    rb"<(?:xmp:(?:Create|Modify|Metadata)Date|xmpMM:(?:Document|Instance)ID)>[^<]*", re.DOTALL
)
_XMP_DATE = re.compile(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)")
_XMP_ID = re.compile(
    rb"""(xmpMM:(?:Document|Instance)ID(?:>|=["'])(?:[\w.:]+:)?)([\da-fA-F-]{36}|[\da-fA-F]{32})"""
)


def _reader(data: bytes, *, strict=True) -> PdfReader:
    if len(data) > PDF_LIMIT:
        raise Failure("unsupported_feature", "PDF exceeds 128 MiB")
    reader = PdfReader(BytesIO(data), strict=strict)
    if reader.is_encrypted:
        raise Failure("unsupported_feature", "Encrypted PDFs are not supported")
    if reader.root_object["/Pages"]["/Count"] > MAX_PAGES or len(reader.pages) > MAX_PAGES:
        raise Failure("unsupported_feature", f"PDF exceeds {MAX_PAGES} pages")
    if not reader.pages:
        raise Failure("invalid_input", "PDF has no pages")
    # PDFium ignores /UserUnit. Silently accepting it would put every
    # measurement and raster at the wrong physical scale.
    if any("/UserUnit" in page and page["/UserUnit"] != 1 for page in reader.pages):
        raise Failure("unsupported_feature", "Custom PDF page units are unsupported")
    return reader


def check_pdf(data: bytes, page_count: int) -> None:
    """Check the page tree and units of a supplied comparison PDF."""
    try:
        with _reader(data, strict=False) as reader:
            if len(reader.pages) != page_count:
                raise Failure("invalid_input", "Inconsistent PDF page count")
    except _PDF_ERRORS as exc:
        raise Failure("invalid_input", f"Cannot inspect PDF: {exc}") from exc


def _select(reader: PdfReader, pages: list[int]) -> bytes:
    writer = PdfWriter()
    writer.append(reader, pages=pages, import_outline=False)
    writer.add_metadata({**(reader.metadata or {}), "/CreationDate": _DATE.decode(),
                         "/ModDate": _DATE.decode()})
    for key in ("/Metadata", "/Lang"):
        if key in reader.root_object:
            writer.root_object[NameObject(key)] = reader.root_object.raw_get(key).clone(writer)
    writer.generate_file_identifiers()
    dest = BytesIO()
    writer.write(dest)
    if dest.tell() > PDF_LIMIT:
        raise Failure("unsupported_feature", "Selected PDF exceeds 128 MiB")
    return dest.getvalue()


def _xmp(xml: bytes, uuid: UUID) -> bytes:
    def stamp(m):
        fraction = re.sub(rb"\d", b"0", m[1] or b"")
        return b"2000-01-01T00:00:00" + fraction + (b"Z" if m[2] == b"Z" else b"+00:00")

    def replace(field):
        value = field[0]
        if value.startswith(b"<rdf:Description"):
            value = re.sub(rb"""xmp:(?:Create|Modify|Metadata)Date=["'][^"']*""",
                           lambda m: _XMP_DATE.sub(stamp, m[0]), value)
        else:
            value = _XMP_DATE.sub(stamp, value)
        return _XMP_ID.sub(
            lambda m: m[1] + (str(uuid) if len(m[2]) == 36 else uuid.hex).encode(), value
        )

    # Keep dates in dc:title and other user fields intact. Both UTC and the
    # explicit offset keep their width, including any fractional seconds.
    return _XMP_FIELDS.sub(replace, xml)


def _info_dates(data: bytes, reader: PdfReader, buf: bytearray, start: int, end: int) -> None:
    # Read complete PDF objects so a title containing "/CreationDate(...)" is
    # never mistaken for the field. pypdf can octal-escape even the time zone.
    info = data[start:end]
    stream = BytesIO(info)
    stream.seek(info.index(b"<<") + 2)
    whitespace = re.compile(rb"\s*")
    for _ in reader.metadata:
        stream.seek(whitespace.match(info, stream.tell()).end())
        key = read_object(stream, reader)
        pos = whitespace.match(info, stream.tell()).end()
        stream.seek(pos)
        value = read_object(stream, reader)
        if key not in ("/CreationDate", "/ModDate"):
            continue
        if not re.fullmatch(r"D:\d{14}(?:[+-]\d\d'\d\d'|Z'?)", str(value)):
            raise Failure("unsupported_feature", f"Unexpected PDF {key} format")
        # Pad outside the literal to preserve the cross-reference offsets.
        width = stream.tell() - pos
        buf[start + pos:start + stream.tell()] = (b"(" + _DATE + b")").ljust(width)


def _normalize(data: bytes, reader: PdfReader) -> bytes:
    """Refresh Info, XMP and trailer identifiers after page selection."""
    # The canvas and page selector emit classic cross-reference tables.
    # Locate metadata there to leave all page, font and image streams alone.
    trailer = data.rindex(b"\ntrailer") + 1
    buf = bytearray(data)

    def bounds(ref):
        if not isinstance(ref, IndirectObject):
            raise Failure("unsupported_feature", "Expected an indirect PDF metadata reference")
        offsets = reader.xref[ref.generation]
        start = offsets[ref.idnum]
        return start, min((n for n in offsets.values() if n > start), default=trailer)

    if "/Info" in reader.trailer:
        start, end = bounds(reader.trailer.raw_get("/Info"))
        _info_dates(data, reader, buf, start, end)

    if "/Metadata" in reader.root_object:
        ref = reader.root_object.raw_get("/Metadata")
        start, end = bounds(ref)
        stream = ref.get_object()
        if "/Filter" in stream:
            raise Failure("unsupported_feature", "Expected uncompressed PDF XMP")
        xml = stream.get_data()
        start = data.index(xml, start, end)
        end = start + len(xml)
        buf[start:end] = _xmp(xml, UUID(int=0))
        uuid = UUID(bytes=hashlib.sha256(memoryview(buf)[:trailer]).digest()[:16])
        buf[start:end] = _xmp(xml, uuid)

    prefix = memoryview(buf)[:trailer]
    identifier = hashlib.sha256(prefix).hexdigest().upper().encode()
    tail = data[trailer:]
    ids = re.search(rb"/ID\s*\[\s*<([\da-fA-F]{1,64})>\s*<([\da-fA-F]{1,64})>\s*\]", tail)
    if ids:
        for index in (1, 2):
            begin, end = ids.span(index)
            buf[trailer + begin:trailer + end] = identifier[:end - begin]
    elif "/ID" in reader.trailer:
        raise Failure("unsupported_feature", "Unexpected PDF identifier format")
    # Optional private checksum over everything before the trailer.
    checksum = re.search(rb"/DocChecksum\s*/([\da-fA-F]{32})", tail)
    if checksum:
        value = hashlib.md5(prefix, usedforsecurity=False).hexdigest().upper().encode()
        buf[trailer + checksum.start(1):trailer + checksum.end(1)] = value
    return bytes(buf)


def _save(out: Path, name: str, data: bytes) -> dict:
    with (out / name).open("xb") as output:
        output.write(data)
    return {"path": name, "sha256": digest(data)}


def raster_size(page, scale: float) -> tuple[int, int]:
    """Use PDFium's independent rounding of post-rotation dimensions."""
    width, height = page.get_size()
    if not all(math.isfinite(n) and n > 0 for n in (width, height)):
        raise Failure("invalid_input", "Invalid PDF page size")
    return math.ceil(width * scale), math.ceil(height * scale)


def _check_rasters(doc, scale: float, deadline) -> None:
    total = 0
    for index in range(len(doc)):
        remaining(deadline)
        with closing(doc[index]) as page:
            w, h = raster_size(page, scale)
        total += w * h
        if max(w, h) > MAX_AXIS or w * h > MAX_PAGE_PIXELS or total > 256_000_000:
            raise Failure("unsupported_feature", "PNG pixel limit exceeded, reduce DPI or select pages")


def page_order(count: int, pages: list[int] | None) -> list[int]:
    """Resolve zero-based, distinct page indices without changing their order."""
    if pages is None:
        return list(range(count))
    if (not isinstance(pages, list) or not pages or len(pages) > count
            or any(type(i) is not int or not 0 <= i < count for i in pages)
            or len(set(pages)) != len(pages)):
        raise Failure("invalid_request", "Select distinct, valid zero-based pages")
    return pages


def prepare_pdf(source: Path, out: Path, *, png: bool = False, dpi: int = 96,
                pages: list[int] | None = None) -> dict:
    """Extract pages from an existing PDF and refresh its metadata."""
    data = read_file(source, PDF_LIMIT, "PDF")
    try:
        with _reader(data) as reader:
            pages = page_order(len(reader.pages), pages)
            if pages == list(range(len(reader.pages))):
                data = _normalize(data, reader)
            else:
                data = _select(reader, pages)
                with _reader(data) as selected:
                    data = _normalize(data, selected)
    except _PDF_ERRORS as exc:
        raise Failure("invalid_input", f"Invalid PDF: {exc}") from exc
    return publish_pdf(data, out, pages, png=png, dpi=dpi)


def publish_pdf(data: bytes, out: Path, pages: list[int], *, png=False, dpi=96,
                deadline: float | None = None) -> dict:
    """Publish the final bytes. Keep original page indexes in PNG paths."""
    remaining(deadline)
    if type(dpi) is not int or not 18 <= dpi <= 1200:
        raise Failure("invalid_request", "DPI must be an integer in 18..1200")
    try:
        with pdfium.PdfDocument(data) as doc:
            if len(doc) != len(pages):
                raise Failure("invalid_input", "Unexpected PDF page count")
            if png:
                _check_rasters(doc, dpi / 72, deadline)
            out.mkdir(parents=True, exist_ok=True)
            if png and ((out / "pages").exists() or (out / "pages").is_symlink()):
                raise Failure("invalid_request", "PNG output directory already exists")
            result = {"pdf": _save(out, "document.pdf", data), "page_count": len(doc)}
            if png:
                (out / "pages").mkdir()
                result["png"] = []
                for index, original in enumerate(pages):
                    remaining(deadline)
                    image = BytesIO()
                    with closing(doc[index]) as page, closing(page.render(scale=dpi / 72)) as bitmap:
                        bitmap.to_pil().save(image, format="PNG")
                    remaining(deadline)
                    ref = _save(out, f"pages/{original:04d}.png", image.getvalue())
                    result["png"].append({"page": original, **ref})
            return result
    except FileExistsError as exc:
        raise Failure("invalid_request", "PDF output path already exists") from exc
    except _PDF_ERRORS as exc:
        raise Failure("invalid_input", f"Invalid PDF: {exc}") from exc


def _font_names(reader):
    embedded, missing, visited = set(), set(), set()
    stack = [page["/Resources"] for page in reader.pages if "/Resources" in page]
    while stack:
        resources = stack.pop()
        if id(resources) in visited:
            continue
        visited.add(id(resources))
        if "/XObject" in resources:
            for ref in resources["/XObject"].values():
                obj = ref.get_object()
                if "/Resources" in obj:
                    stack.append(obj["/Resources"])
        if "/Font" not in resources:
            continue
        for ref in resources["/Font"].values():
            font = ref.get_object()
            # get() can return an indirect reference in pypdf.
            descendants = font.get("/DescendantFonts")
            faces = descendants.get_object() if descendants is not None else [font]
            for desc in faces:
                face = desc.get_object()
                descriptor = face.get("/FontDescriptor")
                fd = descriptor.get_object() if descriptor is not None else {}
                raw = fd.get("/FontName") or face.get("/BaseFont") or font.get("/BaseFont")
                if raw:
                    name = re.sub(r"^[A-Z]{6}\+", "", str(raw).lstrip("/"))
                    present = "/CharProcs" in face or any(
                        k in fd for k in ("/FontFile", "/FontFile2", "/FontFile3"))
                    (embedded if present else missing).add(name)
    return sorted(embedded), sorted(missing)


def font_inventory(pdf: Path | bytes) -> tuple[list[str], list[str]]:
    """Return embedded and unembedded face names from page and form resources."""
    data = pdf if isinstance(pdf, bytes) else read_file(pdf, PDF_LIMIT, "PDF")
    try:
        with _reader(data) as reader:
            return _font_names(reader)
    except _PDF_ERRORS as exc:
        raise Failure("invalid_input", f"Invalid PDF font resources: {exc}") from exc


def embedded_fonts(pdf: Path) -> list[str]:
    return font_inventory(pdf)[0]
