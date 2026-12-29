"""Map nested field codes, result text and revision marks without evaluating them."""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass

from .binary import check, positions, slice_at, supported, u16, u32
from .files import digest
from .properties import revision_history, toggled

FIELD_TABLES = {
    16: "body", 17: "headers", 18: "footnotes", 19: "comments",
    48: "endnotes", 57: "textboxes", 59: "header_boxes",
}
_END_FLAGS = ("reverse_display", "embedded_result", "dirty", "edited", "locked", "private_result")


def read_descriptors(binary, warnings):
    """Read the story-relative Plcfld descriptors once, including those for headers."""
    result = {}
    for index, story in FIELD_TABLES.items():
        table = binary.entry(index)
        if not table:
            continue
        start, stop = binary.stories[story]
        base = binary.coords.cp(start)
        cps = positions(table, 2, strict=True)
        mismatch = False
        for i, cp in enumerate(cps[:-1]):
            at = 4 * len(cps) + 2 * i
            marker = table[at] & 31
            if marker not in (19, 20, 21) or base + cp >= binary.coords.cp(stop):
                mismatch = True
                continue
            pos = binary.coords.index(base + cp)
            if ord(binary.text[pos]) != marker:
                mismatch = True
            elif marker != 20:  # grffld is unused on separators.
                result[pos] = table[at + 1]
        if mismatch:
            # Support inspection of damaged files. The save path independently
            # checks all anchors and refuses inconsistent field tables.
            warnings.append({"code": "x-docloop-doc.field_table", "details": {"story": story},
                             "message": "Some field descriptors disagree with the document text."})
    return result


@dataclass(slots=True)
class Field:
    start: int
    end: int = -1
    result: int | None = None
    code: str = ""
    offset: int = 0
    form: dict | None = None
    payload: str | None = None
    nested: bool = False
    kind: int | None = None
    flags: int = 0
    private_parent: bool = False
    hidden_marker: bool = False

    @property
    def locked(self):
        return bool(self.flags & 0x10)

    @property
    def private_result(self):
        return self.private_parent or bool(self.flags & 0x20)

    def summary(self):
        data = {"offset": self.offset, "instruction": self.code, "has_result": self.result is not None}
        if self.hidden_marker:
            data["hidden_marker"] = True
        if self.kind is not None:
            data["kind"] = self.kind
        if self.flags & 0x3F:
            data["state"] = [name for i, name in enumerate(_END_FLAGS) if self.flags & (1 << i)]
        if self.result is not None:
            # Include nested records in the raw length. A field can absorb
            # ordinary text without changing the displayed paragraph at all.
            data["result_length"] = self.end - 1 - self.result
        if self.payload:
            data["payload_sha256"] = self.payload
        if self.form:
            data["form"] = self.form
        if self.nested:
            data["nested"] = True
        return data


def _payload(binary, formats, item, index, checksums):
    # NilPICFAndBinData stores a form, hyperlink or add-in in the Data stream.
    # Preserve the bytes as evidence. Never open the target of a hyperlink.
    props = dict(formats.direct_char(binary.chars.at(index)))
    if 0x6A03 not in props or not props.get(0x0806, b"\0")[0]:
        return
    pos = u32(props[0x6A03])
    size = u32(binary.data, pos)
    supported(size <= 8 * 1024**2, "Oversized field payload")
    payload = slice_at(memoryview(binary.data), pos, size)
    check(len(payload) >= 68 and u16(payload, 4) == 68, "Invalid field payload")
    # Keep the exact checksum for a single record. Fold additional records
    # in source order so a result cannot overwrite the instruction's data.
    if pos not in checksums:
        checksums[pos] = digest(payload)
    checksum = checksums[pos]
    item.payload = digest(bytes.fromhex(item.payload + checksum)) if item.payload else checksum
    if item.result is not None:
        return  # A private result can contain arbitrary add-in bytes.
    if len(payload) < 78 or payload[68:72] != b"\xff" * 4:
        return
    flags = u16(payload, 72)
    if flags & 3 == 1:
        state = (flags >> 2) & 31
        if state == 25:
            state = u16(payload, 82 + 2 * u16(payload, 78))
        item.form = {"checked": bool(state)}
        if flags & 0x400:
            item.form["size_pt"] = u16(payload, 76) / 2


