"""Word sections, header inheritance and subdocument directories (MS-DOC 2.3)."""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from itertools import pairwise

from .binary import check, positions, slice_at, supported, u16, u32
from .properties import read_props, revision, revision_history

BODY = "word/document.xml"
_SLOTS = (("headers", "even"), ("headers", "default"), ("footers", "even"),
          ("footers", "default"), ("headers", "first"), ("footers", "first"))
_DIMENSIONS = {
    "page_width_pt": (0xB01F, 12240), "page_height_pt": (0xB020, 15840),
    "margin_left_pt": (0xB021, 1800), "margin_right_pt": (0xB022, 1800),
    "margin_top_pt": (0x9023, 1440), "margin_bottom_pt": (0x9024, 1440),
    "header_distance_pt": (0xB017, 720), "footer_distance_pt": (0xB018, 720),
    "gutter_pt": (0xB025, 0), "column_gap_pt": (0x900C, 720), "grid_pitch_pt": (0x9031, 360),
}


def layout_settings(dop):
    """The same effective DOP options feed layout and format inspection."""
    base = int.from_bytes(dop[84:88] if len(dop) >= 88 else dop[8:10], "little")
    more = int.from_bytes(dop[512:516], "little")
    typography = int.from_bytes(dop[90:92], "little")
    level, custom = typography >> 3 & 3, typography >> 7 & 7
    closing = opening = None
    if custom and len(dop) >= 400:
        n, m = min(u16(dop, 92), 100), min(u16(dop, 94), 50)
        closing = dop[96:96 + n * 2].decode("utf-16-le", "replace")
        opening = dop[298:298 + m * 2].decode("utf-16-le", "replace")
    return {
        "even_and_odd_headers": bool(dop[0] & 1),
        "mirror_margins": bool(dop[6] & 32),
        "suppress_space_after_break": bool(dop[8] & 4),
        "use_indent_tab": not base & 1,
        "wrap_trailing_spaces": bool(base & 8),
        "justify_soft_break": bool(base & 0x2000),
        "underline_trailing_spaces": not base & 0x4000,
        "balance_character_spacing": not base & 0x8000,
        "exact_line_ascent": bool(base & 0x08000000),
        "fixed_paragraph_spacing": bool(more & 4),
        "adjust_table_line_height": not more & 8,
        "ignore_last_tab_alignment": bool(more & 0x10),
        "allow_grid_punctuation_overflow": not more & 0x4000,
        "compress_grid_punctuation": not more & 0x8000,
        "split_page_break_and_mark": bool(more & 0x08000000),
        "kern_punctuation": bool(typography & 1),
        "compress_punctuation": bool(typography & 6),
        "strict_kana": custom != 1 and (level == 1 or bool(typography & 0x400)),
        "line_opening": opening, "line_closing": closing,
    }


def _columns(props, code):
    sizes = {d[0]: u16(d, 1) / 20 for c, d in props if c == code}
    return [sizes.get(i, 0) for i in range(max(sizes, default=-1) + 1)]


def section_props(props, index):
    data = dict(props)

    def get(code, default=0):
        return int.from_bytes(data[code], "little", signed=code in (0x9023, 0x9024, 0x9031, 0x7030)) \
            if code in data else default

    result = {name: get(code, default) / 20 for name, (code, default) in _DIMENSIONS.items()}
    result.update({
        "index": index, "orientation": "landscape" if get(0x301D) else "portrait",
        "break": get(0x3009, 2), "different_first_page": bool(get(0x300A)),
        "columns": get(0x500B) + 1, "grid": get(0x5032), "vertical_alignment": get(0x301A),
        "page_number_start": get(0x7044, get(0x501C, 1)) if get(0x3011) else None,
        "headers": {}, "footers": {}, "number_format": get(0x300E),
        "char_space_pt": get(0x7030) / 4096,
        "column_widths_pt": _columns(props, 0xF203),
        "column_gaps_pt": _columns(props, 0xF204),
    })
    if revision(props):
        result["x-docloop-doc.section_revision"] = {
            "marks": [data.hex() for code, data in props if code == 0xD243],
            "history_sha256": revision_history(props, 0x3239),
        }
    return result


def read_sections(binary):
    data = binary.entry(6)
    if not data:
        return [0], [section_props([], 0)]
    cps = positions(data, 12, strict=True, limit=4096)
    check(len(cps) >= 2 and cps[0] == 0 and cps[-2] < binary.bounds[1]
          and cps[-1] >= binary.bounds[1], "Invalid section positions")
    starts, sections = [], []
    for i, cp in enumerate(cps[:-1]):
        fc = u32(data, 4 * len(cps) + 12 * i + 2)
        props = ()
        if fc != 0xFFFFFFFF:
            raw = slice_at(binary.word, fc + 2, u16(binary.word, fc))
            props = read_props(raw)
        starts.append(binary.coords.index(cp))
        sections.append(section_props(props, i))
    return starts, sections


