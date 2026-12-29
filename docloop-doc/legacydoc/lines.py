"""Set horizontal Word lines in points and retain drawing runs for pagination."""
from __future__ import annotations

import math
import unicodedata
from bisect import bisect_right
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass, field
from itertools import pairwise

from .binary import supported
from .inline import BREAKS, HEIGHT_NEUTRAL_SPACES, LEADERS, SOFT_HYPHEN, Glyph, glyphs
from .inline import east_asian as _east

# Opening and closing characters for East Asian line breaking. Word also
# stores document-specific overrides in DopTypography.
_OPEN = frozenset("$([{£¥‘“〈《「『【〔〖〝﹙﹛﹝＄（［｛｢￡￥")
_CLOSE = frozenset("!%),.:;>?]}¢°·’”…‰′″℃、。々〉》」』】〕〗〞゛゜ゝゞ・ヽヾ！％），．：；？］｝｡｣､･ﾞﾟ￠")
_STRICT_KANA = frozenset("ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶーｧｨｩｪｫｬｭｮｯｰ")
_SPACE = frozenset(" \u2002\u2003\u2009\u3000\u200b")
_CELL_TRIM = _SPACE - {"\u3000"}
_GLUE = frozenset("\u00a0\u2011\u202f\u2060\ufeff")
_MANUAL = {"\f": "page", "\x0e": "column"}
_EPS = .001
_LINE_LIMIT = 65536
_PARAGRAPH_LINE_LIMIT = 65536


def _twips(points):
    return math.floor(points * 20 + .5) / 20


def _continuation(ch):
    return len(ch) == 1 and not ch.isascii() and (
        ch == "\u200d" or "\U0001f3fb" <= ch <= "\U0001f3ff"
        or "\U000e0020" <= ch <= "\U000e007f" or unicodedata.category(ch).startswith("M")
    )


def _word_part(ch):
    return not _east(ch) and (ch.isalnum() or ch in ("-", "‐"))


@dataclass(slots=True)
class _Run:
    x: float
    text: str
    char: dict
    picture: object | None = None
    rise: float = 0
    repeat: int = 1


@dataclass(slots=True)
class Line:
    height: float
    baseline: float
    width: float
    break_after: str | None
    runs: list[_Run]
    notes: tuple[str, ...]
    start: int
    end: int
    natural_height: float
    anchor_x: dict[int, float] = field(default_factory=dict)

    def draw(self, page, x, y):
        baseline = y + self.baseline
        # Paint the backgrounds of overlapping runs before any line ink.
        with getattr(page, "text_line", nullcontext)():
            for run in self.runs:
                origin = baseline - run.rise
                if run.picture is not None:
                    run.picture.draw(page, x + run.x, origin - run.picture.height)
                elif run.text:
                    page.text(x + run.x, origin, run.text * run.repeat, run.char)


@dataclass(slots=True)
class _Slot:
    glyph: Glyph
    width: float
    gap: float = 0
    left_trim: float = 0
    right_trim: float = 0
    leader: int = 0
    tab_right: float | None = None
    aligned_tab: bool = False


class _Stream:
    """Limited lookahead for aligned tabs, with pushback at word boundaries."""

    def __init__(self, source):
        self.source = iter(source)
        self.buffer = deque()

    def pop(self):
        return self.buffer.popleft() if self.buffer else next(self.source, None)

    def next_is_tab(self):
        if not self.buffer:
            glyph = next(self.source, None)
            if glyph is not None:
                self.buffer.append(glyph)
        return bool(self.buffer and self.buffer[0].text == "\t")

    def tab_width(self, limit, decimal):
        width = 0
        pending = []
        while width < limit:
            glyph = self.pop()
            if glyph is None:
                break
            supported(len(pending) < _LINE_LIMIT, "Oversized aligned tab")
            pending.append(glyph)
            ch = glyph.text
            if ch == "\t" or ch in BREAKS or decimal and ch in (".", ","):
                break
            if ch != SOFT_HYPHEN:
                width += glyph.advance
        self.buffer.extendleft(reversed(pending))
        return width


