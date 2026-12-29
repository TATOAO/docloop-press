"""Resolve Word binary list templates, overrides and automatic labels (MS-DOC §2.4.6)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .binary import MAX_UNITS, check, slice_at, supported, u16, u32, units
from .number_formats import BULLET, NONE, SUPPORTED, format_number
from .properties import INDENTS, para_format, read_props

_FOLLOW = ("tab", "space", "nothing")
_ALIGN = ("left", "center", "right")


@dataclass(frozen=True, slots=True)
class Label:
    text: str
    char: dict
    follow: str
    alignment: str = "left"


@dataclass(frozen=True, slots=True)
class _Level:
    start: int
    kind: int
    alignment: str
    legal: bool
    restart_limit: int
    follow: str
    para: bytes
    char: bytes
    pattern: tuple[str | int, ...]
    style: int


def _pattern(raw, offsets, depth):
    # rgbxchNums is one-based and counts UTF-16 units, including surrogate pairs.
    cursor = 0
    parts = []
    for n, index in enumerate(offsets):
        if not index:
            break
        pos = (index - 1) * 2
        check(n <= depth and cursor <= pos < len(raw), "Invalid list placeholder offset")
        parent = u16(raw, pos)
        check(parent <= depth, "List placeholder references a deeper level")
        parts.extend((raw[cursor:pos].decode("utf-16-le"), parent))
        cursor = pos + 2
    parts.append(raw[cursor:].decode("utf-16-le"))
    return tuple(parts)


def _level(data, cursor, depth, style):
    header = slice_at(data, cursor, 28)
    cursor += 28
    kind, flags = header[4:6]
    start = u32(header)
    if kind in (BULLET, NONE):
        start = 0
    check(start <= 32767, "Invalid list start value")
    check((flags & 3) < 3 and header[15] < 3, "Invalid list alignment or suffix")
    char_size, para_size, restart = header[24:27]
    if kind in (BULLET, NONE) or not flags & 8:
        restart = depth
    check(restart <= depth, "Invalid list restart level")
    # Retain packed property records and unpack only levels actually in use.
    para = slice_at(data, cursor, para_size)
    cursor += para_size
    char = slice_at(data, cursor, char_size)
    cursor += char_size
    size = u16(slice_at(data, cursor, 2)) * 2
    raw = slice_at(data, cursor + 2, size)
    # Preserve symbol-font private use characters for the PDF font resolver.
    pattern = _pattern(raw, header[6:15] if kind != BULLET else (), depth)
    return _Level(start, kind, _ALIGN[flags & 3], bool(flags & 4), restart,
                  _FOLLOW[header[15]], para, char, pattern, style), cursor + 2 + size


def _lists(binary, cp_offsets=None):
    # FIB lcbPlfLst excludes the variable-size LVLs appended to the LSTFs.
    lst = binary.entry(73)
    count = u16(slice_at(lst, 0, 2))
    check(len(lst) == 2 + count * 28, "Invalid list definition count")
    supported(count <= 4096, "Too many list definitions")
    cursor = sum(binary.directory[73])
    definitions = {}
    for index in range(count):
        pos = 2 + 28 * index
        key = u32(lst, pos)
        check(key != 0xFFFFFFFF and key not in definitions, "Invalid or duplicate list definition")
        levels = []
        for depth in range(1 if lst[pos + 26] & 1 else 9):
            style = u16(lst, pos + 8 + depth * 2)
            level, cursor = _level(binary.table, cursor, depth, style)
            levels.append(level)
        definitions[key] = levels

    lfo = binary.entry(74)
    count = u32(slice_at(lfo, 0, 4))
    check(4 + 20 * count <= len(lfo), "Invalid list override count")
    supported(count <= 2046, "Too many list overrides")
    cursor = 4 + count * 16
    lists = {}
    for index in range(count):
        pos = 4 + 16 * index
        key = u32(lfo, pos)
        check(key in definitions, "Missing list definition")
        levels = definitions[key].copy()
        starts = {}
        if cp_offsets is not None:
            cp_offsets.append(cursor)
        cursor += 4  # LFOData.cp can be unspecified (0xFFFFFFFF).
        modified = set()
        for _ in range(lfo[pos + 12]):
            override = slice_at(lfo, cursor, 8)
            cursor += 8
            flags = override[4]
            depth = flags & 15
            check(depth < len(levels) and depth not in modified, "Invalid list override level")
            modified.add(depth)
            if flags & 0x20:
                levels[depth], cursor = _level(lfo, cursor, depth, levels[depth].style)
            if flags & 0x10 and levels[depth].kind not in (NONE, BULLET):
                starts[depth] = levels[depth].start if flags & 0x20 else u32(override)
                check(starts[depth] <= 32767, "Invalid list restart value")
        lists[index + 1] = (key, levels, starts)
    check(cursor == len(lfo), "Incorrect list override length")
    return lists


def list_positions(binary):
    """Return offsets of the LFOData.cp fields relative to FIB entry 74."""
    offsets = []
    if binary.entry(74):
        _lists(binary, offsets)
    return offsets


def _linked_style(doc, paragraph, index):
    # A style can inherit numbering from a parent linked to the level.
    # Applying that parent again would erase the child's own settings.
    if index == 0xFFF:
        return ()
    current = paragraph.style_id
    while current != 0xFFF:
        if current == index:
            return ()
        current = doc.formats.style(current).base

    # MS-DOC 2.4.6.3 part 3 also applies a linked style to the body text.
    # Reapply direct CHPX records to the linked style, keeping the source
    # paragraph's original style id for selection and round-trip editing.
    style = doc.formats.style(index)
    paragraph.list_style_id = index

    def character(pos):
        return doc.formats.character(doc.binary.chars.at(pos), index, paragraph.table_style)

    paragraph.mark_char = character(paragraph.end - int(not paragraph.mark))
    for span in paragraph.spans:
        span.char = character(span.index)
    return style.para


def _format(doc, paragraph, level, text):
    # Unused list templates can have an empty bullet slot. The one-unit
    # requirement of LVL.xst applies to the effective level as rendered.
    check(level.kind != BULLET or units(text) == 1, "Invalid list bullet")
    linked = _linked_style(doc, paragraph, level.style)
    # A list supplies defaults at the point it is selected. Later direct
    # indentation and tab changes can replace or delete those defaults.
    props = paragraph.props
    pos = max(i for i, (code, _) in enumerate(props, 1) if code == 0x460B)
    defaults = read_props(level.para)
    if level.kind == NONE and not text and level.follow == "nothing":
        # An unnumbered outline level has no marker or separator to align.
        # Keep explicit heading indents even if the PAPX repeats the list
        # selection. The level can still supply indents that were left unset.
        explicit = {INDENTS[code] for code, _ in props + linked if code in INDENTS}
        defaults = tuple(pair for pair in defaults if INDENTS.get(pair[0]) not in explicit)
    extra = tuple(pair for pair in linked + defaults if pair[0] not in (0x460B, 0x260A))
    para = para_format(props[:pos] + extra + props[pos:])
    if paragraph.para["list_id"] < 0:
        for field in ("indent_left_pt", "indent_first_line_pt"):
            para[field] = paragraph.para[field]
    paragraph.para = para
    if text or level.follow != "nothing":
        props = read_props(level.char)
        char = doc.formats.apply_character(paragraph.mark_char, props)
        paragraph.label = Label(text, char, level.follow, level.alignment)
        if level.kind == BULLET:
            mark = doc.binary.chars.at(paragraph.end - int(not paragraph.mark))
            flags = dict(doc.formats.direct_char(mark) + props).get(0x4888, b"\0")
            if flags[0] & 1 and not any(w["code"] == "x-docloop-doc.picture_bullet" for w in doc.warnings):
                doc.warnings.append({"code": "x-docloop-doc.picture_bullet",
                                     "message": "Picture bullets use their stored fallback characters."})


def _scope(paragraph):
    # Textboxes use a path inside the host story but own separate list sequences.
    prefix, separator, rest = paragraph.path.rpartition("/txbx[")
    box = prefix + separator + rest.partition("]")[0] if separator else ""
    return paragraph.story, box


class _Sequence:
    """One LSTF in a valid selection (MS-DOC §§2.2.3 and 2.4.6.4)."""

    def __init__(self):
        self.counters = {}
        self.seen = set()
        self.latest = {}

    def advance(self, ref, depth, level, start):
        # An overriding LVL can change the restart limit midway through a
        # sequence. Track counts for each possible limit, so the current
        # paragraph's limit governs its own counter even across LFO changes.
        for key in tuple(self.counters):
            if depth < key[1]:
                del self.counters[key]
        first = start is not None and (ref, depth) not in self.seen
        if first:
            self.seen.add((ref, depth))
        for limit in range(depth + 1):
            key = depth, limit
            base, count = self.counters.get(key, (None, -1))
            self.counters[key] = (start, 0) if first else (base, count + 1)
        base, count = self.counters[depth, level.restart_limit]
        value = (level.start if base is None else base) + count
        # Inherited placeholders refer to the last paragraph at that level,
        # including its own number format, not the current LFO's template.
        self.latest[depth] = value, level.kind


def assign_labels(doc):
    """Advance counters in story order. List text is generated, never part of DocText."""
    lists = None
    sequences = defaultdict(_Sequence)
    fallback = set()
    total = 0
    for paragraph in doc.paragraphs():
        ref = paragraph.para.get("list_id", 0)
        depth = paragraph.para.get("list_level", 0)
        if ref in (0, -2047) or depth == 12:
            continue
        ref = abs(ref)
        if lists is None:
            lists = _lists(doc.binary)
        check(ref in lists, "Missing paragraph list override")
        key, levels, starts = lists[ref]
        check(depth < len(levels), "Missing paragraph list level")
        level = levels[depth]
        sequence = sequences[_scope(paragraph), key]
        sequence.advance(ref, depth, level, starts.get(depth))
        parts = []
        for item in level.pattern:
            if isinstance(item, str):
                parts.append(item)
            else:
                value, kind = sequence.latest.get(item, (levels[item].start, levels[item].kind))
                if level.legal and kind not in (22, BULLET, NONE):
                    kind = 0
                if kind not in SUPPORTED:
                    fallback.add(kind)
                parts.append(format_number(value, kind))
        text = "".join(parts)
        total += len(text)
        supported(total <= MAX_UNITS, "List labels exceed the text limit")
        _format(doc, paragraph, level, text)
    if fallback:
        doc.warnings.append({"code": "x-docloop-doc.list_format",
                             "message": "Unrecognized list number formats were displayed in decimal.",
                             "details": {"formats": sorted(fallback)}})
