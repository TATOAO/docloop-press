"""Join named Word bookmarks to their paired start and end positions."""

from __future__ import annotations

from dataclasses import dataclass

from .binary import check, positions, slice_at, u16


@dataclass(frozen=True, slots=True)
class Bookmark:
    name: str
    start: int
    end: int
    flags: int


def read_bookmarks(binary):
    names = binary.entry(21)
    if not names:
        return ()
    count = u16(names, 2)
    check(u16(names) == 0xFFFF and count <= 0x3FFC and not u16(names, 4), "Invalid bookmark names")
    if not count:
        return ()
    # Plcfbkf contains a two-byte index into Plcfbkl. Bookmarks can
    # overlap or nest, so the order of their ends can differ from starts.
    data = binary.entry(22)
    starts, ends = positions(data, 4), positions(binary.entry(23), 0)
    check(len(starts) == len(ends) == count + 1, "Mismatched Word bookmark tables")
    cursor, used, result = 6, set(), []
    for i in range(count):
        length = u16(names, cursor)
        check(length <= 40, "Invalid Word bookmark length")
        name = slice_at(names, cursor + 2, length * 2).decode("utf-16-le")
        cursor += 2 + length * 2
        pos = 4 * (len(starts) + i)
        end = u16(data, pos)
        check(end < count and end not in used and starts[i] <= ends[end] <= binary.total,
              "Invalid Word bookmark range")
        used.add(end)
        # Bookmark positions are absolute CPs, even inside note and header stories.
        result.append(Bookmark(name, binary.coords.index(starts[i]),
                               binary.coords.index(ends[end]), u16(data, pos + 2)))
    return tuple(result)
