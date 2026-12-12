"""Lay out main-story paragraphs with direct formatting and embedded TrueType fonts."""

import hashlib
import io
import os
import re
import time
import zipfile
import zlib
from collections import Counter
from itertools import groupby
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MIB = 1024 * 1024


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def read_body(path, expected, info, warn):
    if not path.is_file() or path.stat().st_size > 32 * MIB:
        raise Failure("invalid_input", "Expected a DOCX file no larger than 32 MiB")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if expected and expected != digest:
        raise Failure("invalid_input", "Document SHA-256 mismatch")
    info["inputs"] = {"document": "sha256:" + digest}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.getinfo("[Content_Types].xml")
        if archive.namelist().count("word/document.xml") != 1:
            raise Failure("invalid_input", "Expected exactly one word/document.xml")
        part = archive.getinfo("word/document.xml")
        if part.flag_bits & 1 or part.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Failure("unsupported_feature", "Expected unencrypted stored or deflated XML")
        if part.file_size > 2 * MIB:
            raise Failure("unsupported_feature", "Main XML part exceeds 2 MiB")
        if "word/styles.xml" in archive.namelist():
            warn("w:styles", "Only direct formatting is used")
        root = fromstring(archive.read("word/document.xml"), forbid_dtd=True)
    body = root.find(W + "body")
    if root.tag != W + "document" or body is None:
        raise Failure("invalid_input", "Missing WordprocessingML document or body")
    return body


def load_fonts(directory, expected):
    # Parse the exact bytes whose hash we checked. Never give a document-supplied
    # font name to a filesystem or font lookup API.
    files = []
    for path in directory.iterdir():
        if path.suffix.lower() in {".ttc", ".otc", ".otf"}:
            raise Failure("unsupported_feature", "This renderer accepts standalone TTF files only")
        if path.suffix.lower() != ".ttf":
            continue
        if path.is_symlink() or not path.is_file():
            raise Failure("invalid_input", "Expected regular TTF files in the fontset")
        data = path.read_bytes()
        files.append((hashlib.sha256(data).hexdigest(), data))
    if not files:
        raise Failure("invalid_input", "Empty fontset")
    files.sort()
    joined = "\n".join(digest for digest, _ in files)
    actual = "sha256:" + hashlib.sha256(joined.encode("ascii")).hexdigest()
    if actual != expected:
        raise Failure("invalid_input", "Fontset SHA-256 mismatch")
    fonts = {}
    for index, (_, data) in enumerate(files):
        try:
            font = TTFont(f"press{index}", io.BytesIO(data))
            pdfmetrics.registerFont(font)
        except Exception as exc:
            raise Failure("invalid_input", "Cannot embed the supplied TrueType font") from exc
        fonts.setdefault(font.face.familyName.decode("utf-8", "replace").casefold(), font)
    return fonts


def attr(node, key, default=None):
    return node.get(W + key, default) if node is not None else default


def twips(node, key, default=0):
    return int(attr(node, key, default * 20)) / 20


def characters(paragraph, fonts, warn):
    """Yield (character, font, point size, advance) or an explicit break."""
    default = next(iter(fonts.values()))

    def runs(parent):
        for node in parent:
            if node.tag == W + "r":
                yield node
            elif node.tag in (W + "ins", W + "moveTo", W + "hyperlink"):
                yield from runs(node)
            elif node.tag not in (W + "pPr", W + "del", W + "moveFrom",
                                  W + "bookmarkStart", W + "bookmarkEnd"):
                warn(node.tag)

    for run in runs(paragraph):
        props = run.find(W + "rPr")
        if props is not None:
            for prop in props:
                if prop.tag not in (W + "sz", W + "rFonts", W + "vanish"):
                    warn(prop.tag)
        vanish = run.find(f"{W}rPr/{W}vanish")
        if vanish is not None and attr(vanish, "val", "1") not in ("false", "0", "off"):
            continue
        size = int(attr(run.find(f"{W}rPr/{W}sz"), "val", 22)) / 2
        if not 0 < size <= 1638:
            raise Failure("invalid_input", "Invalid run size")
        face = run.find(f"{W}rPr/{W}rFonts")
        name = attr(face, "ascii") or attr(face, "hAnsi") or attr(face, "eastAsia")
        font = fonts.get(name.casefold(), default) if name else default
        if name and name.casefold() not in fonts:
            family = font.face.familyName.decode("utf-8", "replace")
            warn("w:rFonts", f"Substituted {family} for {name}", "environment")
        for node in run:
            if node.tag == W + "t":
                for char in node.text or "":
                    if not font.face.charToGlyph.get(ord(char)):
                        warn("w:t", "Missing glyphs shown as question marks", "environment")
                        char = "?"
                    yield char, font.fontName, size, font.stringWidth(char, size)
            elif node.tag in (W + "br", W + "cr"):
                kind = attr(node, "type", "textWrapping")
                if kind not in ("textWrapping", "page"):
                    warn("w:br", "Column break treated as a line break")
                yield "page" if kind == "page" else "line"
            elif node.tag != W + "rPr":
                warn(node.tag)


