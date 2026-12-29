"""Directional coverage of printed marks, including rules, pictures and punctuation."""

from __future__ import annotations

import math
from contextlib import closing

import pypdfium2 as pdfium
from PIL import Image, ImageChops


def _mask(doc, i):
    if i >= len(doc):
        return None
    with closing(doc[i]) as page:
        width, height = (math.ceil(v * 2) for v in page.get_size())
        if min(width, height) <= 0 or max(width, height) > 20000 or width * height > 12_000_000:
            raise ValueError("Page exceeds the ink comparison budget")
        with closing(page.render(scale=2)) as bitmap:
            return bitmap.to_pil().convert("L").point(lambda gray: 255 if gray < 192 else 0)


def _grow(mask: Image.Image, step: int):
    """Expand a square neighbourhood without wrapping across page edges."""
    width, height = mask.size
    for x, y in ((step, 0), (0, step)):
        before = mask.crop((-x, -y, width - x, height - y))
        after = mask.crop((x, y, width + x, height + y))
        mask = ImageChops.lighter(mask, ImageChops.lighter(before, after))
    return mask


def _covered(source, target):
    if source is None:
        return 0, 0, 0
    pixels = source.histogram()[255]
    if not pixels or target is None:
        return pixels, 0, 0
    # Keep the actual top left. Extend with unprinted pixels before measuring.
    w, h = max(source.width, target.width), max(source.height, target.height)
    if w * h > 12_000_000:
        raise ValueError("Combined page bounds exceed the ink comparison budget")
    if target.size != (w, h):
        target = target.crop((0, 0, w, h))
    if source.size != (w, h):
        source = source.crop((0, 0, w, h))
    # Two one-pixel expansions cover [-2, 2]. Shifting that mask by
    # four more pixels in either direction gives all of [-6, 6].
    near = _grow(_grow(target, 1), 1)
    return (pixels, ImageChops.darker(source, near).histogram()[255],
            ImageChops.darker(source, _grow(near, 4)).histogram()[255])


def _stats(counts):
    total, near, wide = counts
    return {"pixels": total, "within_1pt": near / total if total else None,
            "within_3pt": wide / total if total else None}


def coverage(reference, candidate):
    """No registration, rescaling or removal of mismatched pages."""
    pages = []
    ref, cand = [0] * 3, [0] * 3
    with pdfium.PdfDocument(reference) as left, pdfium.PdfDocument(candidate) as right:
        count = max(len(left), len(right))
        if not min(len(left), len(right)) or count > 1000:
            raise ValueError("Expected 1 to 1,000 pages per PDF")
        for i in range(count):
            a, b = _mask(left, i), _mask(right, i)
            ab, ba = _covered(a, b), _covered(b, a)
            pages.append({"page": i, "reference": _stats(ab), "candidate": _stats(ba)})
            for j in range(3):
                ref[j] += ab[j]
                cand[j] += ba[j]
    return {
        "method": "At 144 dpi, fraction of pixels with grayscale <192 that have another such "
                  "pixel on the opposite page within 1 or 3 pt on both axes. No alignment. "
                  "Dense text can match a nearby unrelated mark. Null means no printed marks.",
        "reference": _stats(ref), "candidate": _stats(cand), "pages": pages,
    }
