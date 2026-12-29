"""Small independent Word 97 binary fixtures. No office program or font is used."""

from __future__ import annotations

import struct

from tests.test_native import _compound


def _cp(text):
    return len(text.encode("utf-16-le")) // 2


def _pages(word, text, items, paragraph):
    """Encode explicit records from the end of a page, FCs from the front."""
    stop = 0
    bounds, pages = [2048], []
    items = list(items or [])
    if not items or items[-1][0] < len(text):
        items.append((len(text), b"\0\0" if paragraph else b""))
    i = 0
    while i < len(items):
        page = bytearray(512)
        fcs, references = [bounds[-1]], bytearray()
        free = 511
        while i < len(items):
            end, raw = items[i]
            if not stop < end <= len(text):
                raise ValueError("Fixtures require increasing scalar offsets")
            size = len(raw)
            if size and paragraph:
                prefix = bytes([(size + 1) // 2]) if size & 1 else bytes((0, size // 2))
            elif size:
                prefix = bytes([size])
            else:
                prefix = b""
            record = prefix + raw
            pos = (free - len(record)) & ~1 if record else free
            if pos < 4 * (len(fcs) + 1) + len(references) + (13 if paragraph else 1):
                if not references:
                    raise ValueError("Fixture property record too large")
                break
            page[pos:pos + len(record)] = record
            free = pos
            references.append(pos // 2 if record else 0)
            if paragraph:
                references.extend(bytes(12))
            fcs.append(fcs[-1] + 2 * _cp(text[stop:end]))
            stop = end
            i += 1
        page[511] = len(fcs) - 1
        page[:4 * len(fcs)] = struct.pack(f"<{len(fcs)}I", *fcs)
        page[4 * len(fcs):4 * len(fcs) + len(references)] = references
        pages.append(len(word) // 512)
        bounds.append(fcs[-1])
        word.extend(page)
    return struct.pack(f"<{len(bounds) + len(pages)}I", *bounds, *pages)


def document(text: str, *, chars=None, paras=None, stories=None, entries=None, data=None):
    """Build a single UTF-16 piece and optionally override individual FIB entries.

    chars and paras are sequences of (exclusive scalar offset, raw record),
    including the two-byte style id for a nonempty paragraph record.
    data is an optional Data stream, padded to at least 4096 bytes.
    """
    names = ("footnotes", "headers", "comments", "endnotes", "textboxes", "header_boxes")
    extra = [(stories or {}).get(name, "") for name in names]
    all_text = text + "".join(extra) + ("\r" if any(extra) else "")
    word = bytearray(2048)
    encoded = all_text.encode("utf-16-le")
    word.extend(encoded)
    word.extend(bytes(-len(word) % 512))
    struct.pack_into("<HHHHHHH", word, 0, 0xA5EC, 0xC1, 0, 0x409, 0, 0x1200, 0xBF)
    struct.pack_into("<IIH", word, 24, 2048, 2048 + len(encoded), 14)
    struct.pack_into("<H", word, 62, 22)
    struct.pack_into("<3i4x4i", word, 76, _cp(text), *map(_cp, extra))
    struct.pack_into("<H", word, 152, 93)
    plc = struct.pack("<IIHIH", 0, _cp(all_text), 0, 2048, 0)
    contents = {
        6: struct.pack("<IIHIHI", 0, _cp(all_text), 0, 0xFFFFFFFF, 0, 0xFFFFFFFF),
        12: _pages(word, all_text, chars, False),
        13: _pages(word, all_text, paras, True),
        31: bytes(500),
        33: b"\x02" + struct.pack("<I", len(plc)) + plc,
        **(entries or {}),
    }
    if len(word) < 4096:
        word.extend(bytes(4096 - len(word)))
    struct.pack_into("<I", word, 64, len(word))
    table = bytearray()
    for number, value in sorted(contents.items()):
        if not 0 <= number < 93:
            raise ValueError("Fixture uses the Word 97 directory")
        size = len(value)
        if number == 73 and size >= 2:
            # The referenced array excludes the variable-length LVLs.
            size = 2 + 28 * int.from_bytes(value[:2], "little")
        struct.pack_into("<II", word, 154 + number * 8, len(table), size)
        table.extend(value)
    table.extend(bytes(max(4096 - len(table), 0)))
    return _compound(word, table, 1, data=data)


def _art(kind, body, instance=0, version=15):
    return struct.pack("<HHI", instance << 4 | version, kind, len(body)) + body


def textbox(value):
    body = "\x08Amount 10\r"
    box = value + "\r\r\r"
    total = _cp(body + box) + 1
    size = _cp(box)
    spid = 1026
    shape = _art(0xF004, _art(0xF00A, struct.pack("<II", spid, 0xA00), 1, 2))
    entries = {
        40: struct.pack("<IIIiiiiHI", 0, total, spid, 640, 964, 4536, 1843, 0x4054, 0),
        50: _art(0xF000, b"") + b"\0" + _art(0xF002, shape),
        56: (struct.pack("<III", 0, size - 1, size)
             + struct.pack("<IIHIII", 1, 0, 0, 0xFFFFFFFF, spid, 0)
             + struct.pack("<IIHIII", 0, 0, 1, 0, 0, 0)),
    }
    return document(body, chars=[(1, b"\x55\x08\x01")], stories={"textboxes": box}, entries=entries)


def controls():
    """Equal final view, a genuinely different amount, and two drawing labels."""
    author = "Reviewer"
    names = struct.pack("<HHHH", 0xFFFF, 1, 0, len(author)) + author.encode("utf-16-le")
    inserted = struct.pack("<HBHHHI", 0x0801, 1, 0x4804, 0, 0x6805, 0x07ECD9E3)
    return {
        "original": document("Amount 10\r"),
        "accepted": document("Amount 100\r"),
        "pending": document("Amount 100\r", chars=[(9, b""), (10, inserted)], entries={51: names}),
        "shape-100": textbox("Total 100"),
        "shape-900": textbox("Total 900"),
    }
