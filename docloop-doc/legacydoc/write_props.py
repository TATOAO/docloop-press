"""Serialize validated editor formatting as MS-DOC direct properties."""

from __future__ import annotations

import struct
from dataclasses import replace

from .binary import check, supported, u16, units
from .properties import ALIGNMENT, HIGHLIGHT, PARA_FLAGS, TOGGLES, UNDERLINE, records


def _modify(raw, properties):
    """Drop superseded opcodes only. Leave unknown operands byte-for-byte intact."""
    out = bytearray()
    for code, _, a, b in records(raw):
        if code not in properties:
            out.extend(raw[a:b])
    for code, value in properties.items():
        if value is None:
            continue
        out.extend(struct.pack("<H", code))
        if isinstance(value, bytes):
            out.extend(value)
        elif code >> 13 in (0, 1):
            out.append(value)
        else:
            out.extend(struct.pack("<h", value))
    return bytes(out)


def _fonts(doc, image, args):
    names = list(doc.formats.fonts)
    table = bytearray(doc.binary.entry(15) or bytes(4))

    def index(name):
        if name not in names:
            supported(0 < units(name) <= 31 and len(names) < 4096, "Invalid or excessive font names")
            # Size byte, FFID, regular weight, DEFAULT_CHARSET, no alternate
            # name. All-zero PANOSE and signature leave substitution open.
            encoded = (name + "\0").encode("utf-16-le")
            table.extend(struct.pack("<BBhB35x", 39 + len(encoded), 0, 400, 1))
            table.extend(encoded)
            names.append(name)
        return names.index(name)

    result = {}
    for name, codes in (("font", (0x4A4F, 0x4A51, 0x4A5E)), ("font_east_asia", (0x4A50,))):
        if name in args:
            if not names:
                index(doc.formats.font(0))  # Preserve the previous implicit default font.
            result.update(dict.fromkeys(codes, index(args[name])))
    if names != doc.formats.fonts:
        struct.pack_into("<H", table, 0, len(names))
        image.write(15, table)
    return result


def _character_properties(doc, image, args):
    result = _fonts(doc, image, args)
    for code, key in {**TOGGLES, 0x085C: "bold", 0x085D: "italic"}.items():
        if key in args:
            result[code] = args[key]
    for code, name, scale in ((0x4A43, "size_pt", 2), (0x4A61, "size_pt", 2),
                              (0x4845, "position_pt", 2), (0x8840, "spacing_pt", 20),
                              (0x4852, "scale_percent", 1)):
        if name in args:
            result[code] = round(args[name] * scale)
    if "underline" in args:
        result[0x2A3E] = next(i for i, name in UNDERLINE.items() if name == args["underline"])
    if "color" in args:
        color = args["color"]
        result[0x2A42] = None
        result[0x6870] = b"\0\0\0\xff" if color == "auto" else bytes.fromhex(color) + b"\0"
    if "highlight" in args:
        result[0x2A0C] = HIGHLIGHT.index(args["highlight"])
    return result


def format_characters(doc, image, start, end, args):
    props = _character_properties(doc, image, args)
    cp = doc.binary.coords.cp
    owner = None
    if "superscript" in args or "subscript" in args:
        owner = next(p for p in doc.paragraphs() if p.start <= start < end <= p.end)
    for run in doc.binary.chars.items:
        lo, hi = max(start, run.start), min(end, run.stop)
        if lo >= hi:
            yield cp(run.stop), run
            continue
        if run.start < lo:
            yield cp(lo), run
        if owner:
            # Both options share a single opcode. Disabling one must not
            # clear the other on an adjacent run with different formatting.
            old = doc.formats.character(run, owner.char_style_id, owner.table_style)
            sup = args.get("superscript", old["superscript"])
            sub = args.get("subscript", old["subscript"])
            props[0x2A48] = 1 if sup else 2 if sub else 0
        supported(not any(code in props for code, _ in doc.formats.extra(run.prm)),
                  "Character format overridden by a piece property")
        yield cp(hi), replace(run, raw=_modify(run.raw, props))
        if hi < run.stop:
            yield cp(run.stop), run


def _paragraph_properties(args):
    result = {code: args[key] for code, key in PARA_FLAGS.items() if key in args}
    if "alignment" in args:
        result[0x2403] = result[0x2461] = ALIGNMENT.index(args["alignment"])
    if "outline_level" in args:
        result[0x2640] = args["outline_level"] - 1
    if "line_spacing" in args:
        line = args["line_spacing"]
        rule = line["rule"]
        multiple = rule in ("multiple", "single")
        n = 240 if rule == "single" else round(line["value"] * (240 if multiple else 20))
        result[0x6412] = struct.pack("<hh", -n if rule == "exact" else n, multiple)
    for name, old, current, chars in (
        ("indent_left_pt", 0x840F, 0x845E, 0x4456),
        ("indent_right_pt", 0x840E, 0x845D, 0x4455),
        ("indent_first_line_pt", 0x8411, 0x8460, 0x4457),
    ):
        if name in args:
            result[chars] = None
            result[old] = result[current] = round(args[name] * 20)
    if "indent_left_pt" in args:
        result[0x4610] = result[0x465F] = None
    for name, code, auto, lines in (("space_before_pt", 0xA413, 0x245B, 0x4458),
                                    ("space_after_pt", 0xA414, 0x245C, 0x4459)):
        if name in args:
            result[lines] = None
            result[auto] = False
            result[code] = round(args[name] * 20)
    return result


def split_mark(run):
    """An additional paragraph in a nested cell does not end that cell."""
    if any(code == 0x244B for code, *_ in records(run.raw[2:])):
        return replace(run, raw=run.raw[:2] + _modify(run.raw[2:], {0x244B: None}))
    return run


def format_paragraphs(doc, runs, start, end, args):
    props = _paragraph_properties(args)
    inherited = {}
    for p in doc.paragraphs():
        if start <= p.end <= end:
            inherited[p.end] = dict(doc.formats.style(p.table_style).para
                                    + doc.formats.style(p.style_id).para)
    matched = False
    for cp, run in runs:
        mark = doc.binary.coords.index(cp) - 1
        if start <= mark <= end:
            supported(not any(code in props for code, _ in doc.formats.extra(run.prm)),
                      "Paragraph format overridden by a piece property")
            direct = run.raw[2:]
            supported(not any(code in (0x6646, 0x6645, 0x646B) for code, *_ in records(direct)),
                      "Cannot modify external paragraph properties")
            style = args.get("style_id", u16(run.raw) if run.raw else 0)
            # Clearing a direct alternate unit can otherwise reveal another
            # nonzero value inherited from the paragraph or table style.
            changes = props.copy()
            for code in range(0x4455, 0x445A):
                if code in changes and code in inherited.get(mark, {}):
                    changes[code] = 0
            raw = struct.pack("<H", style) + _modify(direct, changes)
            run = replace(run, raw=raw)
            matched = True
        yield cp, run
    check(matched, "No paragraph mark in selected range")
