"""Write a verified binary Word edit without exporting or converting the document.

An equal-width replacement with uniform source formatting can touch just the
selected text bytes. For structural edits, rebuild the piece table and the
two formatting directories from logical runs. Keep other stream offsets
stable, notably those of section properties, pictures and Data extensions.
"""

from __future__ import annotations

import re
import struct
from bisect import bisect_left, bisect_right
from itertools import pairwise

from .binary import (
    MAX_PIECES,
    check,
    encode,
    supported,
    u16,
    u32,
    units,
)
from .cfb import replace_streams
from .files import screen_doc
from .format_pages import Pages, check_extents
from .properties import same_format
from .relocate import Relocation, check_anchors
from .write_props import format_characters, format_paragraphs, split_mark

_FORBIDDEN = re.compile(r"[\x00-\x08\x0a\x0d\x0f-\x1d\ud800-\udfff\ufffc\ufffe\uffff]")
_MARKS = re.compile(r"[\r\x07\f]")


def guard_binary(b, *, pending):
    """Apply the same write barriers to both binary editing entry points."""
    if not b.editing:
        screen_doc(b.source, editing=True)
    supported(not u16(b.word, 8) and not u16(b.word, 10) & 2,
              "Cannot edit an AutoText document")
    supported(not pending, "Pending revisions prevent safe editing")
    supported(not any(n for i, (_, n) in enumerate(b.directory)
                      if i in (77, 78, 79, 80, 81, 82, 85, 119, 138, 139, 142, 143,
                               166, 167, 169, 170)),
              "Cannot edit undo histories, active controls, protected ranges or structured tags")
    check_anchors(b)
    return check_extents(b)


def _validate(doc, edits):
    """Resolve owners in physical text order, including textboxes and notes."""
    paragraphs = sorted(doc.paragraphs(), key=lambda p: p.start)
    references = sorted(doc.notes)
    owners = []
    prev = 0
    for start, end, value in edits:
        check(prev <= start <= end < len(doc.binary.text), "Invalid or overlapping edit range")
        supported(not _FORBIDDEN.search(value.replace("\r", "")), "Invalid Word text")
        i = bisect_right(paragraphs, start, key=lambda p: p.start) - 1
        supported(i >= 0 and end <= paragraphs[i].end, "Cannot cross a paragraph or story boundary")
        p = paragraphs[i]
        if start < end:
            supported(p.interval(p.canonical(start), p.canonical(end)) == (start, end),
                      "Cannot edit a nonliteral range")
            ref = bisect_left(references, start)
            supported(not _FORBIDDEN.search(doc.binary.text, start, end)
                      and (ref == len(references) or end <= references[ref]),
                      "Cannot change structural characters")
        else:
            # PlcfandTxt ranges have a mandatory leading U+0005 with
            # sprmCFSpec. Text, breaks and new paragraphs all go through here.
            supported(start not in doc.comment_starts,
                      "Insert after the leading comment marker")
            supported(not p.protected and not any(f.start < start < f.end for f in p.fields),
                      "Cannot insert inside a field")
        owners.append(p)
        prev = end
    return owners


def _uniform(doc, owner, start, stop):
    """Separate effective formatting from run metadata such as save IDs."""
    chars = doc.binary.chars
    first = chars.at(start)
    if first.stop >= stop:
        return True
    expected = doc.formats.character(first, owner.char_style_id, owner.table_style)
    return all(same_format(doc.formats.character(run, owner.char_style_id, owner.table_style), expected)
               for run in chars.between(first.stop, stop))


def _patch(doc, edits, owners):
    # Runs can differ only in save metadata. Preserve that metadata,
    # but use a full rewrite if first-character formatting must spread.
    if any(not _uniform(doc, owner, start, stop)
           for (start, stop, _), owner in zip(edits, owners, strict=True) if start < stop):
        return None
    return patch_text(doc.binary, edits)


def patch_text(b, edits):
    """Try editing guarded literal text without changing CP or formatting boundaries."""
    if any(stop - start != len(value) or "\r" in value for start, stop, value in edits):
        return None
    word = bytearray(b.word)
    starts = [p.cp for p in b.pieces]
    for start, stop, value in edits:
        old = b.text[start:stop]
        if any((ord(x) > 0xFFFF) != (ord(y) > 0xFFFF) for x, y in zip(old, value)):
            return None
        cp = b.coords.cp(start)
        i = bisect_right(starts, cp) - 1
        cursor = start
        while cursor < stop:
            p = b.pieces[i]
            end = min(stop, b.coords.index(p.stop))
            fc = p.fc + p.width * (b.coords.cp(cursor) - p.cp)
            try:
                raw = encode(value[cursor - start:end - start], p.width)
            except ValueError:
                return None
            word[fc:fc + len(raw)] = raw
            cursor, i = end, i + 1
    return replace_streams(b.source, {"WordDocument": word})