class _Paragraph:
    def __init__(self, doc, paragraph, section, width, canvas, in_table):
        self.p = paragraph
        self.notes = doc.notes
        self.anchors = deque(sorted(shape.anchor for shape in paragraph.shapes))
        self.canvas = canvas
        self.para = para = paragraph.para
        self.left = para["indent_left_pt"]
        self.first = para["indent_first_line_pt"]
        self.in_box = "/txbx[" in paragraph.path
        self.right = width - para["indent_right_pt"]
        self.default_tab = doc.default_tab_pt or 36
        props = dict(paragraph.props)
        self.kinsoku = props.get(0x2433, b"\1")[0]
        self.font_align = int.from_bytes(props.get(0x4439, b"\4\0"), "little")
        self.whole = para.get("whole_words", True)
        self.options = opts = doc.settings
        self.split_page_mark = opts["split_page_break_and_mark"] and paragraph.mark == "\r"
        self.forget_last_tab = opts["ignore_last_tab_alignment"]
        opening, closing = opts["line_opening"], opts["line_closing"]
        self.opening = _OPEN if opening is None else frozenset(opening)
        self.closing = _CLOSE if closing is None else frozenset(closing)
        self.strict_kana = opts["strict_kana"]
        mode = section.get("grid", 0)
        self.pitch = section.get("grid_pitch_pt", 0) if mode and para["snap_to_grid"] else 0
        if in_table and not opts["adjust_table_line_height"]:
            self.pitch = 0
        self.char_space = section.get("char_space_pt", 0) if mode in (1, 3) else 0
        self.hanging = para.get("overflow_punctuation", True) and (not mode or opts["allow_grid_punctuation_overflow"])
        self.compress = opts["compress_punctuation"] and (mode != 3 or opts["compress_grid_punctuation"])
        self.kern = opts["kern_punctuation"]

    def anchor_x(self, slots, x, end, terminal):
        """Caret positions for character-relative, nonprinting Spa anchors."""
        result = {}
        i = 0
        while self.anchors and (terminal or self.anchors[0] < end):
            anchor = self.anchors.popleft()
            while i < len(slots) and slots[i].glyph.index < anchor:
                x += slots[i].gap + slots[i].width
                i += 1
            result[anchor] = x
        return result

    def can_break(self, before, after):
        a, b = before.text, after.text
        if _continuation(b) or a == "\u200d" or a in _GLUE:
            return False
        if b in _GLUE:
            return b in ("\u00a0", "\u202f") and a in _SPACE
        if a in _SPACE or a == SOFT_HYPHEN or b == "\t":
            return True
        if a == "\t":
            return False  # Wrap the tab together with its following word.
        if self.kinsoku and (a in self.opening or b in self.closing or self.strict_kana and b in _STRICT_KANA):
            return False
        return (not self.whole or _east(a) or _east(b) or a in ("-", "‐", "–", "—")
                or before.picture is not None or after.picture is not None)

    def gap(self, before, after):
        a, b = before.text, after.text
        if _east(a) == _east(b):
            return 0
        asian, other = (a, b) if _east(a) else (b, a)
        if not asian.isalnum() or not other.isalnum():
            return 0
        key = "space_digits" if other.isdigit() else "space_latin"
        return min(before.char["size_pt"], after.char["size_pt"]) / 4 if self.para.get(key, True) else 0

    def tab(self, x, stream, label=False):
        stop = None
        # MS-DOC Copts permits ignoring fDontUseIndentAsNumberingTabStop.
        # Prefer an explicit earlier list tab, then the hanging indent.
        hang = label or self.options["use_indent_tab"]
        if hang and self.left > x + _EPS:
            stop = (self.left, 0, 0)
        for pos, kind, leader in self.para.get("tabs", ()):
            # A soft line break can put a continuation before the list tab.
            if pos <= x + _EPS or kind == 4:
                continue
            if kind == 6 and not (label or self.p.label and self.p.label.follow == "tab"):
                continue
            if stop is None or pos <= stop[0]:
                stop = (pos, kind, leader)
            break
        if stop is None:
            target = (math.floor((x + _EPS) / self.default_tab) + 1) * self.default_tab
            return target - x, 0, 0, None
        target, kind, leader = stop
        if not label and kind in (1, 2, 3):
            length = stream.tab_width(2 * (target - x), kind == 3)
            target -= length / 2 if kind == 1 else length
        return max(0, target - x), leader, kind, stop[0] if kind == 2 else None

    def prefix(self, first):
        x = self.left + (self.first if first else 0)
        if self.in_box:
            x = max(x, 0)
        label = self.p.label if first else None
        if not label:
            return x, []
        width = self.canvas.measure(label.text, label.char)
        x -= {"left": 0, "center": .5, "right": 1}[label.alignment] * width
        run = _Run(x, label.text, label.char)
        x += width
        if label.follow == "tab":
            x += self.tab(x, None, True)[0]
        elif label.follow == "space":
            x += self.canvas.measure(" ", label.char)
        return x, [run]

    def slot(self, glyph, previous, x, stream):
        ch = glyph.text
        if ch == "\t":
            width, leader, kind, right = self.tab(x, stream)
            return _Slot(glyph, width, leader=leader, tab_right=right, aligned_tab=kind in (1, 2, 3))
        if ch == SOFT_HYPHEN:
            return _Slot(glyph, 0)
        width = glyph.advance
        space = self.gap(previous, glyph) if previous is not None else 0
        slot = _Slot(glyph, width, space)
        if ch == " " and self.para["alignment"] == "justify" and previous:
            # Some files store pre-expanded word spaces as explicit tracking.
            # Allow justification to reclaim that expansion, preserving any
            # uniform letter spacing shared with the preceding word.
            shared = max(0, previous.char.get("spacing_pt", 0))
            slot.right_trim = max(0, glyph.char.get("spacing_pt", 0) - shared)
        elif _east(ch):
            slot.width += self.char_space
            kern = glyph.char.get("kerning_pt", 0)
            if (self.kern and 0 < kern <= glyph.char["size_pt"] and previous
                    and ch in self.opening and previous.text in self.closing):
                slot.gap -= min(width, previous.advance) / 2
            elif self.compress:
                if ch in self.closing:
                    slot.right_trim = width / 2
                elif ch in self.opening and previous and previous.text not in _SPACE:
                    slot.left_trim = width / 2
        return slot

    def metrics(self, text, char):
        # Word sizes the line with the parent font box. Superscript and
        # subscript adjust the drawn size and baseline inside that box.
        if char.get("superscript") or char.get("subscript"):
            char = dict(char, superscript=False, subscript=False)
        return self.canvas.metrics(text, char)

    def heights(self, runs, mark=None):
        # A color or underline can split off a blank run. It still draws.
        # A line with only these spaces gets its height from the mark.
        runs = [r for r in runs if r.picture or r.char.get("_form_placeholder")
                or r.text.strip(HEIGHT_NEUTRAL_SPACES)]
        metrics = []
        top = bottom = 0
        for run in runs:
            top = max(top, run.rise)
            bottom = max(bottom, -run.rise)
            if run.picture is not None:
                metrics.append((run.picture.height, 0, run.picture.height))
            elif run.text:
                metrics.append(self.metrics(run.text, run.char))
        if metrics and mark is self.p.mark_char:
            mark = None  # Paragraph and cell delimiters size otherwise empty lines.
        if mark or not metrics:
            metrics.append(self.metrics(" ", mark or self.p.mark_char))
        asc, natural = self.align_fonts(runs, metrics)
        spacing = self.para["line_spacing"]
        rule = spacing["rule"]
        if rule == "exact":
            height = spacing["value"]
            baseline = asc if self.options["exact_line_ascent"] else height * .8
        else:
            height = max(natural, spacing["value"]) if rule == "at_least" else natural
            if self.pitch > 0:
                # Grid cells already supply line leading. A 16 pt font fits
                # in one 18 pt row even when its single spacing is 20 pt.
                em = max((r.picture.height if r.picture else r.char["size_pt"]
                          for r in runs), default=0)
                if mark or not runs:
                    em = max(em, (mark or self.p.mark_char)["size_pt"])
                minimum = max(em, spacing["value"]) if rule == "at_least" else em
                height = math.ceil((minimum - _EPS) / self.pitch) * self.pitch
            baseline = asc + (height - natural) / 2
            if rule == "multiple" and spacing["value"] < 1:
                baseline *= spacing["value"]
        # Relative ADVANCE switches move the rest of one line. Count the
        # resulting extra extent once, even in a double-spaced paragraph.
        offset = 0
        if rule != "exact":
            baseline += top
            offset = top + bottom
        # A page ending on a grid row needs the leading above the text,
        # but not the empty half of the grid spacing below the glyphs.
        occupied = height
        if self.pitch > 0 and rule in ("single", "multiple"):
            occupied = min(height, (height + natural) / 2)
        height = height * (spacing["value"] if rule == "multiple" else 1) + offset
        return max(.05, _twips(height)), _twips(baseline), _twips(occupied + offset)

    def align_fonts(self, runs, metrics):
        """Apply sprmPWAlignFont to type and inline picture boxes."""
        if self.font_align in (0, 1, 3):
            # Top, center or bottom alignment uses the tallest box. The
            # reference baseline is arbitrary once all origins are adjusted.
            position = (0, .5, 0, 1)[self.font_align]
            asc, _, height = max(metrics, key=lambda m: m[2])
            for run, (a, _, h) in zip(runs, metrics):
                run.rise += _twips(asc - a - (height - h) * position)
            return asc, height
        asc = max(item[0] for item in metrics)
        desc = max(item[1] for item in metrics)
        return asc, max(asc + desc, max(item[2] for item in metrics))


