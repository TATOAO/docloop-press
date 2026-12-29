"""Advisory PDF diagnostics for published DOC/PDF pairs, independent of loupe.

Extractable text is a proxy for painted text. PDFium's character reading order
can differ across exporters (particularly for tables or headers). A character
histogram helps distinguish that from missing text but cannot establish order.
Invisible and clip-only text are excluded. Transparency, occlusion, graphics,
images, custom UserUnit scaling and punctuation require separate inspection.
"""

from __future__ import annotations

import ctypes
import math
import statistics
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from itertools import product
from pathlib import Path

import pypdfium2 as pdfium
from pypdfium2 import raw
from rapidfuzz.distance import Levenshtein


def _wide_box(text, i, width):
    """Flag implausibly wide boxes without removing them from any score."""
    # Some PDFs draw at 1 pt with a scaled text matrix. Compare against
    # the transformed em square's horizontal extent, including any shear.
    matrix = raw.FS_MATRIX()
    if not raw.FPDFText_GetMatrix(text, i, ctypes.byref(matrix)):
        return False
    em = raw.FPDFText_GetFontSize(text, i) * (abs(matrix.a) + abs(matrix.c))
    return 0 < 2 * em < width


def _extract(doc, index, *, diagnostics=None):
    if index >= len(doc):
        return None, "", []
    chars, centers = [], []
    with closing(doc[index]) as page, closing(page.get_textpage()) as text:
        size = list(page.get_size())
        left, bottom, right, top = page.get_bbox()
        turn = page.get_rotation() // 90
        if not all(math.isfinite(v) and v > 0 for v in size):
            raise ValueError("Invalid page size")
        if text.count_chars() > 100_000:
            raise ValueError("More than 100,000 PDF characters on a single page")
        for i in range(text.count_chars()):
            # get_text_range() may insert or drop characters. Use the same
            # PDFium character index for Unicode, the text object and its box.
            code = raw.FPDFText_GetUnicode(text, i)
            if not 0 < code <= 0x10FFFF or raw.FPDFText_HasUnicodeMapError(text, i):
                continue
            units = [c for c in unicodedata.normalize("NFKC", chr(code)) if c.isalnum()]
            if not units:
                continue
            obj = raw.FPDFText_GetTextObject(text, i)
            if not obj or raw.FPDFTextObj_GetTextRenderMode(obj) in (
                raw.FPDF_TEXTRENDERMODE_INVISIBLE, raw.FPDF_TEXTRENDERMODE_CLIP
            ):
                continue
            x0, y0, x1, y1 = text.get_charbox(i)
            x, y = (x0 + x1) / 2, (y0 + y1) / 2
            if not (x0 < x1 and y0 < y1 and left <= x <= right and bottom <= y <= top):
                continue
            # Display coordinates relative to the top left after cropping and rotation.
            point = ((x - left, top - y), (y - bottom, x - left),
                     (right - x, y - bottom), (top - y, right - x))[turn]
            chars.extend(units)
            centers.extend([point] * len(units))
            if diagnostics is not None and _wide_box(text, i, x1 - x0):
                diagnostics["wide_box_chars"] += len(units)
    return size, "".join(chars), centers


def _align(a, b, centers_a, centers_b):
    if a == b:
        return 0, [math.dist(x, y) for x, y in zip(centers_a, centers_b)]
    # Backtracking an edit script can use quadratic space. Keep exact text
    # scores for unusually dense pages, and omit the position statistics.
    if len(a) * len(b) > 100_000_000:
        return Levenshtein.distance(a, b), None
    edits, distances = 0, []
    for tag, i, end_i, j, end_j in Levenshtein.opcodes(a, b):
        if tag == "equal":
            distances.extend(math.dist(centers_a[i + k], centers_b[j + k])
                             for k in range(end_i - i))
        else:
            edits += max(end_i - i, end_j - j)
    return edits, distances


