"""Project paragraph spans into printable inline content in source order.

Use stored field results except for local counters, relative positioning
and form checkboxes. Never execute an instruction or resolve external data.
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from functools import lru_cache

from .fields import marks

_COUNTER = re.compile(r"\s*((?ai:PAGE|NUMPAGES|SECTION))\b")
_FORMAT = re.compile(r"\\\*\s+((?ai:ROMAN|ALPHABETIC|ARABIC))\b")
_FORMTEXT = re.compile(r"\s*FORMTEXT\b", re.IGNORECASE)
_ADVANCE = re.compile(r"\s*ADVANCE\s+(?:\\[udlr]\s*[0-9]{1,4}\s*)+", re.IGNORECASE)
_STEP = re.compile(r"\\([udlr])\s*([0-9]+)", re.IGNORECASE)
_MARKERS = re.compile(r"[\x00-\x1f\u00ad\u200b\ufffc]")
BREAKS = frozenset("\n\v\f\x0e")
SOFT_HYPHEN = "\u00ad"
# These spaces advance without contributing a font box to line height.
# Other Unicode separators, including NBSP and thin space, do contribute.
HEIGHT_NEUTRAL_SPACES = " \u2002\u2003\u2005\u3000"
LEADERS = {1: ".", 2: "-", 3: "_", 4: "━", 5: "·"}
_PRINTABLE = {**dict.fromkeys(range(32)), 0x1E: "\u2011", 0x1F: "-", 0xAD: "-",
              0x200B: None, 0xFFFC: None}


def east_asian(ch):
    return len(ch) == 1 and ch >= "\u2e80" and unicodedata.east_asian_width(ch) in "WF"


@dataclass(slots=True)
class Glyph:
    index: int
    text: str
    char: dict
    advance: float
    picture: object | None = None
    rise: float = 0


@dataclass(slots=True)
class _CheckBox:
    width: float
    height: float
    checked: bool

    def draw(self, page, x, y):
        inset = self.height * .07
        x += (self.width - self.height) / 2 + inset
        y += inset
        side = self.height - inset * 2
        page.rect(x, y, side, side, stroke="000000")
        if self.checked:
            page.line(x, y, x + side, y + side)
            page.line(x, y + side, x + side, y)


def _counter_format(field):
    if field.locked or field.private_result:
        return None
    match = _COUNTER.match(field.code)
    if not match:
        return None
    name = match[1].upper()
    # An unswitched PAGE field inherits its host section's format.
    kind = None if name == "PAGE" else 0
    switch = _FORMAT.search(field.code)
    if switch:
        style = switch[1]
        kind = {"ROMAN": 1, "ALPHABETIC": 3, "ARABIC": 0}[style.upper()]
        if kind and style.islower():
            kind += 1
    return name, kind


def _counter(field, section, page_number, page_count):
    counter = _counter_format(field)
    if not counter:
        return None
    name, kind = counter
    if kind is None:
        kind = section.get("number_format", 0)
    number = {"PAGE": page_number, "NUMPAGES": page_count, "SECTION": section.get("index", 0) + 1}[name]
    if name == "PAGE" and callable(number):
        number = number(field.start)
    if not kind:
        return str(number)
    from .number_formats import format_number
    return format_number(number, kind)


@lru_cache(maxsize=256)
def _counter_alphabet(kind):
    if not kind:
        return "0123456789"
    from .number_formats import format_number

    # Pagination is still unknown. The first thousand covers the cycles,
    # hundreds and Roman M. Section restarts can also use a ten-thousand unit.
    # Some schemes fall back to decimal outside their supported range.
    chars = set("0123456789" + format_number(10_000, kind))
    for n in range(1001):
        chars.update(format_number(n, kind))
    return "".join(sorted(chars))


def _uncached(doc, paragraph, field, canvas, section, page_number, page_count, skip):
    # FORMCHECKBOX paints the FFData control itself. Its stored result
    # may be private even when the control is meant to be visible.
    if field.private_parent:
        return
    form = field.form
    checkbox = form and "checked" in form
    text = _counter(field, section, page_number, page_count)
    move = len(field.code) <= 128 and _ADVANCE.fullmatch(field.code)
    if not checkbox and not text and not move:
        return
    run = doc.binary.chars.at(field.start)
    # An uncached field has no printable span to carry its revision mark.
    if doc.formats.revisions and any(
        kind == skip for kind, _, _ in marks(doc.formats.direct_char(run), doc.authors)
    ):
        return
    char = doc.formats.character(run, paragraph.char_style_id, paragraph.table_style)
    if char.get("hidden") or char.get("field_hidden"):
        return
    if checkbox:
        size = form.get("size_pt") or char["size_pt"]
        box = _CheckBox(size * 1.2, size, form["checked"])
        yield Glyph(field.start, "\ufffc", char, box.width, box)
    elif move:
        amount = {key.lower(): int(n) for key, n in _STEP.findall(field.code)}
        dx = amount.get("r", 0) - amount.get("l", 0)
        dy = amount.get("u", 0) - amount.get("d", 0)
        yield Glyph(field.start, "", char, dx, rise=dy)
    else:
        yield Glyph(field.start, text, char, canvas.measure(text, char))


def _text(canvas, text, char, index):
    # Bound shaping buffers for paragraphs containing a single enormous run.
    for pos in range(0, len(text), 4096):
        part = text[pos:pos + 4096]
        widths = canvas.advances(part, char)
        for i, (ch, advance) in enumerate(zip(part, widths, strict=True)):
            yield Glyph(index + pos + i, ch, char, advance)


def visible_span(span, skip):
    """Use the same projection for inline content and floating anchors."""
    if span.change == skip or span.char.get("hidden"):
        return False
    return not span.field or not (span.field.private_result or span.char.get("field_hidden"))


def font_text(doc, view):
    """Collect text for automatic font discovery before pagination."""
    skip = "ins" if view == "original" else "del"
    counters = set()
    for p in doc.paragraphs():
        if p.story in doc.comments:
            continue
        if p.label:
            yield p.label.text, p.label.char
        for span in p.spans:
            if visible_span(span, skip):
                yield span.text.translate(_PRINTABLE), span.char
        if "\t" in p.text:
            yield "".join(LEADERS.get(t[2], "") for t in p.para.get("tabs", ())), p.mark_char
        if "\x02" in p.text:
            counters.add(0)
        for field in p.fields:
            if not field.hidden_marker and not field.nested and (counter := _counter_format(field)):
                counters.add(counter[1])
    if None in counters:
        # A single header or footer can be reused in several sections.
        counters.remove(None)
        counters.update(s["number_format"] for s in doc.sections)
    for kind in counters:
        text = _counter_alphabet(kind)
        yield text + text.upper(), {}


def _joined_blank(spans, i, skip):
    """An East Asian blank run can span multiple formatting records."""
    here = spans[i]
    for j in (i - 1, i + 1):
        if 0 <= j < len(spans):
            other = spans[j]
            if not visible_span(other, skip) or other.char.get("font_hint") != 1:
                continue
            if j < i:
                if other.index + len(other.text) == here.index and other.text.endswith(" "):
                    return True
            elif here.index + 1 == other.index and other.text.startswith(" "):
                return True
    return False


def _span(doc, paragraph, i, canvas, start, skip):
    span = paragraph.spans[i]
    char, text = span.char, span.text
    if text == " " and char.get("font_hint") == 1 and _joined_blank(paragraph.spans, i, skip):
        char = dict(char, _east_blank=True)
    if span.field and text and not text.strip("\u2002") and _FORMTEXT.match(span.field.code):
        # Blank legacy text controls reserve digit-width input positions
        # and a line box even where literal en spaces would have none.
        extra = canvas.measure("0", char) - canvas.measure("\u2002", char)
        char = dict(char, _form_placeholder=True)
        if extra > 0:
            char["spacing_pt"] = char.get("spacing_pt", 0) + extra
    for match in _MARKERS.finditer(text, start):
        yield from _text(canvas, text[start:match.start()], char, span.index + start)
        start = match.end()
        i = span.index + match.start()
        ch = match.group()
        if ch == "\ufffc":
            ch = doc.binary.text[i]
        if ch == "\x01" and "object_offset" in char:
            from .drawings import inline
            pic = inline(doc, char)
            if pic is not None:
                yield Glyph(i, "\ufffc", char, pic.width, pic)
        elif ch == "\x02":
            target = doc.notes.get(i, paragraph.story)
            if "#" in target:
                number = target.rsplit("#", 1)[1]
                yield Glyph(i, number, char, canvas.measure(number, char))
        elif ch in BREAKS or ch in "\t\u200b":
            yield Glyph(i, ch, char, 0)
        elif ch in ("\x1f", SOFT_HYPHEN):
            yield Glyph(i, SOFT_HYPHEN, char, canvas.measure("-", char))
        elif ch == "\x1e":
            yield Glyph(i, "\u2011", char, canvas.measure("\u2011", char))
    yield from _text(canvas, text[start:], char, span.index + start)


def glyphs(doc, paragraph, canvas, section, page_number, page_count, view, *, balance=True, raw_start=0):
    """Yield measured source glyphs. Hidden runs still have raw offsets."""
    fields = paragraph.fields
    first = bisect_left(fields, raw_start, key=lambda f: f.start)
    empty = (fields[i] for i in range(first, len(fields)) if not fields[i].nested
             and fields[i].result in (None, fields[i].end - 1))
    pending = next(empty, None)
    skip = "ins" if view == "original" else "del"
    counters = {}
    spans = paragraph.spans
    first = bisect_right(spans, raw_start, key=lambda s: s.index + len(s.text))
    for i in range(first, len(spans)):
        span = spans[i]
        while pending and pending.start < span.index:
            yield from _uncached(doc, paragraph, pending, canvas, section, page_number, page_count, skip)
            pending = next(empty, None)
        if not visible_span(span, skip):
            continue
        if span.field:
            field = span.field
            if field.start not in counters:
                if field.start < raw_start and not field.locked and _COUNTER.match(field.code):
                    counters[field.start] = True
                    continue
                value = _counter(field, section, page_number, page_count)
                counters[field.start] = value is not None
                if value is not None:
                    yield Glyph(field.start, value, span.char, canvas.measure(value, span.char))
            if counters[field.start]:
                continue
        source = _span(doc, paragraph, i, canvas, max(0, raw_start - span.index), skip)
        tracking = span.char.get("spacing_pt", 0)
        if balance and tracking:
            # Copts60.fDntBlnSbDbWid negates balanceSingleByteDoubleByteWidth.
            # With balancing enabled, full-width characters receive two
            # increments of tracking. Preserve the same spacing at draw time.
            wide = dict(span.char, spacing_pt=2 * tracking)
            for g in source:
                if east_asian(g.text):
                    g.char = wide
                    g.advance = max(0, g.advance + tracking)
                yield g
        else:
            yield from source
    while pending:
        yield from _uncached(doc, paragraph, pending, canvas, section, page_number, page_count, skip)
        pending = next(empty, None)
