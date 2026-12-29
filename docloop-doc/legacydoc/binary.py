"""Read MS-DOC streams, character positions and physical format pages.

The file uses UTF-16 code units (CP), byte addresses in WordDocument (FC)
and small offsets into format pages. Public selectors use Unicode scalars.
Only here do we convert physical addresses into logical character positions.
"""

from __future__ import annotations

import io
import re
import struct
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import accumulate, pairwise
from typing import NamedTuple

import olefile

from .errors import Failure
from .files import screen_doc

FIB_VERSIONS = {0xC1: 93, 0xD9: 108, 0x101: 136, 0x10C: 164, 0x112: 183}
STORIES = ("body", "footnotes", "headers", "comments", "endnotes", "textboxes", "header_boxes")
MAX_UNITS = 4_000_000
MAX_RUNS = 250_000
MAX_PIECES = 100_000
# FcCompressed uses a fixed subset of Windows-1252. An unlisted byte has
# its own Unicode value, regardless of the document's language or locale.
_TRANSLATE = {b: bytes([b]).decode("cp1252") for b in (
    0x82, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89, 0x8A, 0x8B, 0x8C,
    0x91, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9A, 0x9B, 0x9C, 0x9F,
)}
_INVERSE = {ord(char): b for b, char in _TRANSLATE.items()}


def compressed(raw: bytes) -> str:
    return raw.decode("latin1").translate(_TRANSLATE)


def encode(text: str, width: int) -> bytes:
    if width == 2:
        return text.encode("utf-16-le")
    data = text.translate(_INVERSE).encode("latin1")
    if compressed(data) != text:
        raise ValueError("Not representable in an 8-bit Word piece")
    return data


def units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def check(condition, message):
    if not condition:
        raise Failure("invalid_input", message)


def supported(condition, message):
    if not condition:
        raise Failure("unsupported_feature", message)


def u16(data, pos=0):
    return struct.unpack_from("<H", data, pos)[0]


def i16(data, pos=0):
    return struct.unpack_from("<h", data, pos)[0]


def u32(data, pos=0):
    return struct.unpack_from("<I", data, pos)[0]


def slice_at(data, start, size):
    check(0 <= start <= start + size <= len(data), "Truncated Word structure")
    return data[start:start + size]


def positions(data, record_size, *, limit=MAX_RUNS, strict=False):
    """Read a PLC with n+1 positions and n fixed-size records."""
    n, rem = divmod(len(data) - 4, 4 + record_size)
    check(n >= 0 and not rem, "Malformed Word position table")
    supported(n <= limit, "Position table exceeds the record limit")
    cp = struct.unpack_from(f"<{n + 1}I", data)
    if strict:
        check(all(a < b for a, b in pairwise(cp)), "Unordered Word position table")
    return cp


class Coordinates:
    """Sparse index for supplementary characters. BMP-only documents are 1:1."""

    def __init__(self, text):
        self.size = len(text)
        self.scalars = [m.start() for m in re.finditer(r"[\U00010000-\U0010ffff]", text)]
        self.trails = [i + offset + 1 for i, offset in enumerate(self.scalars)]

    def cp(self, index):
        check(0 <= index <= self.size, "Invalid character index")
        return index + bisect_left(self.scalars, index)

    def index(self, cp):
        before = bisect_left(self.trails, cp)
        check(before == len(self.trails) or self.trails[before] != cp,
              "Word offset splits a surrogate pair")
        check(0 <= cp - before <= self.size, "Invalid character position")
        return cp - before


class Piece(NamedTuple):
    cp: int
    stop: int
    fc: int
    width: int
    prm: int
    flags: int

    @property
    def limit(self):
        return self.fc + self.width * (self.stop - self.cp)


@dataclass(frozen=True, slots=True)
class Run:
    start: int
    stop: int
    raw: bytes
    prm: int = 0
    phe: bytes = b""  # Paragraph height records accompany the PAPX.