def _leader(canvas, runs, x, slot, rise):
    char = slot.glyph.char
    pattern = LEADERS.get(slot.leader)
    if not pattern and char.get("underline", "none") != "none":
        pattern = " "
    if pattern:
        advance = canvas.measure(pattern, char)
        if advance > _EPS:
            count = math.floor(slot.width / advance)
            supported(count <= 8192, "Oversized tab leader")
            if count:
                # Keep one glyph while pagination measures and retries rows.
                runs.append(_Run(x + slot.width - count * advance, pattern, char, rise=rise, repeat=count))


def _place(canvas, slots, x, runs):
    """Coalesce adjacent unadjusted characters so text stays searchable."""
    pos = 0
    rise = 0
    while pos < len(slots):
        slot = slots[pos]
        g = slot.glyph
        x += slot.gap
        pos += 1
        if not g.text:
            rise += g.rise
        elif g.text == "\t":
            _leader(canvas, runs, x, slot, rise)
        elif g.picture is not None:
            runs.append(_Run(x, "", g.char, g.picture, rise))
        elif g.text not in (SOFT_HYPHEN, "\u200b"):
            start = x
            text = [g.text]
            while pos < len(slots) and abs(slot.width - g.advance) < _EPS:
                other = slots[pos]
                ch = other.glyph.text
                if (other.glyph.char != g.char or other.glyph.picture is not None
                        or abs(other.gap) >= _EPS or ch in ("", "\t", SOFT_HYPHEN, "\u200b")):
                    break
                x += slot.width
                slot, g = other, other.glyph
                text.append(ch)
                pos += 1
            char = g.char
            underline = char.get("underline", "none")
            if (pos < len(slots) and slots[pos].gap > _EPS and underline not in ("none", "words")
                    and slots[pos].glyph.char.get("underline") == underline):
                char = dict(char, _underline_width=slots[pos].gap)
            runs.append(_Run(start, "".join(text), char, rise=rise))
        x += slot.width


