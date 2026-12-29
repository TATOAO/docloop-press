"""Compatibility API for callers supplying pairs of plain body paragraphs.

The workflow addresses paragraphs by story and path. Here callers have only
text, so require an ordered one-to-one body match or an unambiguous complete
paragraph. Changes to structural characters or to encoded widths must fail.
"""

from __future__ import annotations

import re
import struct
from collections import Counter

from .binary import Binary, positions
from .errors import Failure
from .fields import Fields, read_descriptors
from .properties import Formats
from .save import guard_binary, patch_text


def _changes(binary, formats, before, after):
    _, end = binary.stories["body"]
    body = binary.text[:end]
    fields = Fields(binary, formats, 0, end, read_descriptors(binary, []))
    notes = {binary.coords.index(cp) for entry in (2, 46) if binary.entry(entry)
             for cp in positions(binary.entry(entry), 2)[:-1]}
    paragraphs, starts = [], []
    for match in re.finditer(r"[^\r\x07\f]+", body):
        if len(paragraphs) >= 100_000:
            raise ValueError("Too many paragraphs")
        # Count cached results when checking uniqueness. A field that
        # displays the same word as a literal paragraph is another match
        # even though this compatibility API cannot change that field.
        visible = "".join(body[a:b] for a, b, _ in fields.visible(*match.span()))
        text = visible.lstrip("\x08\x01").replace("\x08", "\ufffc").replace("\x01", "\ufffc")
        if text:
            paragraphs.append(text)
            # The actual bytes must form a single literal suffix. A prefix
            # can contain a floating object or a field with no result.
            at = match.end() - len(text)
            starts.append(at if body[at:match.end()] == text and not fields.inside(at) else None)
    pairs = []
    for previous, updated in zip(before, after, strict=True):
        old, new = previous.lstrip("\ufffc"), updated.lstrip("\ufffc")
        if len(old) != len(new):
            raise ValueError("Object marker changed")
        if old:
            pairs.append((old, new))
    visible = [old for old, _ in pairs]
    if paragraphs != visible:
        actual, expected = Counter(paragraphs), Counter(visible)
        by_text = dict(zip(paragraphs, starts))
        starts = [by_text[s] if actual[s] == expected[s] == 1 else None for s in visible]

    changes, last = [], -1
    for start, (old, new) in zip(starts, pairs, strict=True):
        if start is not None:
            if start <= last:
                raise ValueError("Paragraphs out of order")
            last = start
        if old == new:
            continue
        if start is None or re.search(r"[\x13-\x15]", old):
            raise ValueError("Ambiguous paragraph or field")
        for i, (a, b) in enumerate(zip(old, new), start):
            if a == b:
                continue
            direct = dict(formats.direct_char(binary.chars.at(i)))
            if (i in notes or not (a + b).isprintable() or "\ufffc" in (a, b)
                    or 0x6A09 in direct or direct.get(0x0855, b"\0")[0]):
                raise ValueError("Special character")
        changes.append((start, start + len(old), new))
    return changes


def patch_doc(source: bytes, before: list[str], after: list[str]) -> bytes | None:
    """Return a copy changed only at the replaced text bytes, or None."""
    if (len(before) != len(after) or before == after
            or any(len(a) != len(b) for a, b in zip(before, after))):
        return None
    try:
        b = Binary(source, editing=True)
        formats = Formats(b)
        guard_binary(b, pending=b.dop[5] & 128 or formats.revisions)
        changes = _changes(b, formats, before, after)
        if not changes:
            return None
        output = patch_text(b, changes)
        if output is None:
            return None
        reopened = Binary(output, editing=True)
        cursor = 0
        for start, stop, new in changes:
            if reopened.text[cursor:start] != b.text[cursor:start] or reopened.text[start:stop] != new:
                return None
            cursor = stop
        if reopened.text[cursor:] == b.text[cursor:] and reopened.pieces == b.pieces:
            return output
    except (Failure, OSError, ValueError, LookupError, TypeError, struct.error, RecursionError, OverflowError):
        return None
    return None
