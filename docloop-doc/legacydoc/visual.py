"""Compare frozen PDF rasters locally at a fixed resolution and threshold."""

from __future__ import annotations

from contextlib import ExitStack, closing
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageChops

from .errors import Failure
from .files import PDF_LIMIT, digest, read_file
from .pdf import MAX_AXIS, MAX_PAGE_PIXELS, MAX_PAGES, check_pdf, raster_size
from .validation import PIXEL_METRICS, remaining, validate_schema

MAX_REGIONS = 10_000


def _raster(page, scale, size):
    """Place a page at the top left. A missing page is all white."""
    if page is None:
        return Image.new("RGB", size, "white")
    with closing(page.render(scale=scale)) as bitmap:
        image = bitmap.to_pil()
        if image.size == size:
            return image
        padded = Image.new("RGB", size, "white")
        padded.paste(image)
        return padded


def _changes(left, right, threshold, deadline):
    # The ratio measures luminance. A separate RGB mask also detects colour
    # changes between paints that map to the same grey. Work in strips so that
    # temporary images stay small even at the maximum page resolution.
    width, height = left.size
    rows = max(1, 3_000_000 // width)
    mask = None
    lut = [255 if i > threshold else 0 for i in range(256)] * 3
    changed = 0
    for top in range(0, height, rows):
        remaining(deadline)
        box = (0, top, width, min(height, top + rows))
        a, b = (left, right) if rows >= height else (left.crop(box), right.crop(box))
        delta = ImageChops.difference(a, b)
        box = delta.getbbox()
        if box is None:
            continue
        if mask is None:
            mask = Image.new("L", left.size)
        x0, y0, x1, y1 = box
        if box != (0, 0, a.width, a.height):
            a, b, delta = a.crop(box), b.crop(box), delta.crop(box)
        # Threshold channels *before* converting: every nonempty subset of
        # (255, 255, 255) has positive luminance, even a blue-only difference.
        mask.paste(delta.point(lut).convert("L"), (x0, top + y0, x1, top + y1))
        grey = ImageChops.difference(a.convert("L"), b.convert("L"))
        changed += sum(grey.histogram()[threshold + 1:])
    return changed, mask


def _bands(mask):
    """Yield the tight box and changed pixel count for each run of marked rows."""
    if mask is None:
        return
    first = None
    for y, marked in enumerate(mask.getprojection()[1] + [0]):
        if marked and first is None:
            first = y
        elif not marked and first is not None:
            band = mask.crop((0, first, mask.width, y))
            x0, _, x1, _ = band.getbbox()
            count = band.width * band.height - band.histogram()[0]
            yield (x0, first, x1, y), count
            first = None


def _location(index, size, scale, box=None):
    if size is None:
        return None
    if box is None:
        return {"page": index}
    x0, y0, x1, y1 = box
    width, height = size
    if x0 >= width or y0 >= height:
        return None
    clipped = (x0, y0, min(width, x1), min(height, y1))
    return {"page": index, "bbox": [n / scale for n in clipped]}


def _pair(docs, index, scale, threshold, deadline):
    with ExitStack() as stack:
        pages = [stack.enter_context(closing(doc[index])) if index < len(doc) else None
                 for doc in docs]
        sizes = [raster_size(page, scale) if page is not None else None for page in pages]
        width = max(size[0] for size in sizes if size)
        height = max(size[1] for size in sizes if size)
        # Check the union: two legal pages can form an oversized portrait /
        # landscape pair when aligned without scaling.
        if max(width, height) > MAX_AXIS or width * height > MAX_PAGE_PIXELS:
            raise Failure("unsupported_feature", "Comparison pixel limit exceeded, reduce DPI")
        left = _raster(pages[0], scale, (width, height))
        remaining(deadline)
        right = _raster(pages[1], scale, (width, height))
        changed, mask = _changes(left, right, threshold, deadline)
        return sizes, width * height, changed, mask


def _measure(docs, dpi, threshold, metrics, deadline):
    scale = dpi / 72
    counts = [len(doc) for doc in docs]
    if min(counts) == 0:
        raise Failure("invalid_input", "Cannot compare an empty PDF")
    if max(counts) > MAX_PAGES:
        raise Failure("unsupported_feature", f"PDF exceeds {MAX_PAGES} pages")
    delta = counts[1] - counts[0]
    diffs, ratios = [], []
    total = changed = regions = 0

    def record(kind, level, severity, box=None, **extra):
        left, right = (_location(index, size, scale, box) for size in sizes)
        diffs.append({"id": f"d{len(diffs)}", "kind": kind, "level": level,
                      "confidence": 1, "severity": severity, "left": left,
                      "right": right, **extra})

    for index in range(max(counts)):
        remaining(deadline)
        sizes, pixels, different, mask = _pair(docs, index, scale, threshold, deadline)
        total += pixels
        changed += different
        ratios.append(different / pixels)
        if index == min(counts):
            record("layout.page_count", 0, abs(delta) / (1 + abs(delta)),
                   message=f"Page count changed from {counts[0]} to {counts[1]}")
        elif None not in sizes and sizes[0] != sizes[1]:
            distance = sum(abs(a - b) for a, b in zip(*sizes)) / scale
            record("layout.position", 3, distance / (1 + distance),
                   message="Page dimensions differ", evidence={"size_px": [list(s) for s in sizes]})
        for box, count in _bands(mask):
            remaining(deadline)
            regions += 1
            if regions > MAX_REGIONS:
                raise Failure("unsupported_feature", f"Comparison exceeds {MAX_REGIONS} regions")
            area = count / (scale * scale)
            record("visual.region", 4, area / (1000 + area), box, evidence={"changed_pixels": count})
    if diffs:
        diffs[0]["root_cause"] = True
    values = {
        "page_count_delta": {"value": delta},
        "pixel_diff_ratio": {"value": changed / total, "n": total, "per_page": ratios},
        "visual_region_count": {"value": regions},
    }
    return {key: values[key] for key in metrics}, diffs


def _validate_report(report, metrics):
    validate_schema("diff.schema.json#/$defs/Report", report, result=True)
    if set(report["metrics"]) != set(metrics):
        raise Failure("internal", "Visual report does not match the requested metrics")
    for diff in report["diffs"]:
        locations = [(name, diff[name]) for name in ("left", "right") if diff.get(name)]
        if not locations or any(loc["page"] >= report[name]["page_count"] or
                                (diff["kind"] == "visual.region" and "bbox" not in loc)
                                for name, loc in locations):
            raise Failure("internal", "Invalid visual difference location")


def compare_pdfs(left: Path, right: Path, *, deadline: float | None, dpi=144, threshold=0,
                 view=None, metrics=None) -> dict:
    """Measure the same bytes we hash. The deadline is an absolute monotonic time."""
    remaining(deadline)
    if type(dpi) is not int or not 18 <= dpi <= 1200:
        raise Failure("invalid_request", "DPI must be an integer in 18..1200")
    if type(threshold) is not int or not 0 <= threshold <= 255:
        raise Failure("invalid_request", "Comparison threshold must be an integer in 0..255")
    if view is None:
        view = {"revisions": "final"}
    validate_schema("common.schema.json#/$defs/RenderView", view)
    view = {"comments": False, **view}
    if view["revisions"] != "markup":
        view["comments"] = False
    if metrics is None:
        metrics = list(PIXEL_METRICS)
    if not isinstance(metrics, list) or not all(isinstance(name, str) for name in metrics):
        raise Failure("invalid_request", "Expected a list of metric names")
    if set(metrics) - set(PIXEL_METRICS):
        raise Failure("unsupported_feature", "Unsupported visual comparison metric")
    data = [read_file(path, PDF_LIMIT, "PDF") for path in (left, right)]
    remaining(deadline)
    try:
        with ExitStack() as stack:
            docs = [stack.enter_context(pdfium.PdfDocument(blob)) for blob in data]
            for blob, doc in zip(data, docs):
                check_pdf(blob, len(doc))
            values, diffs = _measure(docs, dpi, threshold, metrics, deadline)
            sides = [{"sha256": digest(blob), "page_count": len(doc)}
                     for blob, doc in zip(data, docs)]
    except (pdfium.PdfiumError, ValueError, OverflowError, IndexError) as exc:
        if getattr(exc, "err_code", None) == pdfium.raw.FPDF_ERR_PASSWORD:
            raise Failure("unsupported_feature", "Encrypted PDFs are not supported") from exc
        raise Failure("invalid_input", f"Cannot compare PDF: {exc}") from exc
    remaining(deadline)
    report = {
        "schema": "docloop.diff/1", "mode": "render", "view": view,
        "left": sides[0], "right": sides[1], "metrics": values,
        "first_divergence": diffs[0]["id"] if diffs else None, "diffs": diffs,
        "x-docloop-doc.dpi": dpi, "x-docloop-doc.threshold": threshold,
        # The existing portable review viewer uses these field names.
        "x-loupe-pixel.dpi": dpi, "x-loupe-pixel.threshold": threshold,
    }
    _validate_report(report, metrics)
    remaining(deadline)
    return report
