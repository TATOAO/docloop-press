"""Independent checks for a visible bold or italic toggle without reflow."""

import unicodedata
from contextlib import closing
from itertools import pairwise

import pypdfium2 as pdfium
from pypdf import PdfReader

from .fidelity import _extract


def _toggle(runs, start, end, key, value):
    """Predict the saved runs, including split and coalesced boundaries."""
    expected = []
    changed = 0
    prior = not value
    for run in runs:
        lo, hi = run["start"], run["end"]
        boundaries = [lo, *(i for i in (start, end) if lo < i < hi), hi]
        for a, b in pairwise(boundaries):
            char = run["char"]
            if start <= a < b <= end:
                if char.get(key) is not prior:
                    raise ValueError("Expected a uniformly opposite original character property")
                char = {**char, key: value}
                changed += b - a
            if expected and expected[-1]["end"] == a and expected[-1]["char"] == char:
                expected[-1]["end"] = b
            else:
                expected.append({"start": a, "end": b, "char": char})
    if changed != end - start or not changed:
        raise ValueError("The format change did not cover the requested range")
    return expected


def check_toggle(before, after, paragraph, report, where, text, args):
    """Match the exact property, selection and full reopened format inspection."""
    key, = args
    value = args[key]
    if len(report["diffs"]) != 1 or report["diffs"][0]["kind"] != "format.char":
        raise ValueError("Expected a single character format change")
    evidence = report["diffs"][0]["evidence"]
    for side, flag in (("left", not value), ("right", value)):
        item = evidence[side]
        if (not item or item["range"] != where or item["text"] != text
                or item.get("properties") != {key: flag}):
            raise ValueError("Format evidence differs from the requested toggle")
    original = paragraph["runs"]
    paragraph["runs"] = _toggle(original, where["start"], where["end"], key, value)
    try:
        if before != after:
            raise ValueError("Unexpected change in the reopened format inspection")
    finally:
        paragraph["runs"] = original


def _label_spans(pdf, page, boxes, label):
    """Cover one contiguous label exactly once, even when a cell wraps."""
    _, letters, centers = _extract(pdf, page)
    spans = []
    for x0, y0, x1, y1 in boxes:
        indices = [i for i, (x, y) in enumerate(centers) if x0 <= x <= x1 and y0 <= y <= y1]
        if not indices or indices[-1] - indices[0] + 1 != len(indices):
            raise ValueError("Pixel change is outside the requested printed label")
        spans.append((indices[0], indices[-1] + 1))
    # Visual regions are in page coordinates, which may differ from reading order.
    ordered = sorted(spans)
    if (not ordered or any(end != start for (_, end), (start, _) in pairwise(ordered))
            or letters[ordered[0][0]:ordered[-1][1]] != label):
        raise ValueError("Pixel change is outside the requested printed label")
    return spans


def check_label(left, right, text, visual, pages):
    """Require the same printed label in every affected region on both sides."""
    label = unicodedata.normalize("NFKC", text)
    regions = {page - 1: [] for page in pages}
    if not label.isalnum() or not regions:
        raise ValueError("Expected a visible alphanumeric label")
    for diff in visual["diffs"]:
        page = diff["left"]["page"]
        if page not in regions or diff["right"]["page"] != page:
            raise ValueError("Unexpected page for the requested printed label")
        regions[page].append(diff)
    if any(not 1 <= len(group) <= len(label) for group in regions.values()):
        raise ValueError("Expected localized regions on every requested page")
    a, b = PdfReader(left, strict=True), PdfReader(right, strict=True)
    for page, (x, y) in enumerate(zip(a.pages, b.pages, strict=True), 1):
        if x.extract_text() != y.extract_text():
            raise ValueError(f"Printed text changed during formatting on page {page}")
    with closing(pdfium.PdfDocument(left)) as original, closing(pdfium.PdfDocument(right)) as saved:
        for page, group in regions.items():
            before = _label_spans(original, page, [r["left"]["bbox"] for r in group], label)
            after = _label_spans(saved, page, [r["right"]["bbox"] for r in group], label)
            if before != after:
                raise ValueError("The printed label changed position in the text")