def _adjust(slots, end, extra, align):
    # A tab fixes everything before it. Expand or compress the remaining text.
    first = next((i + 1 for i in range(end - 1, -1, -1) if slots[i].glyph.text == "\t"), 0)
    body = slots[first:end]
    # Let the final mark occupy its own trailing half-cell before squeezing
    # any earlier punctuation. Its glyph origin does not have to move.
    if extra < -_EPS and body and body[-1].right_trim:
        taken = min(-extra, body[-1].right_trim)
        body[-1].width -= taken
        body[-1].right_trim -= taken
        extra += taken
    if extra < -_EPS:
        for source in ("punctuation", "spacing"):
            room = sum(max(s.gap, 0) if source == "spacing" else s.left_trim + s.right_trim for s in body)
            if room <= 0:
                continue
            fraction = min(-extra / room, 1)
            for slot in body:
                if source == "spacing":
                    slot.gap -= max(slot.gap, 0) * fraction
                else:
                    slot.gap -= slot.left_trim * fraction
                    slot.width -= slot.right_trim * fraction
            extra += room * fraction
            if extra >= -_EPS:
                break
    if extra > _EPS and align in ("justify", "distribute"):
        points = []
        for prev, slot in pairwise(body):
            a, b = prev.glyph.text, slot.glyph.text
            if not a or not b or a == "\u200d" or _continuation(b):
                continue
            if align == "distribute" or a in _SPACE or _east(a) or _east(b):
                points.append(slot)
        if points:
            for slot in points:
                slot.gap += extra / len(points)
            extra = 0
    return extra


