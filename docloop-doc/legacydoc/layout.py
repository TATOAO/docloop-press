"""Flow Word paragraphs and rows onto pages, then paint in drawing order.

The input model is immutable during pagination. In particular, a header can
appear on many pages with different PAGE and NUMPAGES field results. Keep
drawing instructions until the logical and physical page numbers are known.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import deque
from dataclasses import dataclass, field, replace
from itertools import takewhile

from . import anchors
from .binary import check, supported, u16
from .lines import break_lines
from .model import Table
from .stories import BODY
from .tables import Placed, RowBox, Stack, fill_rows, make_rows
from .validation import remaining

_EPS = 0.001
_SEPARATOR = 7


def _distance(p, before):
    if p is None:
        return 0
    return max(0, p.para["space_before_pt" if before else "space_after_pt"])


def _gap(previous, current, *, fixed=False):
    after, before = _distance(previous, False), _distance(current, True)
    if previous and current and previous.style_id == current.style_id:
        if previous.para.get("contextual_spacing"):
            after = 0
        if current.para.get("contextual_spacing"):
            before = 0
    if current and not previous and dict(current.props).get(0x245B) == b"\1":
        before = 0
    return before + after if fixed else max(before, after)


def _occupied(line):
    # Multiple spacing advances the following baseline. Its trailing leading
    # needs no room when the next line is on a different page.
    return min(line.height, line.natural_height)


def _row_keeps(table, rows):
    """Keep rows linked by the first cell's paragraph with the next row."""
    heights = {}
    start = 0
    for i, source in enumerate(table.rows):
        first = source.cells[0][0]
        follow = not isinstance(first, Table) and first.para["keep_with_next"]
        if i + 1 < len(rows) and (follow or any(c.vertical and c.joined_below for c in rows[i].cells)):
            continue
        if start < i:
            heights[start] = sum(row.height for row in rows[start:i + 1])
        start = i + 1
    if any(row.keep for row in rows):
        heights[0] = sum(row.height for row in rows)
    return heights


def _field_indexes(item, indexes):
    """Match absolute PAGE field offsets to their final lines, including cells."""
    if isinstance(item, RowBox):
        for cell in item.cells:
            yield from _field_indexes(cell.content, indexes)
    elif isinstance(item, Stack):
        for placed in item.items:
            yield from _field_indexes(placed.item, indexes)
    else:
        line = item.line if isinstance(item, anchors.ParagraphLine) else item
        start = bisect_left(indexes, line.start)
        end = bisect_left(indexes, line.end, lo=start)
        yield from indexes[start:end]


@dataclass(slots=True)
class _Clipping:
    """Bound reports to one per clipping boundary in the final layout."""
    page: int = 0
    counts: dict = field(default_factory=dict)
    first: dict = field(default_factory=dict)

    def inspect(self, item, y, clip, boundary):
        if isinstance(item, Stack):
            for child in item.items:
                self.inspect(child.item, y + child.y, clip, boundary)
        elif isinstance(item, RowBox):
            for cell in item.cells:
                if cell.vertical:
                    # After a quarter turn the line baseline is horizontal
                    # position, not the vertical position under test.
                    continue
                if item.clips(cell):
                    top, bottom = y + item.top, y + item.height - item.bottom
                    bounds = max(clip[0], top), min(clip[1], bottom)
                    self.inspect(cell.content, y + cell.offset, bounds, "cell")
                else:
                    self.inspect(cell.content, y + cell.offset, clip, boundary)
        else:
            if isinstance(item, anchors.ParagraphLine):
                y += item.before
                item = item.line
            # A clipped descender, trailing paragraph margin or blank cell
            # mark is insufficient evidence that a line of text is hidden.
            baseline = y + item.baseline
            if clip[0] - .5 <= baseline <= clip[1] + .5:
                return
            runs = [run for run in item.runs if run.text.strip()]
            if runs and all(not clip[0] - .5 <= baseline - run.rise <= clip[1] + .5 for run in runs):
                self.counts[boundary] = self.counts.get(boundary, 0) + 1
                self.first.setdefault(boundary, (self.page, item.start))

    def report(self, doc, warnings):
        labels = {"cell": "a fixed-height cell", "textbox": "a text box", "page": "the page"}
        for boundary, count in self.counts.items():
            page, raw = self.first[boundary]
            unit = "line" if count == 1 else "lines"
            item = {
                "code": "x-docloop-doc.clipped_content", "count": count,
                "details": {"first_page": page, "boundary": boundary},
                "message": f"Text on {count} {unit} extends outside {labels[boundary]} "
                           f"and may be hidden. Check page {page} first.",
            }
            p = next((p for p in doc.paragraphs() if p.start <= raw <= p.end), None)
            if p:
                item["first_anchor"] = {"story": p.story, "path": p.path, "offset": p.canonical(raw)}
            warnings.append(item)