def lines(stream, width):
    """Wrap on spaces across run boundaries, splitting overlong words as needed."""
    line, used, split = [], 0, 0
    for glyph in stream:
        if isinstance(glyph, str):
            yield line, glyph == "page"
            line, used, split = [], 0, 0
            continue
        while line and used + glyph[3] > width:
            cut = split or len(line)
            yield line[:cut], False
            line = line[cut:]
            used = sum(g[3] for g in line)
            split = 0
        line.append(glyph)
        used += glyph[3]
        if glyph[0] == " ":
            split = len(line)
    yield line, False


def draw(body, fonts, warn, deadline):
    section = body.find(W + "sectPr")
    if section is not None:
        for node in section:
            if node.tag not in (W + "pgSz", W + "pgMar"):
                warn(node.tag)
    size = body.find(f"{W}sectPr/{W}pgSz")
    margin = body.find(f"{W}sectPr/{W}pgMar")
    width, height = twips(size, "w", 612), twips(size, "h", 792)
    left, right, top, bottom = (twips(margin, key, 72) for key in ("left", "right", "top", "bottom"))
    available = width - left - right
    if available <= 0 or height <= top + bottom or min(left, right, top, bottom) < 0:
        raise Failure("invalid_input", "Page dimensions or margins are invalid")
    os.environ["SOURCE_DATE_EPOCH"] = "946684800"  # 2000-01-01 UTC, even in a reproducible build.
    pdf = Canvas(None, pagesize=(width, height), invariant=1,
                 initialFontName=next(iter(fonts.values())).fontName)
    y = top
    for p in body:
        if p.tag == W + "sectPr":
            continue
        if p.tag != W + "p":
            warn(p.tag)
            continue
        props = p.find(W + "pPr")
        if props is not None:
            for node in props:
                if node.tag not in (W + "jc", W + "spacing"):
                    warn(node.tag)
        align = attr(p.find(f"{W}pPr/{W}jc"), "val", "left")
        if align not in ("left", "center", "right"):
            warn("w:jc", "Unsupported alignment treated as left")
        spacing = p.find(f"{W}pPr/{W}spacing")
        rule = attr(spacing, "lineRule", "auto")
        step = int(attr(spacing, "line", 240))
        y += twips(spacing, "before")
        for line, page_break in lines(characters(p, fonts, warn), available):
            if time.monotonic() > deadline:
                raise Failure("timeout", "Rendering deadline exceeded")
            size_pt = max((glyph[2] for glyph in line), default=11)
            leading = size_pt * 1.2
            if rule == "exact":
                leading = step / 20
            elif rule == "atLeast":
                leading = max(leading, step / 20)
            else:
                leading *= step / 240
            if y + leading > height - bottom and y > top:
                pdf.showPage()
                y = top
            remainder = available - sum(g[3] for g in line)
            x = left + remainder * {"center": 0.5, "right": 1}.get(align, 0)
            for (name, points), group in groupby(line, key=lambda g: g[1:3]):
                text = "".join(g[0] for g in group)
                pdf.setFont(name, points)
                pdf.drawString(x, height - y - size_pt, text)
                x += pdf.stringWidth(text, name, points)
            y += leading
            if page_break:
                pdf.showPage()
                y = top
            if pdf.getPageNumber() > 1000:
                raise Failure("unsupported_feature", "Page limit exceeded")
        y += twips(spacing, "after")
    count = pdf.getPageNumber()
    pdf.showPage()
    # ReportLab's invariant timestamp alone gives different PDFs the same ID.
    # Hash the content before the trailer and replace only its two ID strings.
    data = pdf.getpdfdata()
    content, marker, trailer = data.rpartition(b"\ntrailer\n")
    identifier = hashlib.sha256(content).hexdigest()[:32].encode("ascii")
    trailer, replacements = re.subn(rb"/ID\s*\[<[a-f0-9]{32}><[a-f0-9]{32}>\]",
                                     b"/ID [<" + identifier + b"><" + identifier + b">]", trailer)
    if replacements != 1:
        raise Failure("internal", "Unexpected ReportLab PDF trailer")
    return content + marker + trailer, count


def render(params, directory, info, deadline):
    counts = Counter()

    def warn(feature, message="Feature ignored", code="unsupported_feature"):
        counts[(code, feature.replace(W, "w:"), message)] += 1

    for output in params["outputs"]:
        if output != "pdf":
            warn("x-press-py.output." + output)
    document, fontset = params["document"], params["fontset"]
    try:
        body = read_body(directory / document["path"].replace("\\", "/"),
                         document.get("sha256"), info, warn)
        fonts = load_fonts(directory / fontset["path"].replace("\\", "/"), fontset["id"])
        info["fontset"] = fontset["id"]
        pdf, count = draw(body, fonts, warn, deadline)
    except (OSError, ValueError, KeyError, ParseError, zipfile.BadZipFile, OverflowError,
            RecursionError, zlib.error) as exc:
        raise Failure("invalid_input", f"Cannot render input: {exc}") from exc
    if time.monotonic() > deadline:
        raise Failure("timeout", "Rendering deadline exceeded")
    warnings = [{"code": code, "feature": feature, "message": message, "count": n}
                for (code, feature, message), n in counts.items()]
    return pdf, count, warnings
