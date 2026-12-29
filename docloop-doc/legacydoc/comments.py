"""Read Word annotation owners and connect comment stories to body ranges."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .binary import check, positions, slice_at, u16, u32


@dataclass(frozen=True, slots=True)
class Comment:
    reference: int
    selection: tuple[int, int] | None
    metadata: dict


def _owners(data):
    names, cursor = [], 0
    while cursor < len(data):
        size = u16(data, cursor)
        check(size < 56 and len(names) < 0x7FFF, "Invalid annotation owner table")
        names.append(slice_at(data, cursor + 2, size * 2).decode("utf-16-le"))
        cursor += 2 + size * 2
    return names


def _ranges(b):
    """Join SttbfAtnBkmk to the start PLC and then the indexed end PLC."""
    tags = b.entry(37)
    if not tags:
        return {}
    extend, count, extra = struct.unpack_from("<HHH", tags)
    check(extend == 0xFFFF and count <= 0x3FFC and extra == 10 and len(tags) == 6 + count * 12,
          "Invalid annotation bookmarks")
    if not count:
        return {}
    first = b.entry(42)
    starts, ends = positions(first, 4), positions(b.entry(43), 0)
    check(len(starts) == len(ends) == count + 1, "Mismatched annotation bookmark tables")
    result = {}
    for i in range(count):
        size, _, tag = struct.unpack_from("<HHI", tags, 6 + 12 * i)
        j = u16(first, 4 * (len(starts) + i))
        check(size == 0 and tag not in result and j < count and starts[i] <= ends[j] <= b.bounds[1],
              "Invalid annotation bookmark range")
        result[tag] = b.coords.index(starts[i]), b.coords.index(ends[j])
    return result


def read_comments(b):
    refs = b.entry(4)
    if not refs:
        return {}
    names = _owners(b.entry(36))
    selections = _ranges(b)
    cps = positions(refs, 30, limit=0x7FFF)
    extra = b.entry(112)
    check(not extra or len(extra) == (len(cps) - 1) * 18, "Invalid annotation details")
    comments = {}
    for i, cp in enumerate(cps[:-1]):
        check(cp < b.bounds[1], "Comment reference outside the body")
        raw = 4 * len(cps) + i * 30
        length, index, tag = u16(refs, raw), u16(refs, raw + 20), u32(refs, raw + 26)
        check(length <= 9, "Invalid annotation initials")
        info = {}
        if length:
            info["initials"] = slice_at(refs, raw + 2, length * 2).decode("utf-16-le")
        if index < len(names):
            info["author"] = names[index]
        if extra:
            date, depth, parent, flags = struct.unpack_from("<I2xIiI", extra, 18 * i)
            if date:
                info["dttm"] = extra[18 * i:18 * i + 4].hex()
            if depth:
                check(0 <= i + parent < len(cps) - 1 and parent != 0, "Invalid parent comment")
                info["parent"] = f"word/comments.xml#{i + parent + 1}"
            if flags & 2:
                info["ink"] = True
        story = f"word/comments.xml#{i + 1}"
        comments[story] = Comment(b.coords.index(cp), selections.get(tag), info)
    return comments
