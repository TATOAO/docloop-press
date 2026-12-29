"""Move MS-DOC character positions after length-changing edits.

Most PLCs address individual stories. Bookmarks and proofing ranges span the
whole piece table instead. Physical FCs, scalar indices and relative CPs must
never be advanced by the same generic byte or character count.
"""

from __future__ import annotations

import struct
from bisect import bisect_left, bisect_right
from itertools import accumulate, pairwise

from .binary import MAX_UNITS, Coordinates, check, positions, supported, u16, u32, units
from .numbering import list_positions

# FibRgFcLcb slot -> (record size, story number in FibRgLw97).
# None denotes the concatenation of all stories.
_PLCS = {
    2: (2, 0), 3: (0, 1), 4: (30, 0), 5: (0, 3), 6: (12, 0), 11: (0, 2),
    16: (2, 0), 17: (2, 2), 18: (2, 1), 19: (2, 3),  # Fields
    40: (26, 0), 41: (26, 2),  # Floating shapes
    46: (2, 0), 47: (0, 4), 48: (2, 4),
    54: (12, 0), 55: (2, None),
    56: (22, 5), 57: (2, 5), 58: (22, 6), 59: (2, 6),  # Textboxes and fields
    75: (6, 5), 76: (6, 6),  # Textbox flows
    89: (4, None), 90: (2, None), 98: (2, None),
    110: (20, None),
    115: (6, None), 117: (4, None), 121: (6, None), 122: (4, None),
    124: (4, 0), 125: (0, 0), 132: (2, None),
}
_ANCHORS = {2, 4, 16, 17, 18, 19, 40, 41, 46, 48, 54, 57, 59}
_STRICT = _ANCHORS | {3, 5, 6, 47, 56, 58, 75, 76, 89}
# Deprecated layout, list and paragraph-mark caches. Keep their bytes
# opaque but withdraw stale pointers when repacking text and format pages.
_CACHES = {8, *range(63, 69), 86, 88, *range(102, 108), 128, 129, 130, 133, 134, 135,
           *range(146, 164)}
# Grammar cookies include opaque per-checker data and sentence lengths.
# Moving only their start positions would leave stale ranges in the file.
_GRAMMAR_COOKIES = {62, 101, 116}


def check_anchors(binary):
    """A PLC entry must describe a real character in the corresponding story."""
    for index in _ANCHORS:
        data = binary.entry(index)
        if not data:
            continue
        stride, story = _PLCS[index]
        start, stop = binary.bounds[story:story + 2]
        cps = positions(data, stride, strict=True)
        for i, cp in enumerate(cps[:-1]):
            check(cp < stop - start, "Invalid anchored character positions")
            pos = 4 * len(cps) + stride * i
            if index in (2, 46):  # Auto-numbered note or custom reference.
                if not u16(data, pos):
                    continue
                marker = 2
            elif index in (40, 41):
                marker = 8
            elif index == 4:
                marker = 5
            elif index == 54:
                continue  # Master-document subdocument.
            else:
                marker = data[pos] & 31
                check(marker in (19, 20, 21), "Invalid field descriptor")
            check(ord(binary.text[binary.coords.index(start + cp)]) == marker,
                  "Word anchor disagrees with the text")