def _finish(fmt, x, runs, slots, start, end, reason, mark):
    if reason in _MANUAL and not slots:
        return Line(0, 0, 0, _MANUAL[reason], [], (), start, end, 0,
                    fmt.anchor_x(slots, x, end, False))
    align = fmt.para["alignment"]
    trim = _SPACE
    if align == "right" and reason != "wrap":
        # At a cell end, U+3000 reserves space even after the last word.
        # In a mixed run only blanks after the last U+3000 can hang.
        trim = _CELL_TRIM if fmt.p.cell_end else ()
    last = len(slots)
    while last and slots[last - 1].glyph.text in trim:
        last -= 1
    if not fmt.options["underline_trailing_spaces"]:  # fDntULTrlSpc is independent of alignment.
        for slot in reversed(slots):
            glyph = slot.glyph
            if glyph.text not in _SPACE:
                break
            if glyph.char.get("underline", "none") != "none":
                glyph.char = dict(glyph.char, underline="none")
    right = x + sum(s.gap + s.width for s in slots[:last])
    if last and reason == "wrap" and slots[last - 1].glyph.text == SOFT_HYPHEN:
        g = slots[last - 1].glyph
        if right + g.advance <= fmt.right + _EPS:
            slots[last - 1] = _Slot(Glyph(g.index, "-", g.char, g.advance), g.advance)
            right += g.advance
    if align == "justify" and not (reason == "wrap" or reason in ("\n", "\v") and fmt.options["justify_soft_break"]):
        align = "left"
    remaining = _adjust(slots, last, fmt.right - right, align)
    width = fmt.right - remaining - (runs[0].x if runs else x)
    if fmt.forget_last_tab and align in ("center", "right"):
        tab = next((s for s in reversed(slots) if s.glyph.text == "\t"), None)
        if tab and tab.aligned_tab:
            remaining += tab.width
    shift = max(remaining, 0) * {"center": .5, "right": 1}.get(align, 0)
    for run in runs:
        run.x += shift
    _place(fmt.canvas, slots, x + shift, runs)
    height, baseline, natural = fmt.heights(runs, mark)
    # A note can use either an automatic number or a literal custom mark.
    notes = tuple(fmt.notes[s.glyph.index] for s in slots if s.glyph.index in fmt.notes) if fmt.notes else ()
    anchors = fmt.anchor_x(slots, x + shift, end, reason == "end")
    return Line(height, baseline, width, _MANUAL.get(reason), runs, notes, start, end, natural, anchors)