class Runs:
    def __init__(self, items):
        self.items = tuple(items)
        self.starts = tuple(r.start for r in self.items)

    def at(self, index):
        n = bisect_right(self.starts, index) - 1
        check(n >= 0 and index < self.items[n].stop, "Missing formatting for character")
        return self.items[n]

    def between(self, start, stop):
        n = max(0, bisect_right(self.starts, start) - 1)
        while n < len(self.items) and self.items[n].start < stop:
            yield self.items[n]
            n += 1


class Binary:
    """An immutable source snapshot. Text and runs include all subdocuments."""

    def __init__(self, source, *, editing=False):
        self.info = screen_doc(source, editing=editing)
        self.editing = editing
        self.source = source
        try:
            with olefile.OleFileIO(io.BytesIO(source)) as ole:
                self.word = ole.openstream("WordDocument").read()
                self.table = ole.openstream(self.info["table"]).read()
                self.data = ole.openstream("Data").read() if ole.exists("Data") else b""
            self._read_fib()
            self._read_pieces()
            self.chars = self._runs(12)
            self.paras = self._runs(13)
        except (OSError, KeyError, ValueError, IndexError, OverflowError, struct.error) as exc:
            raise Failure("invalid_input", f"Malformed binary Word data: {exc}") from exc

    def _read_fib(self):
        w = self.word
        check(u16(w, 32) == 14 and u16(w, 62) == 22, "Unexpected FIB layout")
        count = u16(w, 152)
        extra = 154 + 8 * count
        n = u16(w, extra)
        version = u16(w, extra + 2) if n else u16(w, 2)
        supported(FIB_VERSIONS.get(version) == count and n in (0, 2, 5), "Unsupported FIB version")
        self.directory = tuple(struct.iter_unpack("<II", w[154:extra]))
        self.fib_end = extra + 2 + n * 2
        self.cb_mac = u32(w, 64)
        check(self.fib_end < self.cb_mac <= len(w), "Invalid WordDocument length")
        sizes = struct.unpack_from("<3i4x4i", w, 76)
        check(sizes[0] > 0 and min(sizes) >= 0, "Invalid Word story size")
        supported(sum(sizes) <= MAX_UNITS, "Document exceeds four million UTF-16 units")
        self.bounds = tuple(accumulate(sizes, initial=0))
        self.total = self.bounds[-1] + int(any(sizes[1:]))
        self.dop = self.entry(31)
        check(len(self.dop) >= 84, "Missing document properties")

    def entry(self, index):
        if index >= len(self.directory):
            return b""
        pos, size = self.directory[index]
        return slice_at(self.table, pos, size) if size else b""

    def _read_pieces(self):
        data = self.entry(33)
        cursor = 0
        self.prcs = []
        while data[cursor] == 1:
            size = u16(data, cursor + 1)
            supported(len(self.prcs) < 32768 and size <= 0x3FA2, "Oversized piece attributes")
            self.prcs.append(slice_at(data, cursor + 3, size))
            cursor += 3 + size
        check(data[cursor] == 2 and u32(data, cursor + 1) == len(data) - cursor - 5,
              "Malformed Word piece directory")
        self.pcdt_offset = cursor
        plc = data[cursor + 5:]
        cps = positions(plc, 8, limit=MAX_PIECES, strict=True)
        check(cps[0] == 0 and cps[-1] == self.total, "Story lengths disagree with the piece table")
        pieces, parts, intervals = [], [], []
        for i, (start, stop) in enumerate(pairwise(cps)):
            flags, packed, prm = struct.unpack_from("<HIH", plc, 4 * len(cps) + 8 * i)
            width = 1 if packed & 0x40000000 else 2
            check(not packed & 0x80000000 and (width == 2 or not packed & 1), "Invalid piece address")
            fc = (packed & 0x3FFFFFFF) // (2 if width == 1 else 1)
            piece = Piece(start, stop, fc, width, prm, flags)
            check(self.fib_end <= fc < piece.limit <= self.cb_mac, "Text outside WordDocument")
            check(not prm & 1 or prm >> 1 < len(self.prcs), "Invalid piece property index")
            raw = self.word[fc:piece.limit]
            parts.append(compressed(raw) if width == 1 else raw.decode("utf-16-le"))
            pieces.append(piece)
            intervals.append((fc, piece.limit))
        intervals.sort()
        check(all(a[1] <= b[0] for a, b in pairwise(intervals)), "Overlapping Word text pieces")
        self.pieces = tuple(pieces)
        self.text = "".join(parts)
        self.coords = Coordinates(self.text)
        self.stories = dict(zip(STORIES, pairwise(self.coords.index(cp) for cp in self.bounds), strict=True))

    def _pages(self, number):
        """Map physical byte offsets to unchanged CHPX/PAPX records."""
        directory = self.entry(number)
        if not directory:
            return []
        boundaries = positions(directory, 4, limit=32768, strict=True)
        word, is_para = self.word, number == 13
        stride = 13 if is_para else 1
        records = []
        used = set()
        for i, (first, last) in enumerate(pairwise(boundaries)):
            offset = (u32(directory, 4 * (len(boundaries) + i)) & 0x3FFFFF) * 512
            check(self.fib_end <= offset and offset + 512 <= self.cb_mac and offset not in used,
                  "Out-of-bounds or repeated formatting page")
            used.add(offset)
            page = word[offset:offset + 512]
            count = page[-1]
            limit = (count + 1) * 4
            check(count and limit + count * stride <= 511, "Invalid formatting page count")
            fcs = struct.unpack_from(f"<{count + 1}I", page)
            check(fcs[0] == first and fcs[-1] == last, "Formatting page boundaries disagree")
            for j, (fc, end) in enumerate(pairwise(fcs)):
                check(fc < end, "Unordered format runs")
                slot = limit + j * stride
                pos = page[slot] * 2
                raw = b""
                if pos:
                    check(pos >= limit + count * stride and pos < 511, "Invalid format record")
                    size = page[pos]
                    pos += 1
                    if is_para:
                        if size:
                            size = 2 * size - 1
                        else:
                            size = 2 * page[pos]
                            pos += 1
                        check(size >= 2, "Missing paragraph style index")
                    check(pos + size <= 511, "Truncated format record")
                    raw = page[pos:pos + size]
                records.append((fc, end, raw, page[slot + 1:slot + stride]))
            supported(len(records) <= MAX_RUNS, "Too many formatting runs")
        return records

    def _runs(self, number):
        """Join physical runs through the piece table, preserving CP order."""
        records = self._pages(number)
        starts = [r[0] for r in records]
        runs = []
        for piece in self.pieces:
            fc = piece.fc
            while fc < piece.limit:
                # Some writers omit CHPX for the final paragraph mark.
                # Only that sentinel can lack a record, never real text.
                if (number == 12 and records and records[-1][1] == fc
                        and piece.stop == self.total and piece.limit == fc + piece.width
                        and self.text.endswith("\r")):
                    end, raw, phe = piece.limit, b"", b""
                elif records:
                    at = bisect_right(starts, fc) - 1
                    check(at >= 0 and fc < records[at][1], "Missing formatting page")
                    _, end, raw, phe = records[at]
                    end = min(end, piece.limit)
                else:
                    end, raw, phe = piece.limit, b"", b""
                check(not (end - fc) % piece.width, "Format runs split a UTF-16 unit")
                a = self.coords.index(piece.cp + (fc - piece.fc) // piece.width)
                b = self.coords.index(piece.cp + (end - piece.fc) // piece.width)
                runs.append(Run(a, b, raw, piece.prm, phe))
                supported(len(runs) <= MAX_RUNS, "Too many logical format runs")
                fc = end
        return Runs(runs)