class Fields:
    """Visible intervals are computed once for a whole story, across paragraphs."""

    def __init__(self, binary, formats, a, b, descriptors):
        self.items, self.intervals = [], []
        self._outer = []
        stack = []
        checksums = {}
        hidden = 0
        cursor = a
        instruction_size = 0
        for match in re.compile("[\x01\x13-\x15]").finditer(binary.text, a, b):
            pos = match.start()
            token = match[0]
            if token == "\x01":
                # Both instructions and stored results can reference binary
                # data. Attribute it only to the innermost open field. Leave
                # result intervals intact for ordinary inline pictures.
                if stack:
                    _payload(binary, formats, stack[-1], pos, checksums)
                continue
            if pos > cursor and not hidden:
                self.intervals.append((cursor, pos, stack[-1] if stack else None))
            if token == "\x13":
                supported(len(stack) < 32 and len(self.items) < 50000, "Too many nested fields")
                stack.append(Field(pos, nested=bool(hidden), kind=descriptors.get(pos)))
                self.items.append(stack[-1])
                if len(stack) == 1:
                    self._outer.append(stack[-1])
                hidden += 1
            else:
                check(stack, "Unpaired field delimiter")
                item = stack[-1]
                if item.result is None:
                    instruction_size += pos - item.start
                    supported(instruction_size <= 4_000_000, "Excessive field instructions")
                    item.code = binary.text[item.start + 1:pos]
                    hidden -= 1
                if token == "\x14":
                    check(item.result is None, "Duplicate field separator")
                    item.result = pos + 1
                else:
                    item.end = pos + 1
                    item.flags = descriptors.get(pos, 0)
                    stack.pop()
            cursor = pos + 1
        check(not stack, "Unterminated field instruction")
        # grffldEnd follows the result. Propagate a private result to any
        # nested fields only after the enclosing flags have been read.
        private_end = -1
        for item in self.items:
            item.private_parent = item.start < private_end
            if item.flags & 0x20 and item.result is not None:
                private_end = max(private_end, item.end)
        if cursor < b:
            self.intervals.append((cursor, b, None))
        self._starts = [f.start for f in self.items]
        self._ends = [stop for _, stop, _ in self.intervals]

    def starts(self, a, b):
        return self.items[bisect_left(self._starts, a):bisect_left(self._starts, b)]

    def inside(self, index):
        """Check an insertion point, including gaps with no visible text."""
        i = bisect_left(self._outer, index, key=lambda f: f.start) - 1
        return i >= 0 and index < self._outer[i].end

    def visible(self, a, b):
        i = bisect_right(self._ends, a)
        while i < len(self.intervals):
            start, stop, item = self.intervals[i]
            if start >= b:
                return
            yield max(start, a), min(stop, b), item
            i += 1


def authors(data):
    if not data:
        return []
    check(u16(data) == 0xFFFF and u16(data, 4) == 0, "Invalid revision author table")
    result = []
    pos = 6
    for _ in range(u16(data, 2)):
        size = u16(data, pos)
        if size == 0xFFFF:
            size = 0
        name = slice_at(data, pos + 2, 2 * size)
        result.append(name.decode("utf-16-le"))
        pos += 2 + 2 * size
    return result


def marks(props, names):
    """Recover authors and raw change data. Word DTTM has no UTC offset."""
    direct = dict(props)
    for code, kind, author, date in ((0x0800, "del", 0x4863, 0x6864), (0x0801, "ins", 0x4804, 0x6805)):
        if code in direct and toggled(direct[code][0]):
            index = u16(direct[author]) if author in direct else -1
            name = names[index] if 0 <= index < len(names) else None
            yield kind, name, direct.get(date, b"").hex()
    for code in (0xCA57, 0xCA89, 0xCA62, 0x2A83, 0x2443, 0xC645, 0x2664, 0xC66F, 0xD667, 0x3668):
        data = direct.get(code)
        if data and data[0]:
            kind = "format" if code in (0xCA57, 0xCA89, 0xCA62, 0x2A83) else "para_format"
            pos = 2 if code == 0xC645 else 1
            index = u16(data, pos) if len(data) >= pos + 2 else -1
            name = names[index] if 0 <= index < len(names) else None
            stamp = f"{code:04x}:" + data.hex()
            if code in (0x2A83, 0x2664, 0x3668):
                stamp = {"data": stamp, "history_sha256": revision_history(props, code)}
            yield kind, name, stamp