def _columns(section, left, width):
    count = section["columns"]
    check(1 <= count <= 44, "Invalid column count")
    gaps = section.get("column_gaps_pt", [])
    widths = section.get("column_widths_pt", [])
    spaces = [gaps[i] if i < len(gaps) else section["column_gap_pt"] for i in range(count - 1)]
    total = width - sum(spaces)
    check(total > 0, "Columns leave no horizontal space")
    sizes = [widths[i] if i < len(widths) else 0 for i in range(count)]
    free = sizes.count(0)
    inferred = (total - sum(sizes)) / free if free else 0
    check(not free or inferred > 0, "Incomplete column widths exceed the page")
    result = []
    for i in range(count):
        w = sizes[i] or inferred
        result.append((left, w))
        left += w + (spaces[i] if i < count - 1 else 0)
    return result


@dataclass(slots=True)
class _Page:
    section: dict
    number: int
    width: float
    height: float
    left: float
    text_width: float
    top: float
    bottom: float
    running: list = field(default_factory=list)
    body: list = field(default_factory=list)
    notes: dict = field(default_factory=dict)
    separator: Stack | None = None
    separator_name: str | None = None
    rule: tuple | None = None
    note_height: float = 0
    body_bottom: float = 0
    exclusions: list = field(default_factory=list)

    @property
    def limit(self):
        return self.bottom - self.note_height

    def draw(self, layout):
        target = layout.canvas.page(self.width, self.height)
        alignment = self.section["vertical_alignment"]
        if alignment and self.body:
            extra = max(0, self.limit - max(p.bottom for p in self.body))
            for i, item in enumerate(self.body):
                if alignment == 2:
                    item.y += extra * i / max(1, len(self.body) - 1)
                else:
                    item.y += extra * (0.5 if alignment == 1 else 1)
        items = self.running + self.body
        if self.notes:
            if self.rule:
                dy, length = self.rule
                target.line(self.left, self.limit + dy, self.left + length, self.limit + dy)
            items.append(Placed(self.left, self.limit, self.separator))
            y = self.limit + self.separator.height
            for note in self.notes.values():
                items.append(Placed(self.left, y, note))
                y += note.height
        behind, front = anchors.layers(self, items)
        for layer in (behind, items, front):
            if layer is items:
                fill_rows(target, items)
            for child in layer:
                remaining(layout.deadline)
                if layer is items:
                    layout.clipping.inspect(child.item, child.y, (0, self.height), "page")
                    child.draw(target)
                else:
                    anchors.draw_figure(target, child, layout.compose, layout.clipping.inspect)