def _spatial(a, b, centers_a, centers_b):
    """Pair equal characters nearest-first, regardless of text extraction order.

    A 3 pt square grid limits each search to nine cells. For N units and K
    candidate pairs this takes O(N + K log K) time and O(N + K) space.
    Capping K bounds the work even on pages with dense overprinted text.
    """
    left = Counter(zip(a, centers_a))
    right = Counter(zip(b, centers_b))
    if left == right:
        return len(a), len(a)
    buckets = defaultdict(list)
    for target in right:
        char, (x, y) = target
        buckets[char, int(x // 3), int(y // 3)].append(target)
    pairs, checked = [], 0
    for source in left:
        char, (x, y) = source
        col, row = int(x // 3), int(y // 3)
        for dx, dy in product((-1, 0, 1), repeat=2):
            nearby = buckets.get((char, col + dx, row + dy), ())
            checked += len(nearby)
            if checked > 250_000:
                return None
            for target in nearby:
                distance = math.dist(source[1], target[1])
                if distance <= 3:
                    pairs.append((distance, source, target))

    # Ties use coordinates. Greedy counts are conservative when multiple
    # assignments are possible. Keep multiplicity for overprints and ligatures.
    near = total = 0
    for distance, source, target in sorted(pairs):
        used = min(left[source], right[target])
        left[source] -= used
        right[target] -= used
        total += used
        if distance <= 1:
            near += used
    return near, total


def _stats(n, m, edits, denominator, distances, spatial):
    matched = None if distances is None else len(distances)
    near, total = spatial or (None, None)
    if distances:
        distances.sort()
    return {
        "reference_chars": n,
        "candidate_chars": m,
        "alnum_edits": edits,
        "alnum_denominator": denominator,
        "alnum_similarity": 1 - edits / denominator if denominator else None,
        "matched_chars": matched,
        "reference_coverage": matched / n if n and matched is not None else None,
        "candidate_coverage": matched / m if m and matched is not None else None,
        "center_median_pt": statistics.median(distances) if distances else None,
        "center_p95_pt": distances[math.ceil(0.95 * matched) - 1] if distances else None,
        "spatial_1pt_matches": near,
        "spatial_1pt_ratio": near / denominator if denominator and near is not None else None,
        "spatial_3pt_matches": total,
        "spatial_3pt_ratio": total / denominator if denominator and total is not None else None,
    }


def measure(reference: Path, candidate: Path) -> dict:
    """Return pagewise and aggregate diagnostics without disclosing document text."""
    ref_counts, cand_counts = Counter(), Counter()
    pages, offsets = [], []
    spatial = (0, 0)
    edits = denominator = 0
    with pdfium.PdfDocument(reference) as ref, pdfium.PdfDocument(candidate) as cand:
        nr, nc = len(ref), len(cand)
        if min(nr, nc) == 0 or max(nr, nc) > 1000:
            raise ValueError("Expected 1 to 1,000 pages per PDF")
        for index in range(max(nr, nc)):
            left, right = Counter(), Counter()
            sa, a, ca = _extract(ref, index, diagnostics=left)
            sb, b, cb = _extract(cand, index, diagnostics=right)
            ref_counts.update(a)
            cand_counts.update(b)
            page_denominator = max(len(a), len(b))
            denominator += page_denominator
            if denominator > 1_000_000:
                raise ValueError("More than 1,000,000 normalized characters across page pairs")
            cost, shifts = _align(a, b, ca, cb)
            pairs = _spatial(a, b, ca, cb)
            if spatial is None or pairs is None:
                spatial = None
            else:
                spatial = (spatial[0] + pairs[0], spatial[1] + pairs[1])
            edits += cost
            if shifts is None:
                offsets = None
            elif offsets is not None:
                offsets.extend(shifts)
            pages.append({
                "page": index,
                "reference_size_pt": sa,
                "candidate_size_pt": sb,
                "reference_wide_box_chars": left["wide_box_chars"],
                "candidate_wide_box_chars": right["wide_box_chars"],
                "size_delta_pt": [y - x for x, y in zip(sa, sb)] if sa and sb else None,
                **_stats(len(a), len(b), cost, page_denominator, shifts, pairs),
            })

    n, m = ref_counts.total(), cand_counts.total()
    overlap = (ref_counts & cand_counts).total()
    return {
        "method": {
            "chars": "PDFium extraction order, case-sensitive per-character NFKC alphanumerics",
            "alnum_similarity": "1 - sum(page Levenshtein edits) / sum(page max character counts)",
            "alnum_overlap": "multiset intersection / max document character count, ignores order and pages",
            "coverage": "Equal characters aligned on each page / characters on the indicated side. "
                        "Extraction order affects alignment.",
            "centers": "Euclidean distance in pt for equal units in pagewise alignment, nearest-rank p95",
            "wide_box_chars": "Normalized characters in boxes wider than twice the projected em. "
                              "Centers may be unreliable. All characters remain in the measurements.",
            "spatial": "Greedy nearest-first one-to-one equal characters on each page, "
                       "center distance <= 1 or 3 pt, divided by alnum_denominator",
            "limits": "Text extraction omits images, punctuation and unmappable characters. "
                      "Null for absent data. Per page, over 100M alignment cells on unequal text "
                      "omits aligned positions, over 250k nearby pairs omits spatial scores.",
        },
        "reference_pages": nr,
        "candidate_pages": nc,
        "reference_wide_box_chars": sum(p["reference_wide_box_chars"] for p in pages),
        "candidate_wide_box_chars": sum(p["candidate_wide_box_chars"] for p in pages),
        "alnum_overlap": overlap / max(n, m) if max(n, m) else None,
        **_stats(n, m, edits, denominator, offsets, spatial),
        "pages": pages,
    }
