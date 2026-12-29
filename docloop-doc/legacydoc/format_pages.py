"""Pack MS-DOC character and paragraph properties into 512-byte FKPs.

An FKP grows from both ends. File offsets and record references grow up,
variable-size records grow down. References are measured in two-byte units.
The paragraph table partitions paragraphs *even for identical formatting*.
"""

from __future__ import annotations

import struct
from itertools import pairwise

from .binary import MAX_RUNS, check, positions, supported, u16, u32
from .officeart import record, records


def _record(raw, paragraph):
    if not raw:
        return b""
    if paragraph:
        supported(len(raw) <= 487, "Paragraph properties need external storage")
        if len(raw) % 2:
            return bytes([(len(raw) + 1) // 2]) + raw
        return bytes([0, len(raw) // 2]) + raw
    supported(len(raw) <= 255, "Character properties exceed 255 bytes")
    return bytes([len(raw)]) + raw


class Pages:
    """Build FKPs in text-relative byte positions, then finalize their FCs."""

    def __init__(self, runs, width, paragraph=False):
        self.pages = []
        self._begin(0)
        limit = 29 if paragraph else 101
        stride = 13 if paragraph else 1
        for count, (end, run) in enumerate(runs, 1):
            supported(count <= MAX_RUNS, "Too many format runs after editing")
            record = _record(run.raw, paragraph)
            offset = self._offset(record)
            n = len(self.positions)
            if n > limit or 4 * (n + 1) + n * stride > min(offset, self.cursor):
                supported(n > 1, "Property record does not fit a format page")
                self._finish()
                self._begin(self.positions[-1])
                offset = self._offset(record)
            if record and record not in self.shared:
                self.cursor = offset
                self.shared[record] = offset
                self.page[offset:offset + len(record)] = record
            self.refs.append(offset // 2 if record else 0)
            if paragraph:
                self.refs.extend(run.phe or bytes(12))
            check(self.positions[-1] < end * width, "Empty or unordered format run")
            self.positions.append(end * width)
        check(len(self.positions) > 1, "Missing formatting after edit")
        self._finish()

    def _begin(self, start):
        self.page = bytearray(512)
        self.positions = [start]
        self.refs = bytearray()
        self.shared = {}
        self.cursor = 511

    def _offset(self, record):
        return self.shared.get(record, (self.cursor - len(record)) & ~1) if record else self.cursor

    def _finish(self):
        supported(len(self.pages) < 32768, "Too many format pages after editing")
        offset = 4 * len(self.positions)
        self.page[offset:offset + len(self.refs)] = self.refs
        self.page[-1] = len(self.positions) - 1
        self.pages.append((self.positions, self.page))

    def place(self, word, text_start, slots):
        fcs = [text_start]
        for (relative, page), slot in zip(self.pages, slots, strict=True):
            struct.pack_into(f"<{len(relative)}I", page, 0, *(text_start + fc for fc in relative))
            word[slot:slot + 512] = page
            fcs.append(text_start + relative[-1])
        return struct.pack(f"<{len(fcs) + len(slots)}I", *fcs, *(slot // 512 for slot in slots))


def _picture_ranges(binary):
    """Account for delayed OfficeArt BLIPs in the WordDocument stream."""
    data = binary.entry(50)
    if not data:
        return
    root, _ = record(memoryview(data), 0)
    check(root.kind == 0xF000, "Invalid OfficeArt drawing group")
    for store in records(root.body):
        if store.kind != 0xF001:
            continue
        for item in records(store.body):
            if item.kind != 0xF007:
                continue
            body = item.body
            check(len(body) >= 36 and len(body) >= 36 + body[33],
                  "Truncated OfficeArt image entry")
            if len(body) == 36 + body[33] and u32(body, 24):
                offset = u32(body, 28)
                if offset != 0xFFFFFFFF:
                    picture, end = record(memoryview(binary.word), offset)
                    check(binary.fib_end <= offset and end <= binary.cb_mac
                          and 0xF018 <= picture.kind <= 0xF117, "Invalid delayed picture")
                    yield offset, end


def check_extents(binary):
    """Require that mutable text and formatting do not alias any other data."""
    slots = []
    for kind in (12, 13):
        table = binary.entry(kind)
        if table:
            count = len(positions(table, 4))
            slots.extend((u32(table, 4 * (count + i)) & 0x3FFFFF) * 512 for i in range(count - 1))
    intervals = [(p.fc, p.limit) for p in binary.pieces] + [(fc, fc + 512) for fc in slots]
    sed = binary.entry(6)
    if sed:
        count = len(positions(sed, 12))
        sections = {u32(sed, 4 * count + 12 * i + 2) for i in range(count - 1)}
        for fc in sections - {0xFFFFFFFF}:
            end = fc + 2 + u16(binary.word, fc)
            check(binary.fib_end <= fc < end <= binary.cb_mac, "Invalid section property range")
            intervals.append((fc, end))
    pictures = set(_picture_ranges(binary))
    intervals.extend(pictures)
    check(all(a[1] <= b[0] for a, b in pairwise(sorted(intervals))),
          "Overlapping Word text, formatting, pictures or section properties")
    return slots, max((end for _, end in pictures), default=0)