def _inherited(b, owner, start, stop):
    if start < stop:
        return b.chars.at(start)
    point = owner.canonical(start)
    for offset in (point - 1, point):
        if 0 <= offset < len(owner.text):
            span = owner.spans[bisect_right(owner.spans, offset, key=lambda s: s.end)]
            if (not span.field and not span.char.get("special") and "symbol" not in span.char
                    and owner.text[offset] not in "\ufffc\x02"):
                return b.chars.at(span.index + offset - span.start)
    return b.chars.at(owner.end)


def _characters(doc, edits, owners):
    b = doc.binary
    cursor = total = 0
    for i, (start, stop, value) in enumerate([*edits, (len(b.text), len(b.text), "")]):
        if cursor < start:
            for run in b.chars.between(cursor, start):
                end = min(start, run.stop)
                total += b.coords.cp(end) - b.coords.cp(cursor)
                yield total, run
                cursor = end
        if value:
            inherited = _inherited(b, owners[i], start, stop)
            copied = 0
            if start == stop == owners[i].end and owners[i].mark and value.startswith("\r"):
                # Inserting after a paragraph writes a new CR before the
                # old one. Keep the original paragraph's own CHPX there,
                # even if the last word and the mark have different styles.
                total += 1
                yield total, b.chars.at(start)
                copied = 1
            if (start < stop and inherited.stop < stop
                    and _uniform(doc, owners[i], start, stop)):
                # An otherwise uniform range may carry language hints and
                # distinct save IDs. Keep them on overlapping characters,
                # even when an edit adds or removes text at the end.
                limit = min(stop, start + len(value))
                for run in b.chars.between(start, limit):
                    end = min(run.stop, limit) - start
                    total += units(value[copied:end])
                    yield total, run
                    copied = end
            if copied < len(value):
                total += units(value[copied:])
                yield total, inherited
        cursor = stop


def _paragraphs(doc, edits, relocation):
    b = doc.binary
    sections = set(doc.section_starts[1:])
    cursor = 0
    for match in _MARKS.finditer(b.text):
        index = match.start()
        if b.text[index] == "\f" and index + 1 not in sections:
            continue
        run = b.paras.at(index)
        while cursor < len(edits) and edits[cursor][0] <= index:
            value = edits[cursor][2]
            if "\r" in value:
                supported(not run.prm, "Cannot split a paragraph with piece properties")
                offset = relocation.starts[cursor] + relocation.shifts[cursor]
                for part in value.split("\r")[:-1]:
                    offset += units(part) + 1
                    yield offset, split_mark(run)
            cursor += 1
        yield relocation.move(b.coords.cp(index + 1)), run


def _text(binary, edits):
    cursor = 0
    for start, end, replacement in edits:
        yield binary.text[cursor:start]
        yield replacement
        cursor = end
    yield binary.text[cursor:]


