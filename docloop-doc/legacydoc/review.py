"""Create a portable, offline viewer for a pair of measured PDFs."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
from contextlib import closing
from pathlib import Path

import pypdfium2 as pdfium

from .errors import Failure
from .files import PDF_LIMIT, read_file
from .pdf import MAX_PAGES

_PNG_BUDGET = 24 * 1024**2  # Per side, before base64.
_CONTENT_BUDGET = 16 * 1024**2
_TOTAL_PIXELS = 60_000_000
_DETAIL_BUDGET = 1024**2  # Additional PNG bytes per side.
_DETAIL_COUNT = 10
_DETAIL_SCALE = 4


def _detail_targets(diffs):
    """Choose small visual changes with the same page and rectangle on both sides."""
    targets = {}
    for i, diff in enumerate(diffs):
        if len(targets) >= _DETAIL_COUNT:
            break
        a, b = diff.get("left"), diff.get("right")
        if diff["kind"] != "visual.region" or not a or not b or a["page"] != b["page"]:
            continue
        box = a.get("bbox")
        if not box or box != b.get("bbox"):
            continue
        x0, y0, x1, y1 = box
        if 0 < x1 - x0 <= 96 and 0 < y1 - y0 <= 32:
            targets[i] = a["page"], box
    return targets


def _detail_crop(page, box):
    """Render just the region and its context at 288 dpi, after page rotation."""
    scale = _DETAIL_SCALE
    width, height = (math.ceil(n * scale) for n in page.get_size())
    if max(width, height) > 1_000_000:
        return None
    x0, y0, x1, y1 = box
    if not (0 <= x0 * scale < width and 0 <= y0 * scale < height):
        return None

    # The full bitmap size and each margin are rounded up independently by
    # PDFium. Work in integer pixels so the region also fits at page edges.
    w = min(width, math.ceil(max(64, x1 - x0 + 24) * scale))
    h = min(height, math.ceil(max(24, y1 - y0 + 12) * scale))
    x = min(width - w, max(0, round(((x0 + x1) * scale - w) / 2)))
    y = min(height - h, max(0, round(((y0 + y1) * scale - h) / 2)))
    # PDFium wants margins from the left, bottom, right and top, in points.
    crop = (x / scale, (height - y - h) / scale, (width - x - w) / scale, y / scale)
    stream = io.BytesIO()
    with closing(page.render(scale=scale, crop=crop)) as bitmap:
        bitmap.to_pil().save(stream, "PNG")
    return [x / scale, y / scale, w / scale, h / scale], stream.getvalue()


def _details(doc, targets):
    remaining = _DETAIL_BUDGET
    details = {}
    for i, (index, box) in targets.items():
        if remaining <= 0:
            break
        if not 0 <= index < len(doc):
            raise Failure("invalid_input", "Visual detail references a missing page")
        with closing(doc[index]) as page:
            result = _detail_crop(page, box)
        if result is None:
            continue
        frame, png = result
        remaining -= len(png)
        if remaining >= 0:
            details[i] = frame, base64.b64encode(png).decode("ascii")
    return details


def _previews(doc, dpi, changed):
    """Spend a bounded preview budget on changed pages first, retaining page order."""
    pages = [None] * len(doc)
    remaining = _PNG_BUDGET
    pixels = min(3_000_000, _TOTAL_PIXELS // len(doc))
    for index in sorted(range(len(doc)), key=lambda i: i not in changed):
        with closing(doc[index]) as page:
            width, height = page.get_size()
            if not all(math.isfinite(v) and v > 0 for v in (width, height)):
                raise Failure("invalid_input", "Invalid page size in the review PDF")
            scale = min(dpi / 72, math.sqrt(pixels / (width * height)), 4096 / max(width, height))
            item = {"w": width, "h": height}
            pages[index] = item
            if remaining <= 0:
                continue
            stream = io.BytesIO()
            with closing(page.render(scale=scale)) as bitmap:
                bitmap.to_pil().save(stream, "PNG")
                # PDFium rounds up each raster dimension independently. Use the
                # actual raster bounds when positioning the measured rectangles.
                item["w"], item["h"] = bitmap.width / scale, bitmap.height / scale
            remaining -= stream.tell()
            if remaining >= 0:
                item["png"] = base64.b64encode(stream.getbuffer()).decode("ascii")
    return pages


def _side(path, label, summary, dpi, changed, targets):
    data = read_file(path, PDF_LIMIT, "review PDF")
    digest = hashlib.sha256(data).hexdigest()
    if summary.get("sha256", digest) != digest:
        raise Failure("invalid_input", "Review PDF does not match the measured file")
    try:
        with pdfium.PdfDocument(data) as doc:
            if not len(doc) or summary.get("page_count", len(doc)) != len(doc):
                raise Failure("invalid_input", "Review PDF page count mismatch or empty PDF")
            if len(doc) > MAX_PAGES:
                raise Failure("unsupported_feature", f"Review exceeds {MAX_PAGES} pages")
            return {"label": label, "pages": _previews(doc, dpi, changed)}, _details(doc, targets)
    except (pdfium.PdfiumError, ValueError, OverflowError) as exc:
        raise Failure("invalid_input", f"Cannot preview PDF: {exc}") from exc


def _content_preview(report):
    """Keep large edits navigable without changing the underlying comparison."""
    if report is None:
        return None
    remaining = _CONTENT_BUDGET
    items = []
    for diff in report["diffs"]:
        evidence = dict(diff["evidence"])
        for key in ("left", "right"):
            side = evidence.get(key)
            text = (side or {}).get("text", "")
            if len(text) > 4096:
                evidence[key] = {**side, "text": text[:2048] + "…" + text[-2048:], "clipped": True}
        preview = {**diff, "evidence": evidence}
        remaining -= len(json.dumps(preview).replace("<", r"\u003c"))
        if remaining < 0:
            break
        items.append(preview)
    left, right = (report.get(side, {}).get("sha256") for side in ("left", "right"))
    return {"diffs": items, "total": len(report["diffs"]),
            "different_bytes": bool(left and right and left != right)}


def _notices(warnings):
    """Keep skipped edits and rendering limitations visible in a detached viewer."""
    notices = {}
    for warning in warnings:
        key = warning.get("feature") or warning["code"]
        if key in ("x-docloop-doc.no_visible_change", "x-docloop-doc.unmodeled_difference"):
            continue  # The comparison already shows these beside the evidence.
        details = warning.get("details", {})
        text = warning.get("message", key)[:600]
        flag = key == "x-docloop-doc.skipped"
        if flag:
            for item in details.get("operations", ())[:10]:
                text += f"\nOperation {item['index'] + 1} · {item['message'][:200]}"
            if warning["count"] > 10:
                text += "\nSee response.json for the other skipped operations."
        if details.get("codepoints"):
            text += " " + " ".join(details["codepoints"][:12])
        anchor = warning.get("first_anchor")
        if anchor and "path" in anchor:
            text += f"\n{anchor['story']} {anchor['path']} · offset {anchor['offset']}"
        if key == "x-docloop-doc.replacement_format":
            text += " Affected properties include " + ", ".join(details.get("properties", ()))[:250]
        if len(notices) >= 24 and not flag:
            continue
        important = key in ("x-docloop-doc.missing_glyphs", "x-docloop-doc.clipped_content")
        severity = 0 if flag else 1 if important else 2
        notices.setdefault((severity, text), set()).add(details.get("source"))
    out = []
    for (severity, text), sides in sorted(notices.items()):
        prefix = "A · " if sides == {"left"} else "B · " if sides == {"right"} else ""
        out.append({"message": prefix + text, "important": severity < 2})
    if len(notices) >= 24:
        out.append({"message": "See response.json for the complete warning list.", "important": False})
    return out


def _applied(operations):
    """The editor's original targets can differ from post-save diff alignment."""
    if not operations:
        return None
    applied = [item for item in operations if item["status"] == "ok"]
    return {
        "applied": len(applied), "total": len(operations),
        "targets": [{"number": op["index"] + 1, "resolved": op.get("resolved")} for op in applied[:12]],
    }


