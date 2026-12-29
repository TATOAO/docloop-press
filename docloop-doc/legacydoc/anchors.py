"""Place paragraph frames and OfficeArt anchors in top-left page coordinates."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace

from . import drawings
from .binary import i16
from .inline import visible_span
from .model import Paragraph
from .tables import LEFT, Placed, RowBox, Stack, paragraph_borders


def projected_shapes(p, view):
    """Keep floating objects whose source anchor survives inline projection."""
    skip = "ins" if view == "original" else "del"
    visible = []
    for shape in p.shapes:
        # PlcfSpa uses raw story positions. A field instruction has no span,
        # and its canonical offset can also point at a visible neighbour.
        i = bisect_right(p.spans, shape.anchor, key=lambda s: s.index) - 1
        if i >= 0:
            span = p.spans[i]
            if shape.anchor < span.index + len(span.text) and visible_span(span, skip):
                visible.append(shape)
    return p.shapes if len(visible) == len(p.shapes) else visible


def _align(origin, extent, size, align, delta, odd):
    if align in (4, 5):  # inside / outside
        align = 1 if odd == (align == 4) else 3
    if align in (1, 2, 3):
        return origin + (extent - size) * (align - 1) / 2
    return origin + delta


def frame_position(props, width, height, column_width, page, y):
    """Position a legacy text frame relative to its containing story."""
    code = props.get(0x261B, b" ")[0]
    xorig = -page.left if code >> 6 == 2 else 0
    span = page.width if code >> 6 == 2 else column_width
    x = i16(props.get(0x8418, bytes(2)))
    dy = i16(props.get(0x8419, bytes(2)))
    x = _align(xorig, span, width, 1 - x // 4 if x in (0, -4, -8, -12, -16) else 0,
               (x - 1) / 20, page.number % 2)
    y = _align(y, page.bottom - page.top, height, -dy // 4 if dy in (-4, -8, -12, -16, -20)
               else 0, (dy - 1) / 20 if dy else 0, page.number % 2)
    return x, y


def position(shape, page, x, y, column_width):
    """Resolve the two independent reference axes of MS-DOC Spa."""
    (a, t, r, b), dx, dy = drawings.reference(shape)
    ax, ay = (shape.flags >> 1) & 3, (shape.flags >> 3) & 3
    ox, w = ((page.left, page.text_width), (0, page.width), (x, column_width), (x, column_width))[ax]
    oy, h = ((page.top, page.bottom - page.top), (0, page.height), (y, b - t), (y, b - t))[ay]
    horizontal, vertical, *_ = drawings.placement(shape)
    px = _align(ox, w, r - a, horizontal, a, page.number % 2)
    py = _align(oy, h, b - t, vertical, t, page.number % 2)
    # Keep column/paragraph-relative textboxes on their anchor page.
    # Absolute page coordinates are allowed to bleed at the page edges.
    if ax == 2 and px + (r - a) > page.width:
        px = max(0, page.width - (r - a))
    if ay == 2 and py + (b - t) > page.height:
        py = max(0, page.height - (b - t))
    return px + dx, py + dy


def _exclusion(shape, left, top):
    wrap = (shape.flags >> 5) & 15
    if wrap != 3 and not drawings.grouped(shape):
        a, b, r, d = shape.rect
        _, _, dl, dt, dr, db = drawings.placement(shape)
        side = (shape.flags >> 9) & 15 if wrap != 1 else -1
        yield left - dl, top - dt, left + r - a + dr, top + d - b + db, side


def wrapping(shapes, page, x, y, width):
    """Return rectangular exclusion regions for the surrounding text."""
    for shape in shapes:
        wrap = (shape.flags >> 5) & 15
        if wrap == 3 or not shape.rect or drawings.grouped(shape) or not drawings.visible(shape):
            continue
        left, top = position(shape, page, x, y, width)
        yield from _exclusion(shape, left, top)


def running_exclusions(page):
    """A header logo can occupy part of the body text area."""
    for placed in page.running:
        for figure in _anchors(placed.item, page, placed.x, placed.y):
            yield from _exclusion(figure.item, figure.x, figure.y)


@dataclass(slots=True)
class ParagraphLine:
    """Decorations use the column edges. Line.draw owns indent and baseline."""
    line: object
    width: float
    shapes: tuple
    edges: tuple
    fill: str | None
    left: float
    right: float
    before: float = 0
    after: float = 0
    anchor_dx: float = 0
    anchor_dy: float = 0
    anchor_width: float = 0

    @property
    def height(self):
        return self.before + self.line.height + self.after

    @property
    def natural_height(self):
        return self.before + self.line.natural_height + self.after

    @property
    def notes(self):
        return self.line.notes

    @property
    def start(self):
        return self.line.start

    @property
    def break_after(self):
        return self.line.break_after

    def draw(self, page, x, y):
        left, right, bottom = x + self.left, x + self.right, y + self.height
        if self.fill:
            page.rect(left, y, right - left, self.height, fill=self.fill)
        if self.edges:
            top, start, end, side = self.edges
            left -= start.space + start.thickness / 2
            right += side.space + side.thickness / 2
            upper = y + top.thickness / 2 if top else y
            lower = y + self.before + self.line.height
            lower = lower + end.space + end.thickness / 2 if end else bottom
            if top:
                top.draw(page, left, upper, right, upper)
            start.draw(page, left, upper, left, lower)
            if end:
                end.draw(page, left, lower, right, lower)
            side.draw(page, right, upper, right, lower)
        with page.background(self.fill):
            self.line.draw(page, x, y + self.before)


def _border_group(p, props, edges):
    left = p.para["indent_left_pt"] + min(0, p.para["indent_first_line_pt"])
    return left, p.para["indent_right_pt"], p.depth, props.get(0x6465), edges[:4]


def _same_group(blocks, index, group):
    if blocks is None or not 0 <= index < len(blocks) or not isinstance(blocks[index], Paragraph):
        return False
    other = blocks[index]
    props = dict(other.props)
    return _border_group(other, props, paragraph_borders(props)) == group


def decorated(p, lines, width, blocks=None, index=0):
    props = dict(p.props)
    fill = p.para.get("shading")
    edges = paragraph_borders(props)
    decorated_edges = any(edge.width for edge in edges)
    if not p.shapes and not fill and not decorated_edges:
        return lines
    result = []
    left = p.para["indent_left_pt"] + min(0, p.para["indent_first_line_pt"])
    right = width - p.para["indent_right_pt"]
    first, last = edges[0], edges[2]
    before = first.space + first.thickness
    after = last.space + last.thickness
    if decorated_edges:
        # Adjacent, identically bounded paragraphs form one frame. The
        # optional Between border belongs to the preceding paragraph.
        group = _border_group(p, props, edges)
        if _same_group(blocks, index - 1, group):
            first, before = None, 0
        if _same_group(blocks, index + 1, group):
            last = edges[4]
            after = last.thickness + 2 * last.space
    start = lines[0].start if lines else p.start
    if start > p.start:
        first, before = None, 0
    shapes = iter(sorted((s for s in p.shapes if s.anchor >= start), key=lambda s: s.anchor))
    current = next(shapes, None)
    for i, line in enumerate(lines):
        found = []
        while current and (i + 1 == len(lines) or current.anchor < line.end):
            if current.rect and drawings.visible(current):
                found.append(current)
            current = next(shapes, None)
        sides = (first if not i else None, edges[1], last if i + 1 == len(lines) else None,
                 edges[3]) if decorated_edges else ()
        result.append(ParagraphLine(line, width, tuple(found), sides, fill, left, right,
                                    before if not i else 0, after if i + 1 == len(lines) else 0))
    return result


def _anchors(item, page, x, y, column=None):
    if isinstance(item, ParagraphLine):
        for shape in item.shapes:
            origin, span = x + item.anchor_dx, item.anchor_width or item.width
            top = y + item.before + item.anchor_dy
            if column and not drawings.layout_in_cell(shape):
                # Outside the cell, paragraph-relative offsets start at
                # the row, independent of padding and vertical alignment.
                origin, span, top = column
            if drawings.character_relative(shape):
                origin = x + item.line.anchor_x.get(shape.anchor, item.anchor_dx)
            px, py = position(shape, page, origin, top, span)
            yield Placed(px, py, shape)
    elif isinstance(item, RowBox):
        column = column or (x, item.column_width, y)
        for cell in item.cells:
            yield from _anchors(cell.content, page, x + cell.x + cell.pads[LEFT], y + cell.offset, column)
    elif isinstance(item, Stack):
        for child in item.items:
            yield from _anchors(child.item, page, x + child.x, y + child.y, column)


def layers(plan, items):
    """Order objects by their drawing order, independent of anchor order."""
    behind, front = [], []
    for item in items:
        for figure in _anchors(item.item, plan, item.x, item.y):
            flags = figure.item.flags
            layer = behind if flags & 0x4000 and (flags >> 5) & 15 == 3 else front
            layer.append(figure)
    for layer in (behind, front):
        layer.sort(key=lambda f: getattr(f.item.art, "z", 0))
    return behind, front


def draw_figure(page, figure, compose, inspect):
    shape, x, y = figure.item, figure.x, figure.y
    drawings.draw_shape(page, shape, x, y)
    if not shape.blocks:
        return
    left, top, right, bottom, align = drawings.textbox(shape)
    blocks = shape.blocks
    if drawings.centered(shape):
        blocks = [replace(p, para={**p.para, "alignment": "center"}) if isinstance(p, Paragraph)
                  else p for p in blocks]
    with drawings.text_frame(page, shape, x, y) as (x, y, w, h):
        content = compose(blocks, max(1, w - left - right), textbox=True)
        if content.height > h and left + right > 0 and drawings.rectangular_textbox(shape):
            # A small difference in fallback font advances can wrap and
            # entirely clip the last word of a label. Relax horizontal insets
            # only if the complete label then fits inside its original frame.
            relaxed = compose(blocks, max(1, w), textbox=True)
            if relaxed.height <= h:
                content, left = relaxed, 0
        dy = max(0, top + (h - top - bottom - content.height) * align / 2)
        inspect(content, dy, (0, h), "textbox")
        content.draw(page, x + left, y + dy)