def break_lines(doc, paragraph, width: float, canvas, *, page_number=1, page_count=1,
                view="final", in_table=False, section=None, raw_start=None) -> list[Line]:
    """Lay out a paragraph or its continuation from a raw scalar offset.

    The column edge is x=0. Page numbers may be a constant or a resolver
    keyed by the raw start of each PAGE field. Paragraph spacing is external.
    """
    if section is None:
        section = doc.sections[bisect_right(doc.section_starts, paragraph.start) - 1]
    fmt = _Paragraph(doc, paragraph, section, width, canvas, in_table)
    start = paragraph.start if raw_start is None else raw_start
    while fmt.anchors and fmt.anchors[0] < start:
        fmt.anchors.popleft()
    stream = _Stream(glyphs(doc, paragraph, canvas, section, page_number, page_count, view,
                            balance=fmt.options["balance_character_spacing"], raw_start=start))
    lines = []
    first = start == paragraph.start
    while True:
        supported(len(lines) < _PARAGRAPH_LINE_LIMIT, "Too many lines in one paragraph")
        x, runs = fmt.prefix(first)
        pos, shrink, tracking, allowed = x, 0, 0, 0
        edge = fmt.right
        slots = []
        previous = None
        mark = None
        while True:
            glyph = stream.pop()
            if glyph is None:
                if (not slots and lines and lines[-1].break_after
                        and not (fmt.split_page_mark and lines[-1].break_after == "page")):
                    return lines
                reason, end, mark = "end", paragraph.end, paragraph.mark_char
                break
            ch = glyph.text
            if ch in BREAKS:
                reason, end, mark = ch, glyph.index + 1, glyph.char
                break
            # Keep the preceding word boundary if the optional hyphen
            # itself would not fit at this position.
            if (previous is not None and fmt.can_break(previous, glyph)
                    and (previous.text != SOFT_HYPHEN or pos + previous.advance <= edge + _EPS)):
                allowed = len(slots)
            slot = fmt.slot(glyph, previous, pos, stream)
            if ch == "\t":
                shrink = tracking = 0
                # A right tab explicitly sets the end of the following
                # text, even if it projects beyond the right indent.
                edge = max(fmt.right, slot.tab_right) if slot.tab_right is not None else fmt.right
            elif ch == " ":
                tracking += slot.right_trim
            shrink += max(slot.gap, 0) + slot.left_trim + slot.right_trim
            next_pos = pos + slot.gap + slot.width
            # Compress the last half-cell into the remaining space. Keep
            # the full reserve for prohibited line-start marks and for the
            # rest of a Latin or numeric word already started on the line.
            half = glyph.char["size_pt"] / 2
            if _east(ch):
                half -= max(slot.gap, 0)
            allowance = min(shrink, tracking + half)
            if allowance < shrink and (ch in fmt.closing or previous
                                       and _word_part(previous.text) and _word_part(ch)):
                allowance = shrink
            overflow = next_pos - allowance > edge + _EPS
            # A full-width mark may hang its trailing half cell, leaving
            # the visible portion of the punctuation inside the text area.
            hang = fmt.hanging and ch in fmt.closing and _east(ch) and next_pos <= edge + half + _EPS
            # The separator after the last word may overhang. With
            # fWrapTrailSpaces, a run of following blanks flows normally.
            blank = ch in _SPACE and not (fmt.options["wrap_trailing_spaces"] and previous and previous.text in _SPACE)
            # A terminal tab, including a leader past the right indent,
            # remains on this line. Further tab stops need a new line.
            if (slots and overflow and not hang and not blank
                    and previous.text != "\u200d" and not _continuation(ch)
                    and (ch != "\t" or stream.next_is_tab())):
                stream.buffer.appendleft(glyph)
                if allowed:
                    stream.buffer.extendleft(s.glyph for s in reversed(slots[allowed:]))
                    del slots[allowed:]
                reason, end = "wrap", stream.buffer[0].index
                break
            supported(len(slots) < _LINE_LIMIT, "Too many characters on one line")
            slots.append(slot)
            pos, previous = next_pos, glyph
        line = _finish(fmt, x, runs, slots, start, end, reason, mark)
        lines.append(line)
        if reason == "end":
            return lines
        if line.height:
            first = False
        start = end
