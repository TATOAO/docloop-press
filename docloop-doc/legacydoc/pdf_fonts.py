"""Embed only the glyphs drawn, with explicit PDF widths and Unicode maps."""

from __future__ import annotations

import struct
from hashlib import sha256
from io import BytesIO

import uharfbuzz as hb

from .canvas import color, number
from .errors import Failure
from .shaping import Run

_CID_INFO = "<< /Registry (Adobe) /Ordering (Identity) /Supplement 0 >>"
_MAX_CODES = 65534  # PDF Identity-H uses two bytes. CFF also needs .notdef.


def _unicode(mapping):
    parts = [
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def /CMapType 2 def",
        "1 begincodespacerange <0000> <FFFF> endcodespacerange",
    ]
    # A continuation outline in a cluster contributes no further characters.
    # Omitting its mapping makes readers interpret the CID as a code point.
    pairs = [(cid, txt.encode("utf-16-be").hex()) for cid, txt in sorted(mapping.items())]
    for i in range(0, len(pairs), 100):
        group = pairs[i:i + 100]
        parts.append(f"{len(group)} beginbfchar")
        parts.extend(f"<{cid:04X}> <{txt}>" for cid, txt in group)
        parts.append("endbfchar")
    parts.append("endcmap CMapName currentdict /CMap defineresource pop end end")
    return "\n".join(parts).encode()


def _subset(font, gids):
    # Positions have already been resolved. Retaining OpenType layout tables
    # needlessly pulls in unused alternates from large CJK collections.
    inp = hb.SubsetInput()
    inp.flags = (hb.SubsetFlags.NO_HINTING | hb.SubsetFlags.NOTDEF_OUTLINE
                 | hb.SubsetFlags.CFF_IDENTITY_CHARSET | hb.SubsetFlags.DOWNGRADE_CFF2)
    if font.face.has_var_data:
        inp.pin_all_axes_to_default(font.face)
    inp.glyph_set.update(gids)
    for tag in ("GSUB", "GPOS", "GDEF", "BASE", "kern", "vhea", "vmtx", "VORG"):
        inp.drop_table_tag_set.add(int.from_bytes(tag.encode()))
    inp.layout_feature_tag_set.clear()
    try:
        plan = hb.SubsetPlan(font.face, inp)
        subset, mapping = plan.execute(), plan.old_to_new_glyph_mapping
        if not subset.glyph_count or any(gid not in mapping for gid in gids):
            raise Failure("invalid_input", "Incomplete embedded font subset")
        return subset, mapping
    except hb.HarfBuzzError as exc:
        raise Failure("environment", "Could not subset an embedded font") from exc


def _cff_program(subset, gids):
    """Give each PDF character its own CID, even when several share an outline."""
    from fontTools.cffLib import (
        CFFFontSet,
        CharStrings,
        FDArrayIndex,
        FDSelect,
        FontDict,
    )
    from fontTools.ttLib import TTFont

    with TTFont(recalcBBoxes=False) as ot:
        cff = CFFFontSet()
        cff.decompile(BytesIO(subset.reference_table("CFF ").data), ot, isCFF2=False)
        top = cff.topDictIndex[0]
        old, names = top.CharStrings, top.charset
        if not hasattr(top, "FDArray"):
            # Name-keyed OpenType/CFF needs a font dictionary before it can be
            # embedded as CIDFontType0C. Reuse the private dictionary verbatim.
            fd = FontDict()
            fd.FontName, fd.Private = cff.fontNames[0], top.Private
            del top.Private
            top.rawDict.pop("Private", None)
            top.rawDict.pop("Encoding", None)
            top.FDArray = FDArrayIndex()
            top.FDArray.append(fd)
        top.ROS = "Adobe", "Identity", 0
        top.CIDCount = len(gids) + 1
        top.FDSelect = FDSelect()
        top.CharStrings = CharStrings(None, None, cff.GlobalSubrs, None, top.FDSelect, top.FDArray)
        top.charset = []
        for cid, gid in enumerate([0, *gids]):
            glyph, selector = old.getItemAndSelector(names[gid])
            name = f"cid{cid:05d}" if cid else ".notdef"
            top.charset.append(name)
            top.CharStrings[name] = glyph
            top.FDSelect.append(selector or 0)
        data = BytesIO()
        cff.compile(data, ot)
        return data.getvalue()


def _font_name(name):
    return "".join(chr(c) if 33 <= c <= 126 and c not in b"#()<>[]{}/%" else f"#{c:02X}"
                   for c in name.encode("utf-8"))


