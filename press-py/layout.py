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
from reportlab.pdfgen.canvas import Canvas

from errors import Failure
from fontset import Fontset

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MIB = 1024 * 1024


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


def attr(node, key, default=None):
    return node.get(W + key, default) if node is not None else default


def twips(node, key, default=0):
    return int(attr(node, key, default * 20)) / 20


def family_name(face):
    return attr(face, "ascii") or attr(face, "hAnsi") or attr(face, "eastAsia")


def typeface(run, fonts, warn):
    props = run.find(W + "rPr")
    if props is not None:
        for prop in props:
            if prop.tag not in (W + "sz", W + "rFonts", W + "vanish"):
                warn(prop.tag)
    size = int(attr(run.find(f"{W}rPr/{W}sz"), "val", 22)) / 2
    if not 0 < size <= 1638:
        raise Failure("invalid_input", "Invalid run size")
    face = run.find(f"{W}rPr/{W}rFonts")
    return fonts.select(family_name(face), warn), size


def characters(paragraph, fonts, warn):
    """Yield (character or break, font, point size, advance)."""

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
        vanish = run.find(f"{W}rPr/{W}vanish")
        if vanish is not None and attr(vanish, "val", "1") not in ("false", "0", "off"):
            continue
        font, size = typeface(run, fonts, warn)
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
                yield ("page" if kind == "page" else "line"), font.fontName, size, 0
            elif node.tag != W + "rPr":
                warn(node.tag)


def visible_width(line):
    """Width without trailing spaces, which hang past the margin."""
    end = len(line)
    while end and line[end - 1][0] == " ":
        end -= 1
    return sum(g[3] for g in line[:end])


def lines(stream, width):
    """Wrap on spaces across run boundaries, splitting overlong words as needed."""
    line, used, split = [], 0, 0
    for glyph in stream:
        if glyph[0] in ("line", "page"):
            # An empty line takes its metrics from the run containing the break.
            yield line or [("", *glyph[1:])], glyph[0] == "page"
            line, used, split = [], 0, 0
            continue
        # A space never starts a break: trailing spaces hang past the margin.
        while glyph[0] != " " and line and used + glyph[3] > width:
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


def line_box(line, fonts, rule, step):
    """Combine run extents around a shared baseline. Results are points."""
    above = below = 0.0
    for name, size in {(g[1], g[2]) for g in line}:
        ascent, height = fonts.metrics[name]
        above = max(above, size * ascent)
        below = max(below, size * (height - ascent))
    # An unstyled, empty paragraph mark advances about 14.64 pt at single
    # spacing on Word 16.0.20625.20174. It paints no glyphs.
    natural = above + below if line else 14.64
    if rule == "exact":
        # A fixed line box allocates roughly four fifths above the baseline.
        return step / 25, step / 20
    if rule == "atLeast":
        height = max(natural, step / 20)
        return height - below, height
    return above, natural * step / 240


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
                 initialFontName=fonts.select(family_name(body.find(f".//{W}rFonts"))).fontName)
    y = top
    previous_after = 0
    for p in body:
        if p.tag == W + "sectPr":
            continue
        if p.tag != W + "p":
            warn(p.tag)
            continue
        props = p.find(W + "pPr")
        if props is not None:
            for node in props:
                if node.tag not in (W + "jc", W + "spacing", W + "rPr"):
                    warn(node.tag)
        align = attr(p.find(f"{W}pPr/{W}jc"), "val", "left")
        if align not in ("left", "center", "right"):
            warn("w:jc", "Unsupported alignment treated as left")
        spacing = p.find(f"{W}pPr/{W}spacing")
        rule = attr(spacing, "lineRule", "auto")
        # Measured on unstyled documents with Word 16.0.20625.20174. Omitting
        # line spacing differs from explicitly selecting single spacing (240).
        step = int(attr(spacing, "line", 278 if rule == "auto" else 0))
        if rule not in ("auto", "exact", "atLeast") or step <= 0:
            warn("w:spacing", "Invalid line spacing, using the default")
            rule, step = "auto", 278
        y += max(previous_after, twips(spacing, "before"))
        for line, page_break in lines(characters(p, fonts, warn), available):
            if time.monotonic() > deadline:
                raise Failure("timeout", "Rendering deadline exceeded")
            if not line and props is not None and props.find(W + "rPr") is not None:
                # After a trailing break the empty line belongs to the paragraph mark.
                face, points = typeface(props, fonts, warn)
                line = [("", face.fontName, points, 0)]
            ascent, leading = line_box(line, fonts, rule, step)
            if y + leading > height - bottom and y > top:
                pdf.showPage()
                y = top
            remainder = available - visible_width(line)
            x = left + remainder * {"center": 0.5, "right": 1}.get(align, 0)
            for (name, points), group in groupby(line, key=lambda g: g[1:3]):
                text = "".join(g[0] for g in group)
                if not text:
                    continue
                pdf.setFont(name, points)
                pdf.drawString(x, height - y - ascent, text)
                x += pdf.stringWidth(text, name, points)
            y += leading
            if page_break:
                pdf.showPage()
                y = top
            if pdf.getPageNumber() > 1000:
                raise Failure("unsupported_feature", "Page limit exceeded")
        previous_after = twips(spacing, "after", 8)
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
        fonts = Fontset(directory / fontset["path"].replace("\\", "/"), fontset["id"], warn, deadline)
        info["fontset"] = fontset["id"]
        pdf, count = draw(body, fonts, warn, deadline)
        info["x-press-py.fonts"] = fonts.provenance()
    except (OSError, ValueError, KeyError, ParseError, zipfile.BadZipFile, OverflowError,
            RecursionError, zlib.error) as exc:
        raise Failure("invalid_input", f"Cannot render input: {exc}") from exc
    if time.monotonic() > deadline:
        raise Failure("timeout", "Rendering deadline exceeded")
    warnings = [{"code": code, "feature": feature, "message": message, "count": n}
                for (code, feature, message), n in counts.items()]
    return pdf, count, warnings