def write_review(
    path: Path,
    left_pdf: Path,
    right_pdf: Path,
    visual: dict,
    content: dict | None,
    left_label: str,
    right_label: str,
    *,
    dpi: int = 96,
    warnings=(),
    operations=(),
) -> None:
    """Embed only rasters and comparison data. Preview DPI never changes measurements."""
    if type(dpi) is not int or not 18 <= dpi <= 1200:
        raise Failure("invalid_request", "Review DPI must be an integer in 18..1200")
    changed = {
        diff[key]["page"]
        for diff in visual["diffs"]
        for key in ("left", "right")
        if diff.get(key)
    }
    targets = _detail_targets(visual["diffs"])
    left, a = _side(left_pdf, left_label, visual["left"], dpi, changed, targets)
    right, b = _side(right_pdf, right_label, visual["right"], dpi, changed, targets)
    # Never present differently clipped page edges as a matched pair.
    details = {i: {"frame": frame, "png": [png, b[i][1]]}
               for i, (frame, png) in a.items() if i in b and frame == b[i][0]}
    report = {
        "sides": [left, right],
        "details": details,
        "visual": visual,
        "content": _content_preview(content),
        "notices": _notices(warnings),
        "operations": _applied(operations),
    }
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    for tag in ("script", "style"):
        source = template.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0]
        digest = base64.b64encode(hashlib.sha256(source.encode()).digest()).decode("ascii")
        template = template.replace("{{" + tag + "_hash}}", digest)
    head, tail = template.split("{{report}}")
    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(head)
        # The JSON is untrusted. An HTML parser recognises closing script tags
        # even in inert application/json, so never put a literal '<' inside it.
        for part in json.JSONEncoder(separators=(",", ":"), allow_nan=False).iterencode(report):
            file.write(part.replace("<", r"\u003c"))
        file.write(tail)
