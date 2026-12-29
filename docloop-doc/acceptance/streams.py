"""An independent, deliberately narrow check of raw Word text and fields.

This only handles the encodings and edits in the pinned public inputs. Keep it
independent of the implementation's piece reader, editor and document model.
"""

from __future__ import annotations

import re
import struct
from itertools import pairwise

import olefile

# FibRgLw97 story order with the corresponding FibRgFcLcb97 field tables.
_STORIES = ("body", "footnotes", "headers", "comments", "endnotes", "boxes", "header_boxes")
_FIELD_TABLES = (16, 18, 17, 19, 48, 57, 59)


def _piece_text(word, clx):
    """Expand the active pieces in logical order to UTF-16LE code units."""
    offset = 0
    while offset < len(clx) and clx[offset] == 1:  # optional Prc records before Pcdt
        offset += 3 + struct.unpack_from("<H", clx, offset + 1)[0]
    kind, size = struct.unpack_from("<BI", clx, offset)
    count, remainder = divmod(size - 4, 12)
    if kind != 2 or size != len(clx) - offset - 5 or remainder or not 0 < count <= 100_000:
        raise ValueError("Malformed DOC piece table")
    cps = struct.unpack_from(f"<{count + 1}I", clx, offset + 5)
    if cps[0] or cps[-1] > 4_000_000:
        raise ValueError("Unexpected DOC text extent")
    records = struct.iter_unpack("<HIH", clx[offset + 5 + len(cps) * 4:])
    chunks = []
    for (start, stop), (_, fc, _) in zip(pairwise(cps), records, strict=True):
        if not start < stop or fc >> 31:
            raise ValueError("Invalid DOC piece")
        length = stop - start
        if fc & 0x40000000:
            pos = (fc & 0x3fffffff) // 2
            data = word[pos:pos + length]
            if fc % 2 or re.search(rb"[\x80\x8e\x9e]", data):
                raise ValueError("Unsupported compressed text")
            data = data.decode("cp1252").encode("utf-16-le")
        else:
            data = word[fc:fc + length * 2]
        if len(data) != length * 2:
            raise ValueError("Truncated DOC piece")
        chunks.append(data)
    return b"".join(chunks)


def _field_records(data, text):
    """Check that every active marker has a field record at its actual CP."""
    markers = [(i, ch) for i, (ch,) in enumerate(struct.iter_unpack("<H", text))
               if ch in (0x13, 0x14, 0x15)]
    if not data and not markers:
        return b""
    n = len(markers)
    if len(data) != 4 + n * 6:
        raise ValueError("Field count disagrees with raw DOC text")
    # The final CP is a sentinel and varies across document producers.
    positions = struct.unpack_from(f"<{n}I", data)
    records = data[(n + 1) * 4:]
    if markers != list(zip(positions, (ch & 31 for ch in records[::2]))):
        raise ValueError("Field positions disagree with raw DOC text")
    return records


def raw(path):
    with olefile.OleFileIO(path) as ole:
        word = ole.openstream("WordDocument").read()
        table = ole.openstream("1Table" if word[11] & 2 else "0Table").read()

    def record(slot):
        offset, size = struct.unpack_from("<II", word, 154 + slot * 8)
        data = table[offset:offset + size]
        if len(data) != size:
            raise ValueError("Truncated DOC table data")
        return data

    text = _piece_text(word, record(33))
    lengths = struct.unpack_from("<3I4x4I", word, 76)
    if len(text) != (sum(lengths) + bool(sum(lengths[1:]))) * 2:
        raise ValueError("Story lengths disagree with DOC pieces")
    start = 0
    stories, fields = {}, []
    for key, slot, count in zip(_STORIES, _FIELD_TABLES, lengths, strict=True):
        story = text[start:start + count * 2]
        start += count * 2
        fields.append(_field_records(record(slot), story))
        stories[key] = story.decode("utf-16-le")
    stories["trailer"] = text[start:].decode("utf-16-le")
    return stories, fields


def _replacement(a, b, old, new):
    """Only the designated literal may differ, including all hidden text."""
    pos = a.find(old)
    while pos >= 0:
        if a[:pos] + new + a[pos + len(old):] == b:
            return pos
        pos = a.find(old, pos + 1)
    raise ValueError("Unexpected change to raw DOC text")


def _paragraph_boundary(story, text, op):
    """Resolve a plain leading body paragraph, before any table or section."""
    target = op["target"]
    match = re.fullmatch(r"/body/p\[([0-9]+)\]", target["path"])
    placement = op["args"]["position"]
    if (not match or target["story"] != "word/document.xml" or story != "body"
            or placement not in ("before", "after")):
        raise ValueError("Unsupported paragraph insertion")
    index = 0
    for _ in range(int(match[1]) + (placement == "after")):
        index = text.index("\r", index) + 1
    if "\x07" in text[:index] or "\f" in text[:index]:
        raise ValueError("Unsupported body structure before insertion")
    return index


def audit(source, saved, ops):
    """Verify all subdocuments, including the paragraph guard and field codes."""
    before, fields = raw(source)
    after, reopened = raw(saved)
    if fields != reopened:
        raise ValueError("Field descriptors changed")
    changed = [key for key in before if before[key] != after[key]]
    edits = [op for op in ops if op["op"] not in ("char.set", "para.set")]
    index = None
    if len(changed) != len(edits) or len(edits) > 1:
        raise ValueError("Unexpected number of changed DOC stories")
    if edits:
        op, = edits
        story, = changed
        a, b = before[story], after[story]
        if op["op"] == "para.insert":
            index = _paragraph_boundary(story, a, op)
            if a[:index] + op["args"]["text"] + "\r" + a[index:] != b:
                raise ValueError("Unexpected inserted paragraph or collateral change")
        elif op["op"] in ("text.replace", "table.cell_text"):
            index = _replacement(a, b, op["expect"]["text"], op["args"]["text"])
        else:
            raise ValueError("Unsupported raw edit check")
    return {
        "changed_stories": changed, "start_scalar": index,
        "fields": sum(text.count("\x13") for text in before.values()),
        "sequence_fields": sum(len(re.findall(r"\x13\s*SEQ\b", text, re.IGNORECASE))
                               for text in before.values()),
    }