class EmbeddedFont:
    def __init__(self, face, font, index):
        self.face = face
        self.font = font
        self.name = f"F{index}"
        self.codes = {}
        self.widths = {}

    def add(self, run):
        for g in run.glyphs:
            self.codes.setdefault((g.gid, g.text), len(self.codes) + 1)
            if len(self.codes) > _MAX_CODES:
                raise Failure("unsupported_feature", "Too many glyphs for one PDF font")

    def embed(self, pdf):
        face = self.face
        factor = 1000 / face.upem
        gids = sorted({gid for gid, _ in self.codes})
        subset, mapping = _subset(self.font, gids)
        if "CFF " in subset.table_tags:
            try:
                data = _cff_program(subset, [mapping[gid] for gid, _ in self.codes])
            except (AssertionError, IndexError, KeyError, ValueError, OverflowError, struct.error) as exc:
                raise Failure("invalid_input", "Could not encode CFF outlines") from exc
            subtype = "CIDFontType0"
            file_key = "FontFile3"
            program = pdf.stream(data, "/Subtype /CIDFontType0C")
            cid_map = ""
        elif "glyf" in subset.table_tags:
            data = subset.blob.data
            subtype = "CIDFontType2"
            file_key = "FontFile2"
            program = pdf.stream(data, f"/Length1 {len(data)}")
            table = bytearray(2 * (len(self.codes) + 1))
            for (gid, _), cid in self.codes.items():
                struct.pack_into(">H", table, 2 * cid, mapping[gid])
            cid_map = f"/CIDToGIDMap {pdf.stream(bytes(table))}"
        else:
            raise Failure("unsupported_feature", "Unsupported font subset format")
        tag = "".join(chr(65 + c % 26) for c in sha256(data).digest()[:6])
        base = tag + "+" + _font_name(face.postscript)
        bbox = " ".join(number(v * factor) for v in face.bbox)
        desc = pdf.add(
            f"<< /Type /FontDescriptor /FontName /{base} /Flags {68 if face.italic else 4} "
            f"/FontBBox [{bbox}] /ItalicAngle {number(face.angle)} "
            f"/Ascent {number(face.ascent * factor)} /Descent {number(-face.descent * factor)} "
            f"/CapHeight {number(face.cap_height * factor)} /StemV {120 if face.bold else 80} "
            f"/{file_key} {program} >>"
        )
        chars = {}
        for (gid, text), cid in self.codes.items():
            chars[cid] = text
            self.widths[cid] = self.font.get_glyph_h_advance(gid) * factor
        # add() assigns consecutive CIDs in insertion order, starting at 1.
        widths = " ".join(map(number, self.widths.values()))
        child = pdf.add(f"<< /Type /Font /Subtype /{subtype} /BaseFont /{base} "
                        f"/CIDSystemInfo {_CID_INFO} /FontDescriptor {desc} "
                        f"/W [1 [{widths}]] {cid_map} >>")
        cmap = pdf.stream(_unicode(chars))
        self.ref = pdf.add(f"<< /Type /Font /Subtype /Type0 /BaseFont /{base} /Encoding /Identity-H "
                           f"/DescendantFonts [{child}] /ToUnicode {cmap} >>")

    def draw(self, x, y, run: Run, rgb):
        fill = color(rgb)
        skew = ".2126" if run.fake_italic else "0"
        ops = [f"q {fill} rg BT /{self.name} {number(run.size)} Tf"]
        if run.fake_bold:
            ops.append(f"2 Tr {fill} RG {number(run.size * .03)} w")
        ops.append(f"{number(run.scale)} 0 {skew} 1 {number(x)} {number(y)} Tm")
        # TJ distances are in thousandths of the unscaled em. Apply positioning
        # changes on top of nominal widths so PDF search still sees whole runs.
        factor = 1000 / (run.size * run.scale)
        shift = delta = 0
        continuation = False
        parts = []
        for g in run.glyphs:
            cid = self.codes[g.gid, g.text]
            if not g.text:
                continuation = True
            if shift != g.y:
                if parts:
                    ops.append("[<" + "".join(parts) + ">] TJ")
                    parts = []
                ops.append(number(g.y) + " Ts")
                shift = g.y
            adjust = delta - g.x * factor
            if abs(adjust) > .001:
                parts.append(">" + number(adjust) + "<")
            parts.append(f"{cid:04X}")
            delta = self.widths[cid] + (g.x - g.advance) * factor
        ops.append("[<" + "".join(parts) + ">] TJ ET Q")
        if continuation:
            # Some readers ignore empty ToUnicode entries. Preserve a single
            # logical text span when OpenType expands a character into pieces.
            text = "".join(g.text for g in run.glyphs).encode("utf-16-be").hex()
            ops.insert(0, f"/Span << /ActualText <FEFF{text}> >> BDC")
            ops.append("EMC")
        return " ".join(ops)