def _ranges(binary, name, cps):
    start, stop = binary.stories[name]
    base = binary.coords.cp(start)
    # Last CP is a sentinel in a different coordinate system.
    check(len(cps) >= 2 and cps[0] == 0, f"Missing first {name} position")
    end = binary.coords.index(base + cps[-2])
    check(end <= stop and not binary.text[end:stop].strip("\r"), f"Unassigned {name} text")
    for a, b in pairwise(cps[:-1]):
        check(a <= b, f"Unordered {name} positions")
        yield binary.coords.index(base + a), binary.coords.index(base + b)


def _without_guard(binary, start, stop):
    check(stop > start and binary.text[stop - 1] == "\r", "Missing story guard")
    return start, stop - 1


def _headers(binary, sections):
    data = binary.entry(11)
    if not data:
        return
    cps = positions(data, 0)
    parts = list(_ranges(binary, "headers", cps))
    check(len(parts) >= 6, "Missing header directory")
    # Footnote separators can be customized, even if there are no live notes.
    for i, (a, b) in enumerate(parts[:6]):
        if a < b:
            prefix = "footnotes" if i < 3 else "endnotes"
            yield f"word/{prefix}.xml#{i % 3 - 2}", _without_guard(binary, a, b)
    counter = {"headers": 0, "footers": 0}
    for i, section in enumerate(sections):
        if i:
            for kind in counter:
                section[kind].update(sections[i - 1][kind])
        for j, (kind, slot) in enumerate(_SLOTS):
            n = 6 * (i + 1) + j
            if n >= len(parts):
                continue
            start, stop = parts[n]
            if start == stop:
                continue
            counter[kind] += 1
            name = f"word/{kind[:-1]}{counter[kind]}.xml"
            section[kind][slot] = name
            yield name, _without_guard(binary, start, stop)
    check(all(a == b for a, b in parts[6 * (len(sections) + 1):]), "Unassigned header story")


def stories(binary, sections):
    yield BODY, binary.stories["body"]
    for kind, code in (("headers", 11), ("footnotes", 3), ("endnotes", 47), ("comments", 5)):
        a, b = binary.stories[kind]
        if a == b or b == a + 1 and binary.text[a:b] == "\r":
            continue
        supported(binary.entry(code), f"Missing {kind} directory")
        if kind == "headers":
            yield from _headers(binary, sections)
        else:
            ranges = _ranges(binary, kind, positions(binary.entry(code), 0))
            for i, pair in enumerate(ranges, start=1):
                yield f"word/{kind}.xml#{i}", pair


@dataclass(slots=True)
class Shape:
    spid: int
    anchor: int
    rect: tuple
    flags: int
    text_range: tuple | None = None
    blocks: list = field(default_factory=list)
    art: object = None

    def geometry(self):
        return {"rect_pt": self.rect, "anchor_x": (self.flags >> 1) & 3,
                "anchor_y": (self.flags >> 3) & 3, "wrap": (self.flags >> 5) & 15,
                "behind": bool(self.flags & 0x4000), "anchor_locked": bool(self.flags & 0x8000)}


def shapes(binary, header=False):
    """Join shape anchors to actual FTXBXS records, excluding reusable slots."""
    kind, anchor_kind = ("header_boxes", "headers") if header else ("textboxes", "body")
    data = binary.entry(41 if header else 40)
    shapes_by_id = {}
    if data:
        cps = positions(data, 26, limit=20000)
        a, b = binary.stories[anchor_kind]
        for i, cp in enumerate(cps[:-1]):
            p = 4 * len(cps) + 26 * i
            spid, x, y, right, bottom, flags, _ = struct.unpack_from("<IiiiiHI", data, p)
            anchor = binary.coords.index(binary.coords.cp(a) + cp)
            check(a <= anchor < b and spid not in shapes_by_id, "Invalid shape anchor or duplicate id")
            rect = tuple(value / 20 for value in (x, y, right, bottom))
            shapes_by_id[spid] = Shape(spid, anchor, rect, flags)
    start, stop = binary.stories[kind]
    if stop - start > 1:
        data = binary.entry(58 if header else 56)
        supported(data, "Missing textbox directory")
        cps = positions(data, 22, limit=20000)
        for i, (a, b) in enumerate(_ranges(binary, kind, cps)):
            p = 4 * len(cps) + 22 * i
            if u16(data, p + 8):
                check(b - a == 1, "Unexpected text in reusable textbox")
                continue
            spid = u32(data, p + 14)
            if spid not in shapes_by_id:
                # Grouped shapes can share the parent anchor. Preserve the
                # text even if the anchor cannot be recovered from PlcSpa.
                shapes_by_id[spid] = Shape(spid, -1, (), 0)
            shape = shapes_by_id[spid]
            check(shape.text_range is None, "Duplicate shape text")
            shape.text_range = _without_guard(binary, a, b)
    return shapes_by_id.values()