class Relocation:
    def __init__(self, binary, edits):
        self.binary = binary
        self.edits = edits
        self.replacements = {}
        self.starts = [binary.coords.cp(a) for a, _, _ in edits]
        self.stops = [binary.coords.cp(b) for _, b, _ in edits]
        self.deltas = [units(value) - (b - a) for a, b, (_, _, value)
                       in zip(self.starts, self.stops, edits, strict=True)]
        self.inserted = {}
        for start, stop, delta in zip(self.starts, self.stops, self.deltas, strict=True):
            if start == stop:
                self.inserted[start] = self.inserted.get(start, 0) + delta
        self.shifts = list(accumulate(self.deltas, initial=0))
        self.bounds = tuple(self.move(cp) for cp in binary.bounds)
        self.total = binary.total + self.shifts[-1]
        supported(self.bounds[-1] <= MAX_UNITS, "Edited text exceeds four million UTF-16 units")

    def move(self, cp, anchor=False):
        """A boundary stays before inserted text. Anchors follow the character."""
        i = bisect_left(self.starts, cp) if not anchor else bisect_right(self.starts, cp)
        if i and cp < self.stops[i - 1]:
            supported(not anchor, "Cannot delete an anchored character")
            # Keep a bookmark or proofing boundary inside replaced text at
            # its previous scalar offset, clipped to the inserted interval.
            start, _, text = self.edits[i - 1]
            if i not in self.replacements:
                self.replacements[i] = Coordinates(text)
            offset = min(len(text), self.binary.coords.index(cp) - start)
            return self.starts[i - 1] + self.shifts[i - 1] + self.replacements[i].cp(offset)
        return cp + self.shifts[i]

    def update(self, image):
        old = self.binary
        sizes = [b - a for a, b in pairwise(self.bounds)]
        struct.pack_into("<3i4x4i", image.word, 76, *sizes)
        caches = _CACHES | _GRAMMAR_COOKIES if self.starts else _CACHES
        for i in caches:
            if i < len(old.directory) and old.directory[i][1]:
                struct.pack_into("<II", image.word, 154 + 8 * i, 0, 0)
        dop = bytearray(old.dop)
        dop[6] &= ~2  # fExactCWords: statistics must be recalculated.
        if self.starts:
            dop[4] &= ~0xC0  # fSplAllDone, fSplAllClean
            if len(dop) >= 412:
                dop[410] &= ~0x60  # fGramAllDone, fGramAllClean
        if old.directory[86][1] and len(dop) >= 412:
            dop[411] |= 4  # fDiskLvcInvalid
            if len(dop) >= 476:
                struct.pack_into("<I", dop, 472, 0)  # cpMaxListCacheMainDoc
        if self.starts and len(dop) >= 594:
            # Dop2002.cpMinRM* are story-relative lower bounds on revisions.
            # Some writers emit 0x7FFFFFFF for a story with no revisions.
            for i, (start, stop) in enumerate(pairwise(old.bounds)):
                offset = 562 + i * 4
                cp = u32(dop, offset)
                if 0 < cp <= stop - start:
                    struct.pack_into("<I", dop, offset, self.move(start + cp) - self.bounds[i])
        image.write(31, dop)
        if not self.starts:
            return
        # Equal CP counts may still move a boundary inside a replacement
        # when a pair of BMP characters is replaced by a surrogate pair.
        for index, (stride, story) in _PLCS.items():
            data = old.entry(index)
            if data:
                image.write(index, self._plc(data, index, stride, story))
        self._selections(image, 22, None)  # Named bookmarks across all stories.
        self._selections(image, 42, 0)  # Comment ranges in the main story.
        lfo = bytearray(old.entry(74))
        if lfo and lfo != bytes(4):
            # LFOData.cp names the first paragraph using a list override.
            for offset in list_positions(old):
                cp = u32(lfo, offset)
                if cp != 0xFFFFFFFF:
                    check(cp < old.bounds[1], "Invalid list start")
                    struct.pack_into("<I", lfo, offset, self.move(cp))
            image.write(74, lfo)
        if old.entry(93):
            # PlcfTch: recommended cache-undefined form (MS-DOC 2.8).
            image.write(93, struct.pack("<5I", 0, sizes[0], sizes[0] + 2, 0, 1))
        selection = bytearray(old.entry(30))
        if selection:
            check(len(selection) == 36, "Malformed saved selection")
            for offset in (4, 8, 20, 28):
                cp = u32(selection, offset)
                if cp <= old.bounds[1] and (offset != 28 or u16(selection) & 0x2800 == 0x2000):
                    struct.pack_into("<I", selection, offset, self.move(cp))
            image.write(30, selection)

    def _selections(self, image, index, story):
        """Keep insertions at either edge outside the original selection."""
        first, last = self.binary.entry(index), self.binary.entry(index + 1)
        if not first and not last:
            return
        starts, ends = positions(first, 4), positions(last, 0)
        check(len(starts) == len(ends) and all(a <= b for table in (starts, ends)
                                              for a, b in pairwise(table)),
              "Inconsistent Word bookmark tables")
        moved = self._plc(first, index, 4, story)
        limits = self._plc(last, index + 1, 0, story)
        previous = -1
        used = set()
        for i, start in enumerate(starts[:-1]):
            # FBKF.ibkl indexes the matching end, which can be in a
            # different order for nested ranges and shared boundaries.
            j = u16(first, 4 * (len(starts) + i))
            check(j < len(ends) - 1 and j not in used and start <= ends[j],
                  "Invalid Word bookmark pairing")
            used.add(j)
            current = u32(moved, 4 * i)
            if start < ends[j]:
                # Only a zero-width insertion moves the start past new
                # text. A replacement at this position is still selected.
                current += self.inserted.get(start, 0)
            elif current < previous:
                # Keep empty points on the left unless a tied start has
                # already moved. Both halves of a point must stay together.
                current = previous
                struct.pack_into("<I", limits, 4 * j, current)
            supported(previous <= current <= u32(limits, 4 * j), "Edit would invert a bookmark")
            struct.pack_into("<I", moved, 4 * i, current)
            previous = current
        supported(all(a <= b for a, b in pairwise(positions(limits, 0))),
                  "Insertion would reorder tied bookmark ends")
        image.write(index, moved)
        image.write(index + 1, limits)

    def _plc(self, data, index, stride, story):
        old = self.binary
        cps = positions(data, stride, strict=index in _STRICT)
        base, bound = (0, old.total) if story is None else old.bounds[story:story + 2]
        origin = self.move(base)
        result = bytearray(data)
        previous = -1
        for i, cp in enumerate(cps):
            last = i == len(cps) - 1
            if last and cp > bound - base:
                # Real producers use several conventions for ignored sentinels:
                # a global length, a relative length + 1/2 or a fixed constant.
                if index == 54:  # PlcfWKB has a required ccpText + 2 sentinel.
                    value = self.bounds[1] + 2
                elif cp == old.total:
                    value = self.total
                elif cp <= bound - base + 2:
                    value = cp + self.move(bound) - origin - (bound - base)
                elif old.total < cp <= old.total + 2:
                    value = self.total + cp - old.total
                else:
                    value = max(cp, self.move(bound) - origin)
            else:
                check(base + cp <= bound, "Position outside a Word story")
                value = self.move(base + cp, index in _ANCHORS and not last) - origin
            if index in _STRICT and index != 89:
                supported(previous < value, "Edit would collapse a required Word text range")
                previous = value
            struct.pack_into("<I", result, 4 * i, value)
            if index == 110 and not last:
                size_at = 4 * len(cps) + i * stride + 8
                stop = cp + u32(data, size_at)
                check(stop <= old.total, "Invalid input-service range")
                struct.pack_into("<I", result, size_at, self.move(stop) - value)
        if index == 89:
            # AutoSummary ranges cannot be empty. A deletion may remove
            # entire ranges, unlike proofing tables where ties are allowed.
            moved = positions(result, stride)
            keep = [i for i, (a, b) in enumerate(pairwise(moved)) if a < b]
            if len(keep) < len(cps) - 1:
                offsets = [moved[i] for i in keep] + [moved[-1]]
                records = memoryview(data)[4 * len(cps):]
                return (struct.pack(f"<{len(offsets)}I", *offsets)
                        + b"".join(records[i * stride:(i + 1) * stride] for i in keep))
        return result
