"""MS-DOC property lists, font names, style inheritance and revision barriers."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from functools import lru_cache

from .binary import check, i16, slice_at, supported, u16, u32
from .errors import Failure
from .files import digest

# The operand size is encoded by spra, the high three bits of the opcode.
_LENGTHS = (1, 1, 2, 4, 2, 2, None, 3)
# Abbreviated one-byte property codes in Prm0 (MS-DOC 2.9, Prm0).
_SHORT = {
    0x00: 0x2879, 0x04: 0x2602, 0x05: 0x2461, 0x07: 0x2405,
    0x08: 0x2406, 0x09: 0x2407, 0x0C: 0x260A, 0x0D: 0x2470,
    0x0E: 0x240C, 0x0F: 0x2471, 0x18: 0x2416, 0x19: 0x2417,
    0x1D: 0x261B, 0x25: 0x2423, 0x2C: 0x242A, 0x32: 0x2430,
    0x33: 0x2431, 0x35: 0x2433, 0x36: 0x2434, 0x37: 0x2435,
    0x38: 0x2436, 0x39: 0x2437, 0x3A: 0x2438, 0x41: 0x0800,
    0x42: 0x0801, 0x43: 0x0802, 0x47: 0x0806, 0x4B: 0x080A,
    0x4D: 0x2A0C, 0x4E: 0x0858, 0x4F: 0x2859, 0x50: 0x0811,
    0x51: 0x0818, 0x53: 0x2A33, 0x55: 0x0835, 0x56: 0x0836,
    0x57: 0x0837, 0x58: 0x0838, 0x59: 0x0839, 0x5A: 0x083A,
    0x5B: 0x083B, 0x5C: 0x083C, 0x5E: 0x2A3E, 0x62: 0x2A42,
    0x68: 0x2A48, 0x73: 0x2A53, 0x74: 0x0854, 0x75: 0x0855,
    0x76: 0x0856, 0x78: 0x2640, 0x7B: 0x2A90, 0x7C: 0x2A86,
    0x7E: 0x2443,
}

# Direct deletion, insertion and formatting change marks. The author table
# alone can remain after all revisions are accepted, so never use it as proof.
_REVISION = {
    0x0800, 0x0801, 0xCA57, 0xCA89, 0xCA62, 0x2A83, 0x2443, 0xC645, 0x2664,
    0xC66F, 0xD667, 0x3668, 0xD243, 0x3239,
}
_COLOR = (
    "auto", "000000", "0000FF", "00FFFF", "00FF00", "FF00FF", "FF0000", "FFFF00",
    "FFFFFF", "000080", "008080", "008000", "800080", "800000", "808000", "808080", "C0C0C0",
)
HIGHLIGHT = (
    "none", "black", "blue", "cyan", "green", "magenta", "red", "yellow", "white",
    "darkBlue", "darkCyan", "darkGreen", "darkMagenta", "darkRed", "darkYellow", "gray", "lightGray",
)
UNDERLINE = {0: "none", 1: "single", 2: "words", 3: "double", 4: "dotted",
             6: "thick", 7: "dash", 9: "dot_dash", 10: "dot_dot_dash", 11: "wave",
             20: "dotted_heavy", 23: "dash_heavy", 25: "dot_dash_heavy", 26: "dot_dot_dash_heavy",
             27: "wave_heavy", 39: "dash_long", 43: "wave_double", 55: "dash_long_heavy"}
ALIGNMENT = ("left", "center", "right", "justify", "distribute")
TOGGLES = {0x0835: "bold", 0x0836: "italic", 0x0837: "strike", 0x083A: "small_caps",
           0x083B: "all_caps", 0x083C: "hidden", 0x2A53: "double_strike"}
PARA_FLAGS = {0x2405: "keep_lines_together", 0x2406: "keep_with_next", 0x2407: "page_break_before",
              0x2431: "widow_control", 0x2447: "snap_to_grid"}
INDENTS = {0x840E: "indent_right_pt", 0x840F: "indent_left_pt", 0x8411: "indent_first_line_pt",
           0x845D: "indent_right_pt", 0x845E: "indent_left_pt", 0x8460: "indent_first_line_pt"}
_RETAINED = ("special", "field_hidden", "symbol", "symbol_font", "object_offset",
             "font_hint", "highlight")


def same_format(a, b):
    """A script hint belongs to each overlapping character, even in a uniform edit."""
    return a == b or {**a, "font_hint": None} == {**b, "font_hint": None}


def records(raw):
    """Yield opcode, operand, start and stop. Retain unknown properties verbatim."""
    pos = 0
    while pos < len(raw):
        start = pos
        check(pos + 2 <= len(raw), "Truncated property code")
        code = u16(raw, pos)
        pos += 2
        size = _LENGTHS[code >> 13]
        if size is None:
            check(pos < len(raw), "Missing property size")
            if code in (0xD608, 0xD606):  # sprmTDefTable / legacy version
                check(pos + 2 <= len(raw), "Missing table property size")
                size = u16(raw, pos) - 1
                pos += 2
            else:
                size = raw[pos]
                pos += 1
                if code == 0xC615 and size == 255:
                    check(pos < len(raw), "Missing tab stop records")
                    add = pos + 1 + 4 * raw[pos]
                    check(add < len(raw), "Truncated tab stop deletion list")
                    size = add - pos + 1 + 3 * raw[add]
        check(0 <= size <= len(raw) - pos, f"Truncated property 0x{code:04X}")
        yield code, raw[pos:pos + size], start, pos + size
        pos += size


@lru_cache(maxsize=2048)
def read_props(raw):
    return tuple((code, data) for code, data, _, _ in records(raw))


def toggled(value, base=False):
    check(value in (0, 1, 128, 129), "Invalid toggle operand")
    return bool(value & 1) ^ (bool(base) if value >= 128 else False)


def revision(props):
    return any(code in _REVISION and data and data[0] != 0 for code, data in props)


def revision_history(props, wall):
    """Fingerprint direct formatting preserved before the last active Wall.

    Session identifiers can change on an unrelated save. Their values have
    no bearing on the formatting that accepting or rejecting a mark restores.
    """
    # Only the last Wall is active and its zero operand cancels earlier
    # markers. The sgc bits select character, paragraph, table or section.
    last = next((i for i in reversed(range(len(props))) if props[i][0] == wall), None)
    if last is None or not props[last][1][0]:
        return None
    session_ids = {0x6815, 0x6816, 0x6817, 0x6467, 0x7479, 0x703A}
    return digest(b"".join(struct.pack("<HI", code, len(data)) + data
                           for code, data in props[:last]
                           if code != wall and not (code ^ wall) & 0x1C00 and code not in session_ids))


def font_names(data):
    if not data:
        return []
    count = u16(data)
    check(count <= 4096 and u16(data, 2) == 0, "Invalid font table")
    cursor, names = 4, []
    for _ in range(count):
        end = cursor + data[cursor] + 1
        check(cursor + 42 <= end <= len(data) and (end - cursor) % 2 == 0, "Invalid FFN length")
        text = data[cursor + 40:end].decode("utf-16-le")
        names.append(text.partition("\0")[0])
        cursor = end
    return names


@dataclass(frozen=True)
class Style:
    name: str
    base: int = 0xFFF
    char: tuple = ()
    para: tuple = ()
    table: tuple = ()
    kind: int = 1


def _style(record, size):
    kind = u16(record, 2) & 15
    parent = u16(record, 2) >> 4
    count = u16(record, 4) & 15
    supported(kind in (1, 2, 3, 4), "Unsupported style family")
    expected = {1: 2, 2: 1, 3: 3, 4: 1}[kind]
    supported(count <= expected, "Unresolved style revisions")
    length = u16(record, size)
    cursor = size + 2
    name = slice_at(record, cursor, 2 * length).decode("utf-16-le")
    cursor += 2 * length + 2
    lists = {}
    for field in {1: ("para", "char"), 2: ("char",), 3: ("table", "para", "char"),
                  4: ("para",)}[kind][:count]:
        n = u16(record, cursor)
        contents = slice_at(record, cursor + 2, n)
        cursor += 2 + n + n % 2
        lists[field] = read_props(contents[2:] if field == "para" else contents)
    return Style(name, parent, kind=kind, **lists)


def stylesheet(data):
    if not data:
        return [Style("Normal")], (0, 0, 0)
    header = u16(data)
    count, size = struct.unpack_from("<HH", data, 2)
    check(header >= 18 and count <= 4094 and size in (10, 18), "Invalid stylesheet header")
    defaults = struct.unpack_from("<hhh", data, 14)
    cursor = 2 + header
    styles = []
    for _ in range(count):
        length = u16(data, cursor)
        record = slice_at(data, cursor + 2, length)
        styles.append(_style(record, size) if length else None)
        cursor += length + 2
    return styles, defaults


def tabs(data: bytes, existing, *, close=False):
    """Merge tab stop changes, including the deletion tolerances of PChgTabs."""
    if len(data) < 2:
        raise Failure("invalid_input", "Truncated tab stop list")
    delete = data[0]
    pos = 1 + delete * (4 if close else 2)
    check(pos < len(data), "Truncated tab stop deletions")
    add = data[pos]
    check(pos + 1 + add * 3 <= len(data), "Truncated tab stop additions")
    result = {x: (align, fill) for x, align, fill in existing}
    for i in range(delete):
        where = i16(data, 1 + 2 * i) / 20
        span = u16(data, 1 + 2 * (delete + i)) / 20 if close else 0
        result = {x: pair for x, pair in result.items() if abs(x - where) > span}
    for i in range(add):
        x = i16(data, pos + 1 + 2 * i) / 20
        value = data[pos + 1 + 2 * add + i]
        result[x] = (value & 7, (value >> 3) & 7)
    return [[x, *result[x]] for x in sorted(result)]


def para_format(props):
    result = {
        "alignment": "left", "space_before_pt": 0, "space_after_pt": 0,
        "indent_left_pt": 0, "indent_right_pt": 0, "indent_first_line_pt": 0,
        "line_spacing": {"rule": "single"}, "keep_lines_together": False,
        "keep_with_next": False, "page_break_before": False, "widow_control": True,
        "snap_to_grid": True,
    }
    for code, data in props:
        if code in (0x2403, 0x2461):
            result["alignment"] = ALIGNMENT[data[0]] if data[0] < 5 else "justify"
        elif code in PARA_FLAGS:
            result[PARA_FLAGS[code]] = bool(data[0])
        elif code in INDENTS:
            result[INDENTS[code]] = i16(data) / 20
        elif code in (0xA413, 0xA414):
            result["space_before_pt" if code == 0xA413 else "space_after_pt"] = u16(data) / 20
        elif code == 0x6412:
            value, multiple = struct.unpack("<hh", data)
            if multiple:
                spacing = {"rule": "single"} if value == 240 else {"rule": "multiple", "value": value / 240}
            else:
                spacing = {"rule": "exact" if value < 0 else "at_least", "value": abs(value) / 20}
            result["line_spacing"] = spacing
        elif code in (0xC60D, 0xC615):
            result["tabs"] = tabs(data, result.get("tabs", []), close=code == 0xC615)
        elif code in (0x245B, 0x245C):
            key = "before_auto" if code == 0x245B else "after_auto"
            if data[0]:
                result[key] = True
            else:
                result.pop(key, None)
        elif code in (0x442D, 0xC64D):
            result["shading"] = shading(data)
        elif code == 0x2640:
            result["outline_level"] = data[0] + 1
        elif code == 0x460B:
            result["list_id"] = i16(data)
        elif code == 0x260A:
            result["list_level"] = data[0]
        elif code in (0x4455, 0x4456, 0x4457, 0x4458, 0x4459):
            key = {0x4455: "right_chars", 0x4456: "left_chars", 0x4457: "first_chars",
                   0x4458: "before_lines", 0x4459: "after_lines"}[code]
            result[key] = i16(data) / 100
        elif code in (0x2434, 0x2435, 0x2437, 0x2438, 0x246D, 0x2441):
            key = {0x2434: "whole_words", 0x2435: "overflow_punctuation", 0x2437: "space_latin",
                   0x2438: "space_digits", 0x246D: "contextual_spacing", 0x2441: "rtl"}[code]
            result[key] = bool(data[0])
    return result


def color(data):
    return data[:3].hex().upper() if data[3] != 255 else "auto"


# MS-DOC Ipat uses two non-contiguous ranges for percentage fills.
_TINTS = dict(enumerate((0, 100, 5, 10, 20, 25, 30, 40, 50, 60, 70, 75, 80, 90)))
_TINTS.update(enumerate((
    2.5, 7.5, 12.5, 15, 17.5, 22.5, 27.5, 32.5, 35, 37.5, 42.5, 45, 47.5, 52.5,
    55, 57.5, 62.5, 65, 67.5, 72.5, 77.5, 82.5, 85, 87.5, 92.5, 95, 97.5,
), start=0x23))


def shading(data):
    """Represent a patterned SHD as its mean tone on white paper."""
    def rgb(raw, default):
        value = color(raw)
        return value if value != "auto" else default

    def indexed(index, default):
        return _COLOR[index] if 0 < index < len(_COLOR) else default

    if len(data) == 10:
        fg, bg, pattern = rgb(data, "000000"), rgb(data[4:], None), u16(data, 8)
    elif len(data) == 2:
        value = u16(data)
        fg = indexed(value & 31, "000000")
        bg = indexed((value >> 5) & 31, None)
        pattern = value >> 10
    else:
        return None
    if not pattern:
        return bg
    if pattern == 0xFFFF or data == b"\xff\xff":
        return None
    percent = _TINTS.get(pattern, 50)
    return "".join(f"{round(a + (b - a) * percent / 100):02X}"
                   for a, b in zip(bytes.fromhex(bg or "FFFFFF"), bytes.fromhex(fg)))


class Formats:
    """Read formatting once per source, with caches local to its style tree."""

    def __init__(self, binary):
        self.binary = binary
        self.fonts = font_names(binary.entry(15))
        self.styles, self.defaults = stylesheet(binary.entry(1))
        self._styles = {}
        self._para = {}
        self._char = {}
        self._extra = {}
        self._char_raw = {}
        self.revisions = False
        self._check_revisions()

    def _check_revisions(self):
        # Inspect every subdocument, including fields, empty marks and shapes.
        for run in self.binary.chars.items:
            if revision(self.direct_char(run)):
                self.revisions = True
                return
        for run in self.binary.paras.items:
            # The optional trailing guard CP is outside every story.
            if run.start >= self.binary.coords.index(self.binary.bounds[-1]):
                continue
            if revision(self.direct_para(run)[1]):
                self.revisions = True
                return

    def extra(self, prm):
        if not prm:
            return ()
        if prm not in self._extra:
            if prm & 1:
                props = read_props(self.binary.prcs[prm >> 1])
            else:
                code = _SHORT.get((prm >> 1) & 127)
                supported(code is not None, "Unknown abbreviated property")
                props = ((code, bytes([prm >> 8])),)
            self._extra[prm] = props
        return self._extra[prm]

    def direct_char(self, run):
        key = run.raw, run.prm
        if key not in self._char_raw:
            self._char_raw[key] = read_props(run.raw) + self.extra(run.prm)
        return self._char_raw[key]

    def _expanded(self, raw):
        # sprmPHugePapx and sprmPTableProps can lead to one another.
        # Each terminates the enclosing property list (MS-DOC 2.6.2).
        seen = set()
        while True:
            for index, (code, data) in enumerate(read_props(raw)):
                if code not in (0x6646, 0x6645, 0x646B):
                    yield code, data
                    continue
                if code in (0x6646, 0x6645) and index:
                    continue
                pos = u32(data)
                check(pos not in seen and len(seen) < 16, "Cyclic or excessive paragraph indirection")
                seen.add(pos)
                n = u16(self.binary.data, pos)
                check(0 < n <= 0x3FA2, "Invalid paragraph extension length")
                raw = slice_at(self.binary.data, pos + 2, n)
                break
            else:
                return

    def direct_para(self, run):
        key = run.raw, run.prm
        if key not in self._para:
            index = u16(run.raw) if run.raw else 0
            props = tuple(self._expanded(run.raw[2:]))
            self._para[key] = index, props + self.extra(run.prm)
        return self._para[key]

    def style(self, index, depth=0):
        if index == 0xFFF or not self.styles:
            return Style("")
        if index not in self._styles:
            check(0 <= index < len(self.styles) and depth < 64, "Invalid style reference or cycle")
            raw = self.styles[index]
            if raw is None:
                return Style("")
            base = self.style(raw.base, depth + 1)
            self._styles[index] = Style(raw.name, raw.base, base.char + raw.char, base.para + raw.para,
                                        base.table + raw.table, raw.kind)
        return self._styles[index]

    def font(self, index):
        if 0 <= index < len(self.fonts):
            return self.fonts[index]
        return self.fonts[0] if self.fonts else "Times New Roman"

    def paragraph(self, run, table_style=0xFFF):
        index, direct = self.direct_para(run)
        style = self.style(index)
        props = self.style(table_style).para + style.para + direct
        return index, style.name, props, para_format(props)

    def character(self, run, paragraph_style, table_style=0xFFF):
        key = paragraph_style, table_style, run.raw, run.prm
        if key in self._char:
            return self._char[key]
        base = self.style(table_style).char + self.style(paragraph_style).char
        direct = self.direct_char(run)
        result = {
            "font": self.font(self.defaults[0]), "font_east_asia": self.font(self.defaults[1]),
            "size_pt": 10, "color": "auto", "underline": "none", "highlight": "none",
            "spacing_pt": 0, "scale_percent": 100, "position_pt": 0,
            "superscript": False, "subscript": False,
            **dict.fromkeys(TOGGLES.values(), False),
        }
        self._apply(result, base)
        result = self.apply_character(result, direct)
        self._char[key] = result
        return result

    def apply_character(self, base, props):
        result = base.copy()
        cascade = base
        for code, data in props:
            if code in (0x4A30, 0x2A33):
                # sprmCIstd and sprmCPlain reset direct formatting to the
                # paragraph's defaults. Object identity and hints survive.
                retained = {key: result[key] for key in _RETAINED if key in result}
                result = base.copy()
                if code == 0x4A30:
                    char_style = self.style(u16(data))
                    if char_style.name:
                        result["style"] = char_style.name
                    self._apply(result, char_style.char)
                result.update(retained)
                cascade = result.copy()
            else:
                self._apply(result, ((code, data),), cascade)
        return result

    def _apply(self, out, props, cascade=None):
        for code, data in props:
            if code in TOGGLES:
                key = TOGGLES[code]
                out[key] = toggled(data[0], (cascade or out)[key])
            elif code == 0x4A43:
                out["size_pt"] = u16(data) / 2
            elif code in (0x4A4F, 0x4A50, 0x4A51):
                key = {0x4A4F: "font", 0x4A50: "font_east_asia", 0x4A51: "font_other"}[code]
                out[key] = self.font(u16(data))
            elif code == 0x2A3E:
                out["underline"] = UNDERLINE.get(data[0], f"style-{data[0]}")
            elif code == 0x2A42 and data[0] < len(_COLOR):
                out["color"] = _COLOR[data[0]]
            elif code == 0x6870:
                out["color"] = color(data)
            elif code == 0x2A0C and data[0] < len(HIGHLIGHT):
                out["highlight"] = HIGHLIGHT[data[0]]
            elif code in (0x4866, 0xCA71):
                out["shading"] = shading(data)
            elif code == 0x6877:
                out["underline_color"] = color(data)
            elif code == 0x484B:
                out["kerning_pt"] = i16(data) / 2
            elif code == 0x8840:
                out["spacing_pt"] = i16(data) / 20
            elif code == 0x4852:
                out["scale_percent"] = u16(data)
            elif code == 0x4845:
                out["position_pt"] = i16(data) / 2
            elif code == 0x286F:
                if data[0] == 0xFF:
                    out.pop("font_hint", None)
                else:
                    out["font_hint"] = data[0]
            elif code == 0x2A48:
                out["superscript"], out["subscript"] = data[0] == 1, data[0] == 2
            elif code == 0x6A09:
                out["symbol"] = u16(data, 2)
                out["symbol_font"] = self.font(u16(data))
            elif code == 0x6A03:
                out["object_offset"] = u32(data)
            elif code in (0x0855, 0x0802):
                key = "special" if code == 0x0855 else "field_hidden"
                if toggled(data[0], (cascade or out).get(key, False)):
                    out[key] = True
                else:
                    out.pop(key, None)