class _Image:
    def __init__(self, binary):
        self.b = binary
        self.word = bytearray(binary.word[:binary.cb_mac])
        self.table = bytearray(binary.table)

    def write(self, index, data):
        """Replace a single FIB entry without moving unrelated table data."""
        if data == self.b.entry(index):
            return
        offset, length = self.b.directory[index]
        if len(data) > length and offset + length != len(self.table):
            offset = len(self.table)
        elif length:
            for i, (p, n) in enumerate(self.b.directory):
                if n and i not in (0, 87, index):
                    check(p + n <= offset or p >= offset + length, "Overlapping Word tables")
        self.table[offset:offset + len(data)] = data
        struct.pack_into("<II", self.word, 154 + 8 * index, offset, len(data))

    def _pieces(self, intervals, first, width):
        cps = [0]
        pcds = bytearray()
        for stop, prm in intervals:
            fc = first + width * cps[-1]
            address = fc if width == 2 else 0x40000000 | 2 * fc
            pcds.extend(struct.pack("<HIH", 0, address, prm))
            cps.append(stop)
        plc = struct.pack(f"<{len(cps)}I", *cps) + pcds
        prcs = self.b.entry(33)[:self.b.pcdt_offset]
        self.write(33, prcs + struct.pack("<BI", 2, len(plc)) + plc)

    def serialize(self, extents, text, chars, paras):
        b = self.b
        try:
            width = 1 if all(p.width == 1 for p in b.pieces) else 2
            raw = encode(text, width)
        except ValueError:
            width, raw = 2, encode(text, 2)

        intervals = []

        def pieces():
            for end, run in chars:
                if intervals and run.prm == intervals[-1][1]:
                    intervals[-1] = end, run.prm
                else:
                    supported(len(intervals) < MAX_PIECES, "Too many edited text pieces")
                    intervals.append((end, run.prm))
                yield end, run

        chpx = Pages(pieces(), width)
        papx = Pages(paras, width, paragraph=True)
        check(chpx.positions[-1] == papx.positions[-1] == len(raw), "Incomplete text coverage")

        # Keep text in place where its old contiguous extent suffices.
        # Otherwise erase superseded text and put the new text at the end,
        # where later edits can reuse its space.
        slots, picture_end = extents
        word = self.word
        first, limit = b.pieces[0].fc, b.pieces[-1].limit
        contiguous = all(a.limit == z.fc for a, z in pairwise(b.pieces))
        append = (not contiguous or limit == len(word) or len(raw) > limit - first
                  or first % width != 0)
        if append:
            if contiguous and limit == len(word):
                del word[first:]
            else:
                for piece in b.pieces:
                    word[piece.fc:piece.limit] = bytes(piece.limit - piece.fc)
        else:
            word[first:limit] = raw.ljust(limit - first, b"\0")
        needed = len(chpx.pages) + len(papx.pages)
        if picture_end and (append or needed > len(slots)):
            # Some readers count a BLIP's identifier(s) and tag twice.
            # Never let such an overread pick up newly appended text.
            word.extend(bytes(max(0, picture_end + 33 - len(word))))
        if len(slots) < needed:
            word.extend(bytes(-len(word) % 512))
            for _ in range(needed - len(slots)):
                slots.append(len(word))
                word.extend(bytes(512))
        if append:
            word.extend(bytes(-len(word) % 2))
            first = len(word)
            word.extend(raw)
        struct.pack_into("<II", word, 24, first, first + len(raw))  # Legacy fcMin, fcMac.
        struct.pack_into("<I", word, 64, len(word))
        self._pieces(intervals, first, width)
        for index, pages, start, reserved in ((12, chpx, 0, 116), (13, papx, len(chpx.pages), 128)):
            count = len(pages.pages)
            self.write(index, pages.place(word, first, slots[start:start + count]))
            # FibRgLw97 reserved6 and reserved9 cannot exceed the new page counts.
            if u32(word, reserved) > count:
                struct.pack_into("<I", word, reserved, 0)
        return replace_streams(b.source, {"WordDocument": word, b.info["table"]: self.table})


def rewrite_many(doc, edits):
    """Apply sorted, disjoint text edits in a single pass over the document."""
    extents = guard_binary(doc.binary, pending=doc.has_text_revisions)
    b = doc.binary
    edits = [(a, z, s) for a, z, s in edits if b.text[a:z] != s]
    if not edits:
        return b.source, "unchanged"
    owners = _validate(doc, edits)
    patched = _patch(doc, edits, owners)
    if patched is not None:
        return patched, "native_patch"
    image = _Image(b)
    relocation = Relocation(b, edits)
    relocation.update(image)
    data = image.serialize(extents, "".join(_text(b, edits)), _characters(doc, edits, owners),
                           _paragraphs(doc, edits, relocation))
    return data, "native_rewrite"


def rewrite(doc, start, end, replacement=None, *, char=None, para=None):
    """Edit one raw scalar range, or format one or more paragraphs."""
    if replacement is not None:
        return rewrite_many(doc, [(start, end, replacement)])

    extents = guard_binary(doc.binary, pending=doc.has_text_revisions)
    b = doc.binary
    check(0 <= start <= end < len(b.text), "Invalid formatting range")
    image = _Image(b)
    relocation = Relocation(b, [])
    relocation.update(image)
    chars = _characters(doc, [], [])
    paras = _paragraphs(doc, [], relocation)
    if char is not None:
        check(start < end, "Empty character formatting range")
        _validate(doc, [(start, end, "")])
        chars = format_characters(doc, image, start, end, char)
    elif para is not None:
        paras = format_paragraphs(doc, paras, start, end, para)
    else:
        check(False, "Missing edit")
    return image.serialize(extents, b.text, chars, paras), "native_format"