class _Layout:
    def __init__(self, doc, canvas, view, deadline, page_count, field_pages=None):
        self.doc, self.canvas = doc, canvas
        self.view, self.deadline = view, deadline
        self.page_count = page_count
        self.field_pages = field_pages or {}
        self.measured = {}
        self.repeating = False
        self.pages = []
        self.section = doc.sections[0]
        self.column = 0
        self.previous = None
        self.endnotes = {}
        self._peek = {}
        self._keeps = {}
        self._notes = {}
        self._visible_shapes = {}
        self._carry = deque()
        self.settings = doc.settings
        # Copts.fDontUseHTMLParagraphAutoSpacing opts out of HTML-style
        # collapsing of adjacent paragraph margins.
        self.fixed_spacing = self.settings["fixed_paragraph_spacing"]

    def _predicted_page(self, raw_index):
        number = self.field_pages.get(raw_index, self.page.number)
        self.measured[raw_index] = number
        return number

    def corrected_pages(self):
        if not self.measured:
            return {}
        indexes = sorted(self.measured)
        actual = {}
        for page in self.pages:
            remaining(self.deadline)
            for placed in page.body:
                for raw_index in _field_indexes(placed.item, indexes):
                    # Repeated table headers are laid out on their target page.
                    actual.setdefault(raw_index, page.number)
        return {raw: number for raw, number in actual.items() if number != self.measured[raw]}

    def _shapes(self, p):
        # Wrap, measure and draw the same objects, including on repeated
        # headers and rebroken lines. Leave the canonical story intact.
        if not p.shapes:
            return p.shapes
        if p.start not in self._visible_shapes:
            self._visible_shapes[p.start] = anchors.projected_shapes(p, self.view)
        return self._visible_shapes[p.start]

    def _lines(self, p, width, *, in_table=False, textbox=False, blocks=None, index=0, raw_start=None):
        remaining(self.deadline)
        section = self.section if not textbox else {**self.section, "grid": 0}
        key = (id(p), width, in_table, textbox, self.page.number if p.fields else None)
        if raw_start is None and key in self._peek:
            return self._peek.pop(key)
        shapes = self._shapes(p)
        if shapes is not p.shapes:
            p = replace(p, shapes=shapes)
        measured = p.fields and p.story == BODY and not textbox and not self.repeating
        lines = break_lines(self.doc, p, width, self.canvas, section=section, view=self.view,
                            page_number=self._predicted_page if measured else self.page.number,
                            page_count=self.page_count, in_table=in_table, raw_start=raw_start)
        return anchors.decorated(p, lines, width, blocks, index)

    def _rows(self, table, width, *, textbox=False):
        def contents(blocks, size):
            return self.compose(blocks, size, in_table=True, textbox=textbox)
        return make_rows(table, width, contents)

    def compose(self, blocks, width, *, in_table=False, textbox=False, running=False):
        """Layout without page breaks, for a cell, text box, note or running story."""
        remaining(self.deadline)
        stack, previous = Stack(), None
        for index, block in enumerate(blocks):
            if isinstance(block, Table):
                stack.height += _gap(previous, None)
                for row in self._rows(block, width, textbox=textbox):
                    stack.items.append(Placed(0, stack.height, row))
                    stack.height += row.height
                previous = None
                continue
            # After a nested table Word still records an empty cell
            # terminator. It contributes no extra paragraph to the cell.
            if (in_table and block.cell_end and index and isinstance(blocks[index - 1], Table)
                    and not (block.text or block.shapes or block.fields)):
                continue
            props = dict(block.props)
            if running and any(k in props for k in (0x8418, 0x8419, 0x841A)):
                size = u16(props.get(0x841A, bytes(2))) / 20
                framed = replace(block, para={**block.para, "alignment": "left"})
                if not size:
                    size = max((line.width for line in self._lines(framed, width)), default=1)
                inner = self.compose([framed], max(1, size + 0.01), textbox=True)
                x, y = anchors.frame_position(props, size, inner.height, width, self.page, stack.height)
                stack.items.append(Placed(x, y, inner))
                continue
            stack.height += _gap(previous, block, fixed=self.fixed_spacing)
            origin = stack.height
            for line in self._lines(block, width, in_table=in_table, textbox=textbox,
                                    blocks=blocks, index=index):
                if isinstance(line, anchors.ParagraphLine):
                    line.anchor_dy = origin - stack.height
                stack.items.append(Placed(0, stack.height, line))
                stack.height += line.height
            previous = block
        if previous and dict(previous.props).get(0x245C) != b"\1":
            stack.height += _gap(previous, None)
        return stack

    def _running(self, kind, first):
        section, page = self.section, self.page
        slot = "default"
        if first and section["different_first_page"]:
            slot = "first"
        elif self.settings["even_and_odd_headers"] and not page.number % 2:
            slot = "even"
        name = section[kind].get(slot)
        if not name:
            return
        blocks = self.doc.stories[name]
        if slot == "first" and len(blocks) == 1 and not isinstance(blocks[0], Table):
            p = blocks[0]
            if not (p.text or p.shapes or p.fields or p.para.get("shading")):
                return
        story = self.compose(blocks, page.text_width, running=True, textbox=True)
        if kind == "headers":
            y = section["header_distance_pt"]
            if section["margin_top_pt"] >= 0:
                page.top = max(page.top, y + story.height)
        else:
            y = page.height - section["footer_distance_pt"] - story.height
            if section["margin_bottom_pt"] >= 0:
                page.bottom = min(page.bottom, y)
        page.running.append(Placed(page.left, y, story))

    def _new_page(self, first=False, blank=False):
        self._sheet(first, blank)
        while self._carry and not blank:
            self._separator(continued=True)
            self._place_notes(self.page.top)
            if self._carry:
                supported(self.page.notes, "A footnote item exceeds the body area")
                self._sheet()

    def _sheet(self, first=False, blank=False):
        remaining(self.deadline)
        supported(len(self.pages) < 1000, "Document exceeds 1000 pages")
        s = self.section
        number = self.pages[-1].number + 1 if self.pages else 1
        if first and s["page_number_start"] is not None:
            number = s["page_number_start"]
        width, height = s["page_width_pt"], s["page_height_pt"]
        left, right = s["margin_left_pt"] + s["gutter_pt"], s["margin_right_pt"]
        if self.settings["mirror_margins"] and not number % 2:
            left, right = right, left
        check(width > left + right and height > 0, "Invalid page dimensions or margins")
        self.page = _Page(s, number, width, height, left, width - left - right,
                          abs(s["margin_top_pt"]), height - abs(s["margin_bottom_pt"]))
        self.pages.append(self.page)
        if not blank:
            self._running("headers", first)
            self._running("footers", first)
            self.page.exclusions.extend(anchors.running_exclusions(self.page))
        supported(self.page.bottom > self.page.top, "No space between header and footer")
        self.columns = _columns(s, left, self.page.text_width)
        self.column_top = self.page.top
        self.column, self.y, self.previous = 0, self.page.top, None
        self.suppress_before = False

    def _advance(self, reason=None):
        if not self._carry and reason != "page" and self.column + 1 < len(self.columns):
            self.column += 1
            self.y, self.previous = self.column_top, None
        else:
            self._new_page()
        self.suppress_before = reason is None or self.settings["suppress_space_after_break"]

    def _section(self, section):
        kind = section["break"]
        if (section["page_width_pt"], section["page_height_pt"]) != (self.page.width, self.page.height):
            kind = max(2, kind)
        if kind in (0, 1):
            if kind:
                if self.column + 1 >= len(self.columns):
                    self.section = section
                    self._new_page(first=True)
                    return
                self._advance("column")
            self.section = section
            left = section["margin_left_pt"] + section["gutter_pt"]
            right = section["margin_right_pt"]
            width = self.page.width - left - right
            if self.settings["mirror_margins"] and not self.page.number % 2:
                left = right
            columns = _columns(section, left, width)
            if not kind and columns != self.columns:
                # A continuous section starts a new set of columns below
                # the preceding text, including the second and later columns.
                self.column = 0
                self.column_top = self.y = max(self.y, self.page.body_bottom)
            self.columns = columns
            self.column = min(self.column, len(self.columns) - 1)
            return
        if kind in (3, 4) and (len(self.pages) + 1) % 2 != kind - 3:
            self._new_page(blank=True)
        self.section = section
        self._new_page(first=True)

    def _separator(self, continued=False):
        """The first two header slots are the normal and continuation separators."""
        page = self.page
        if page.separator is not None:
            return
        name = "word/footnotes.xml#-1" if continued else "word/footnotes.xml#-2"
        blocks = self.doc.stories.get(name)
        if not blocks:
            page.separator = Stack(height=_SEPARATOR)
            page.rule = 3, page.text_width if continued else min(144, page.text_width)
            return
        page.separator_name = name
        page.separator = self.compose(blocks, page.text_width)
        for child in page.separator.items:
            line, y = child.item, child.y
            if isinstance(line, RowBox):
                continue
            if isinstance(line, anchors.ParagraphLine):
                y += line.before
                line = line.line
            text = self.doc.binary.text[line.start:line.end]
            if "\x03" in text or "\x04" in text:
                length = page.text_width if "\x04" in text else min(144, page.text_width)
                page.rule = y + line.baseline * .75, length
                break

    def _note(self, name, previous):
        """Adjacent note stories share a paragraph margin, like body text."""
        blocks = self.doc.stories[name]
        note = self.compose(blocks, self.page.text_width)
        prior = self.doc.stories.get(previous)
        if prior and blocks:
            last = prior[-1]
            first = blocks[0]
            if not isinstance(first, Table) and not isinstance(last, Table):
                overlap = (_distance(last, False) + _distance(first, True)
                           - _gap(last, first, fixed=self.fixed_spacing))
                if overlap and note.items:
                    shift = min(overlap, note.items[0].y)
                    for child in note.items:
                        child.y -= shift
                    note.height -= shift
        return note

    def _new_notes(self, item, pending):
        height = 0
        for name in item.notes:
            if not name.startswith("word/footnotes.xml#") or name in self.page.notes or name in pending:
                continue
            if not self.page.notes and not pending:
                self._separator()
                height += self.page.separator.height
            previous = next(reversed(pending or self.page.notes), self.page.separator_name)
            key = name, previous, self.page.number, self.page.text_width, self.section["index"]
            if key not in self._notes:
                self._notes[key] = self._note(name, previous)
            pending[name] = self._notes[key]
            height += pending[name].height
        return height

    def _place_notes(self, body_bottom):
        """Keep the first note line with its reference when possible."""
        page = self.page
        while self._carry:
            name, note = self._carry[0]
            separator = 0 if page.notes else page.separator.height
            room = page.limit - body_bottom - separator
            if room < 0:
                break
            head, tail = note.split(room)
            if head is None:
                break
            page.notes[name] = head
            page.note_height += separator + head.height
            self._carry.popleft()
            if tail is not None:
                self._carry.appendleft((name, tail))
                break

    def _put(self, item, x):
        pending = {}
        self._new_notes(item, pending)
        extent = item.height if isinstance(item, RowBox) else _occupied(item)
        self.page.body_bottom = max(self.page.body_bottom, self.y + extent)
        if pending:
            self._carry.extend(pending.items())
            self._place_notes(self.page.body_bottom)
        for name in item.notes:
            if name.startswith("word/endnotes.xml#"):
                self.endnotes[name] = None
        self.page.body.append(Placed(x, self.y, item))
        self.y += item.height
        self.suppress_before = False

    def _keep_height(self, blocks, index, p, width):
        """Look ahead across a keep-with-next chain to the next legal break."""
        key = id(p), width
        if key in self._keeps:
            return self._keeps.pop(key)
        steps = []
        for i in range(index + 1, len(blocks)):
            if p.mark == "\f":
                break
            nxt = blocks[i]
            if isinstance(nxt, Table):
                rows = self._rows(nxt, width)
                needed = _row_keeps(nxt, rows).get(0, rows[0].height)
                steps.append((id(p), _gap(p, None) + needed))
                break
            if (nxt.para["page_break_before"]
                    or nxt.mark == "\f" and not (nxt.text or nxt.shapes or nxt.fields)):
                break
            lines = self._lines(nxt, width, blocks=blocks, index=i)
            preview = (id(nxt), width, False, False, self.page.number if nxt.fields else None)
            self._peek[preview] = lines
            count = 2 if nxt.para["widow_control"] else 1
            follow = nxt.para["keep_with_next"]
            if nxt.para["keep_lines_together"] or follow:
                count = len(lines)
            height = _gap(p, nxt, fixed=self.fixed_spacing)
            for k, line in enumerate(lines[:count], 1):
                last = not follow and k == min(len(lines), count)
                height += _occupied(line) if last else line.height
                if line.break_after:
                    follow = False
                    break
            steps.append((id(p), height))
            if not follow:
                break
            p = nxt
        # Cache each suffix once. Re-measuring a long chain separately for
        # each of its paragraphs would take quadratic time.
        total = 0
        for paragraph, height in reversed(steps):
            total += height
            self._keeps[paragraph, width] = total
        return self._keeps.pop(key, 0)

    def _wrap(self, p, x, width, y):
        """Choose a free interval for the first line at the anchor."""
        own = list(anchors.wrapping(self._shapes(p), self.page, x, y, width))
        return *self._interval(p, x, width, y, self.page.exclusions + own), own

    @staticmethod
    def _interval(p, x, width, y, active):
        if not active:
            return x, width, y
        minimum = max(12, p.mark_char.get("size_pt", 10) * 2)
        indent, trailing = p.para["indent_left_pt"], p.para["indent_right_pt"]
        while True:
            left, right = x + indent, x + width - trailing
            for a, top, b, bottom, side in active:
                if bottom <= y or top >= y + minimum / 2 or b <= left or a >= right:
                    continue
                use_left = side == 1 or side != 2 and a - left >= right - b
                free = a - left if use_left else right - b
                if side == -1 or free < minimum:
                    y = bottom
                    break
                if use_left:
                    right = a
                else:
                    left = b
            else:
                return left - indent, max(1, right - left + indent + trailing), y

    def _paragraph(self, blocks, index):
        p = blocks[index]
        # A bare section terminator marks a boundary. Unlike an empty
        # paragraph, it does not create an additional printable line.
        if p.mark == "\f" and not (p.text or p.shapes or p.fields):
            return
        if self._carry:
            self._advance("page")
        fmt = p.para
        if fmt["page_break_before"] and self.page.body:
            self._advance("page")
        x, width = self.columns[self.column]
        gap = 0 if self.suppress_before else _gap(self.previous, p, fixed=self.fixed_spacing)
        if index and self.previous is None and not self.fixed_spacing:
            boundary = blocks[index - 1]
            if not isinstance(boundary, Table) and boundary.mark == "\f":
                # Spacing on the section mark belongs to the old section.
                gap = max(0, gap - _distance(boundary, False))
        leading = max(0, gap - _distance(self.previous, False))
        left, size, top, own = self._wrap(p, x, width, self.y + gap)
        lines = self._lines(p, size, blocks=blocks, index=index)
        if not lines:
            return
        # Delay a keep chain or a paragraph-relative object until it fits on
        # a fresh page. A paragraph taller than a page must still make progress.
        if self.y > self.column_top + _EPS and not any(line.break_after for line in lines):
            need = _occupied(lines[0])
            if fmt["keep_lines_together"] or fmt["keep_with_next"]:
                need = sum(line.height for line in lines)
                if fmt["keep_with_next"]:
                    need += self._keep_height(blocks, index, p, size)
                else:
                    need -= lines[-1].height - _occupied(lines[-1])
            if own:
                need = max(need, max(box[3] - top for box in own))
            if top + need > self.page.limit + _EPS and need <= self.page.limit - self.page.top:
                self._advance()
                x, width = self.columns[self.column]
                gap = 0
                left, size, top, own = self._wrap(p, x, width, self.y)
                lines = self._lines(p, size, blocks=blocks, index=index)
        origin = self.y + gap
        widths = [size] * len(lines)
        start = 0
        while start < len(lines):
            remaining(self.deadline)
            stop, end = start, top
            notes, reserved = {}, 0
            positions = []
            active = self.page.exclusions + own
            while stop < len(lines):
                if stop:
                    left, size, end = self._interval(p, x, width, end, active)
                # A new column, or flowing past a picture, can change
                # the width. Rebreak only the unplaced part. Raw offsets
                # preserve field boundaries and suppress a second label.
                if abs(widths[stop] - size) > _EPS:
                    raw = lines[stop].start
                    lines[stop:] = self._lines(p, size, blocks=blocks, index=index, raw_start=raw)
                    widths[stop:] = [size] * (len(lines) - stop)
                positions.append((left, end))
                line = lines[stop]
                reserved += self._new_notes(line, notes)
                bottom = max(self.page.body_bottom, end + _occupied(line))
                if bottom + reserved > self.page.limit + _EPS:
                    break
                end += line.height
                stop += 1
                if line.break_after:
                    break
            forced = stop > start and lines[stop - 1].break_after
            at_top = self.y <= self.page.top + _EPS
            if not forced and stop < len(lines) and fmt["widow_control"]:
                if stop - start < 2 and not at_top:
                    stop = start
                elif len(lines) - stop == 1:
                    if stop - start >= 3:
                        stop -= 1
                    elif not at_top:
                        stop = start
            if stop == start and at_top and not self.page.notes:
                stop += 1
                forced = lines[start].break_after
            if stop > start:
                self.page.exclusions.extend(own)
                own = []
                for line, (left, y) in zip(lines[start:stop], positions):
                    if isinstance(line, anchors.ParagraphLine):
                        # Wrapping can shift the anchor line. The object
                        # stays at the unwrapped paragraph origin.
                        line.anchor_dx = x - left
                        line.anchor_dy = origin - y
                        line.anchor_width = width
                    self.y = y
                    self._put(line, left)
                start = stop
            if start < len(lines) or forced:
                self._advance(forced or None)
                x, width = self.columns[self.column]
                top = origin = self.y
                if forced and start == 1 and not lines[0].height and not self.suppress_before:
                    # A leading break leaves only the unconsumed portion
                    # of space-before on the new page.
                    top = origin = self.y + leading
                if start == 0:
                    left, size, top, own = self._wrap(p, x, width, top)
        self.previous = None if lines[-1].break_after else p

    def _row_part(self, row, gap, headers=()):
        """Reserve notes only for the rows and cell lines on this page."""
        pending = {}
        room = self.page.limit - self.y - gap
        for header in headers:
            room -= header.height + self._new_notes(header, pending)
        if self._carry or room < 0:
            return None
        part = (row, None) if row.height <= room + _EPS else row.split(room)
        if part and self.doc.notes:
            notes = self._new_notes(part[0], pending)
            if notes and part[0].height + notes > room + _EPS:
                reduced = row.split(room - notes)
                if reduced or headers or self.page.notes or self.y > self.column_top + _EPS:
                    return reduced
                # A long note can continue onto later pages. Preserve the
                # legal row split even if the entire note cannot fit here.
                first = next(iter(pending.values()))
                reserve = self.page.separator.height + (first.items[0].bottom if first.items else 0)
                return row.split(room - reserve) or part
        return part

    def _table(self, table):
        if self._carry:
            self._advance("page")
        x, width = self.columns[self.column]
        rows = self._rows(table, width)
        keeps = _row_keeps(table, rows)
        headers = list(takewhile(lambda row: row.header, rows))
        indexes = sorted(self.measured) if headers else []
        numbered = indexes and any(next(_field_indexes(row, indexes), None) is not None for row in headers)
        head_height = sum(row.height for row in headers)
        gap = _gap(self.previous, None)
        for a, top, b, bottom, _ in self.page.exclusions:
            if (a < x + width and b > x and top < self.y + gap + rows[0].height
                    and bottom > self.y + gap):
                gap = bottom - self.y
        self.previous = None
        if headers and len(headers) < len(rows):
            keeps[0] = max(keeps.get(0, 0), head_height + rows[len(headers)].height)
        for i, row in enumerate(rows):
            need = keeps.get(i, 0)
            defer = (self.y > self.column_top + _EPS and self.y + gap + need > self.page.limit
                     and 0 < need <= self.page.bottom - self.page.top)
            while True:
                remaining(self.deadline)
                fresh = self.y <= self.page.top + _EPS and not self.page.notes
                row = row.in_column(width)
                room = self.page.limit - self.y
                if fresh and not row.exact and row.minimum + row.top + row.bottom > room:
                    # An impossible minimum must not prevent a large row
                    # from splitting at legal line boundaries.
                    row = replace(row.fit_minimum(room), minimum=0)
                part = None if defer else self._row_part(row, gap)
                defer = False
                if part:
                    first, tail = part
                    self.y += gap
                    self._put(first, x)
                    gap = 0
                    if tail is None:
                        break
                    row = tail
                elif fresh:
                    self._put(row, x)
                    gap = 0
                    break
                if self.page.body and (i or part):
                    previous = self.page.body[-1]
                    previous.item = replace(previous.item, last=True)
                self._advance()
                x, width = self.columns[self.column]
                gap = 0
                if numbered and i >= len(headers):
                    self.repeating = True
                    headers = self._rows(replace(table, rows=table.rows[:len(headers)]), width)
                    self.repeating = False
                    head_height = sum(head.height for head in headers)
                if headers and i >= len(headers):
                    adjusted = row.fit_minimum(self.page.limit - self.y - head_height)
                    if self._row_part(adjusted, 0, headers):
                        for head in headers:
                            self._put(head.in_column(width), x)
                        row = adjusted
                        continue
                row = row.at_page_top()

    def run(self):
        self._new_page(first=True)
        blocks = self.doc.stories[BODY]
        for i, block in enumerate(blocks):
            pos = block.rows[0].mark.start if isinstance(block, Table) else block.start
            index = bisect_right(self.doc.section_starts, pos) - 1
            if self.section["index"] != index:
                self._section(self.doc.sections[index])
            if isinstance(block, Table):
                self._table(block)
            else:
                self._paragraph(blocks, i)
        for name in tuple(self.endnotes):
            blocks = self.doc.stories[name]
            for i, block in enumerate(blocks):
                if isinstance(block, Table):
                    self._table(block)
                else:
                    self._paragraph(blocks, i)
        if self._carry:
            self._new_page()
        return len(self.pages)

    def draw(self):
        self.clipping = _Clipping()
        for i, page in enumerate(self.pages, 1):
            remaining(self.deadline)
            self.clipping.page = i
            self.page, self.section = page, page.section
            page.draw(self)
        self.clipping.report(self.doc, self.canvas.warnings)


def paginate(doc, canvas, view="final", deadline=None):
    """Lay out every story needed by the selected view and paint all pages."""
    remaining(deadline)
    needs_count = any(f.code.lstrip().upper().startswith("NUMPAGES")
                      for p in doc.paragraphs() for f in p.fields)
    count, fields = 1, {}
    # Digit changes can alter line breaks, which can alter field values.
    # Retry only when a field would display a different value.
    for _ in range(4):
        layout = _Layout(doc, canvas, view, deadline, count, fields)
        count = layout.run()
        changes = layout.corrected_pages()
        if not changes and (not needs_count or layout.page_count == count):
            break
        fields.update(changes)
    else:
        canvas.warnings.append({"code": "x-docloop-doc.pagination",
                                "message": "Page fields did not stabilize after four layout passes."})
    layout.draw()
    return count
