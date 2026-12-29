"""Resolve Word table properties and lay out cells in independently sized rows.

In a modern .doc the row mark often has no TDefTable at all. Its replacement
is a small program of cell insertions, deletions, column widths and formatting
changes in the Data stream (MS-DOC 2.4.3, 2.6.3). The resulting grid need not
be rectangular. All coordinates after property resolution are in points.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field, replace
from itertools import pairwise

from .binary import check, i16, u16
from .properties import _COLOR, shading

# MS-DOC Grfbrc, TC80 and CSSA use top, left, bottom, right in this order.
TOP, LEFT, BOTTOM, RIGHT = range(4)
_SHADES = {0xD612: 0, 0xD616: 22, 0xD60C: 44, 0xD670: 0, 0xD671: 22, 0xD672: 44}


def _indexed(index, default):
    return _COLOR[index] if 0 < index < len(_COLOR) else default


def _rgb(data, default):
    return data[:3].hex().upper() if data[3] != 255 else default


@dataclass(frozen=True, slots=True)
class Border:
    width: float = 0
    color: str = "000000"
    kind: int = 0
    space: float = 0

    @property
    def thickness(self):
        return self.width * {3: 3, 10: 5}.get(self.kind, 1)

    def draw(self, page, x1, y1, x2, y2):
        if not self.width:
            return
        offsets = {3: (-1, 1), 10: (-2, 0, 2)}.get(self.kind, (0,))
        for n in offsets:
            dx, dy = (0, self.width * n) if y1 == y2 else (self.width * n, 0)
            page.line(x1 + dx, y1 + dy, x2 + dx, y2 + dy, self.width, self.color)


_EMPTY = Border()


def border(data):
    """Decode a Brc or Brc80. A nil border suppresses the table default."""
    if len(data) == 8:
        color = _rgb(data, "000000")
        width, kind, space = data[4:7]
    elif len(data) == 4:
        width, kind, index, space = data
        color = _indexed(index, "000000")
    else:
        return _EMPTY
    if kind in (0, 255):
        return _EMPTY
    return Border(max(width, 2) / 8, color, kind, space & 31)


def paragraph_borders(props):
    """Effective Brc or Brc80 records, in top, left, bottom, right, between order."""
    return tuple(border(props.get(0xC64E + n, props.get(0x6424 + n, b""))) for n in range(5))


@dataclass(slots=True)
class Placed:
    x: float
    y: float
    item: object

    @property
    def bottom(self):
        return self.y + self.item.height

    def draw(self, page, x=0, y=0):
        self.item.draw(page, x + self.x, y + self.y)


def fill_rows(page, items, x=0, y=0):
    """Lay down cell fills before either neighbor draws its shared border."""
    for placed in items:
        if isinstance(placed.item, RowBox):
            placed.item.fill(page, x + placed.x, y + placed.y)


@dataclass(slots=True)
class Stack:
    """An unpaginated sequence of items in a cell, running story or text box."""
    items: list[Placed] = field(default_factory=list)
    height: float = 0

    def draw(self, page, x, y):
        fill_rows(page, self.items, x, y)
        for child in self.items:
            child.draw(page, x, y)

    def split(self, room):
        """Split a note at a whole line or row, preserving interior gaps."""
        if self.height <= room + 0.001:
            return self, None
        for i, child in enumerate(self.items):
            if child.bottom > room + 0.001:
                if not i:
                    return None, self
                head = Stack(self.items[:i], self.items[i - 1].bottom)
                tail = Stack([replace(c, y=c.y - child.y) for c in self.items[i:]], self.height - child.y)
                return head, tail
        # Discard only trailing whitespace that crosses a page boundary.
        return Stack(self.items, max(0, room)), None


@dataclass(slots=True)
class Cell:
    width: float
    x: float = 0
    align: int = 0
    hmerge: int = 0
    vmerge: int = 0
    flow: int = 0
    span_height: float = 0
    hide_mark: bool = False
    fill: str | None = None
    pads: list = field(default_factory=lambda: [None] * 4)
    edges: list = field(default_factory=lambda: [None] * 4)
    content: Stack = field(default_factory=Stack)
    offset: float = 0
    joined_above: bool = False
    joined_below: bool = False

    @property
    def vertical(self):
        return self.flow in (1, 3, 5)

    @property
    def needed(self):
        extent = self.span_height if self.vertical else self.content.height
        return extent + self.pads[TOP] + self.pads[BOTTOM]

    def draw_vertical(self, page, left, top):
        if not self.content.items:
            return
        from .drawing_paths import oriented
        angle = -90 if self.flow == 3 else 90
        width = max(0, self.width - self.pads[LEFT] - self.pads[RIGHT])
        with oriented(page, angle, left, top, width, self.span_height) as (x, y, _, space):
            # Rotated alignment uses the span from the first to the last
            # line, excluding their outer paragraph spacing.
            extent = self.content.items[-1].bottom - self.content.items[0].y
            offset = max(0, space - extent) * min(self.align, 2) / 2
            self.content.draw(page, x, y + offset)


def _definition(data):
    check(data and data[0] <= 63 and len(data) >= 3 + 2 * data[0], "Invalid table grid")
    edges = struct.unpack_from(f"<{data[0] + 1}h", data, 1)
    cells = []
    offset = 3 + 2 * data[0]
    for left, right in pairwise(edges):
        check(right >= left, "Reversed column boundaries")
        cell = Cell((right - left) / 20)
        tc = data[offset:offset + 20]
        if len(tc) == 20:
            flags = u16(tc)
            cell.hmerge, cell.vmerge = flags & 3, (flags >> 5) & 3
            cell.flow = (flags >> 2) & 7
            cell.align, cell.hide_mark = (flags >> 7) & 3, bool(flags & 0x4000)
            for j in range(4):
                raw = tc[4 + 4 * j:8 + 4 * j]
                if raw != bytes(4):
                    cell.edges[j] = border(raw)
        cells.append(cell)
        offset += 20
    return edges[0] / 20, cells


def _sides(values, mask, value):
    for j in range(4):
        if mask & (1 << j):
            values[j] = value


def _indent(raw, width):
    if not raw or len(raw) != 3:
        return 0
    value = u16(raw, 1)
    return value / 20 if raw[0] == 3 else width * value / 5000 if raw[0] == 2 else 0


def _grid(row, width, first, last):
    """Apply row SPRMs in source order, including repeated cell ranges."""
    cells, left, defaults, fill = [], 0, [_EMPTY] * 6, None
    props = dict(row.props)
    gap = i16(props.get(0x9602, bytes(2))) / 20
    pads = [0, gap, 0, gap]
    for code, raw in row.props:
        if code == 0xD608:
            left, cells = _definition(raw)
        elif code == 0x7621:
            start, count, size = struct.unpack("<BBH", raw)
            check(start <= len(cells) and 0 < count <= 63 - len(cells), "Invalid cell insertion")
            cells[start:start] = [Cell(size / 20) for _ in range(count)]
        elif code == 0x5622:
            del cells[raw[0]:raw[1]]
        elif code in (0xD605, 0xD613):
            n = 8 if code == 0xD613 else 4
            if len(raw) == 6 * n:
                defaults = [border(raw[i:i + n]) for i in range(0, len(raw), n)]
        elif code in (0xD634, 0xD63E, 0xD632) and len(raw) == 6:
            size = u16(raw, 4) / 20 if raw[3] else 0
            if code == 0xD632:
                for cell in cells[raw[0]:raw[1]]:
                    _sides(cell.pads, raw[2], size)
            else:
                _sides(pads, raw[2], size)
        elif code in _SHADES or code == 0xD609:
            n = 2 if code == 0xD609 else 10
            start = _SHADES.get(code, 0)
            for i, cell in enumerate(cells[start:start + len(raw) // n]):
                cell.fill = shading(raw[i * n:(i + 1) * n])
        elif code in (0xD660, 0xD687):
            fill = shading(raw)
        elif code == 0xD62B and len(raw) == 2 and raw[0] < len(cells):
            cells[raw[0]].vmerge = raw[1]
        elif code in (0x7623, 0x7629, 0x5624, 0x5625, 0xD62C, 0xD620, 0xD62F, 0xD62D, 0xD62E, 0xD642):
            check(len(raw) >= (2 if code in (0x5624, 0x5625) else 3), "Invalid cell range")
            for i, cell in enumerate(cells[raw[0]:raw[1]]):
                if code == 0x7623:
                    cell.width = u16(raw, 2) / 20
                elif code == 0x7629:
                    cell.flow = u16(raw, 2)
                elif code in (0x5624, 0x5625):
                    cell.hmerge = 0 if code == 0x5625 else (1 if i else 3)
                elif code == 0xD62C:
                    cell.align = raw[2]
                elif code in (0xD620, 0xD62F):
                    _sides(cell.edges, raw[2], border(raw[3:]))
                elif code == 0xD642:
                    cell.hide_mark = bool(raw[2])
                elif code == 0xD62D or i % 2 == 0:
                    cell.fill = shading(raw[2:])
    check(len(cells) == len(row.cells) and cells, "Table cell count disagrees with row grid")
    if 0x9601 in props:
        left = i16(props[0x9601]) / 20 - gap
    align = u16(props.get(0x548A, props.get(0x5400, bytes(2))))
    if width is not None and align in (1, 2):
        before = _indent(props.get(0xF617), width)
        after = _indent(props.get(0xF618), width)
        left = before + (width - before - after - sum(c.width for c in cells)) * align / 2
    for i, cell in enumerate(cells):
        cell.x = left
        left += cell.width
        cell.fill = cell.fill or fill
        fallback = (TOP if first else 4, LEFT if i == 0 else 5,
                    BOTTOM if last else 4, RIGHT if i == len(cells) - 1 else 5)
        for j in range(4):
            if cell.pads[j] is None:
                cell.pads[j] = pads[j]
            if cell.edges[j] is None:
                cell.edges[j] = defaults[fallback[j]]
    return cells


def row_geometry(row, *, first=True, last=True):
    """Resolve source cells for inspection before column or page alignment.

    Positions are offsets from the leading margin. Widths and border or
    padding arrays are in source cell order, including merged continuations.
    """
    props = dict(row.props)
    height = i16(props.get(0x9407, bytes(2))) / 20
    align = u16(props.get(0x548A, props.get(0x5400, bytes(2))))
    merged = (None, "continue", "start", "start")
    return {
        "height_pt": abs(height),
        "height_rule": "exact" if height < 0 else "at_least" if height > 0 else "auto",
        "alignment": ("left", "center", "right")[align if align < 3 else 0],
        "header": bool(props.get(0x3404, b"\0")[0]),
        "cant_split": bool(props.get(0x3466, props.get(0x3403, b"\0"))[0]),
        "cells": [{
            "left_pt": round(c.x, 2), "width_pt": c.width,
            "vertical_alignment": ("top", "center", "bottom")[min(c.align, 2)],
            **({"text_flow": c.flow} if c.flow else {}),
            "horizontal_merge": merged[c.hmerge],
            "vertical_merge": merged[c.vmerge & 3],
            "padding_pt": c.pads,
            "borders": [{"kind": edge.kind, "width_pt": edge.width, "color": edge.color}
                        for edge in c.edges],
            "fill": c.fill,
        } for c in _grid(row, None, first, last)],
    }


def _logical(cells):
    logical = []
    for i, cell in enumerate(cells):
        if cell.hmerge == 1 and logical and logical[-1][1].hmerge >= 2:
            parent = logical[-1][1]
            parent.width += cell.width
            parent.edges[RIGHT] = cell.edges[RIGHT]
        else:
            logical.append((i, cell))
    return logical


@dataclass(slots=True)
class RowBox:
    cells: list[Cell]
    height: float
    minimum: float
    exact: bool
    cant_split: bool
    header: bool
    keep: bool
    column_width: float
    alignment: int = 0
    top: float = 0
    bottom: float = 0
    first: bool = False
    last: bool = False

    @property
    def notes(self):
        return tuple(note for cell in self.cells for child in cell.content.items
                     for note in getattr(child.item, "notes", ()))

    def at_page_top(self):
        """The previous row's border stays on the previous page."""
        if self.first:
            return self
        if self.exact:
            return replace(self, first=True)
        edge = max(c.edges[TOP].thickness for c in self.cells)
        delta = edge - self.top
        return replace(self, top=edge, first=True, height=self.height + delta,
                       cells=[replace(c, offset=c.offset + delta) for c in self.cells])

    def in_column(self, width):
        """A centered or right-aligned row follows its current column."""
        if self.column_width == width:
            return self
        delta = (width - self.column_width) * self.alignment / 2 if self.alignment in (1, 2) else 0
        return replace(self, column_width=width, cells=[replace(c, x=c.x + delta) for c in self.cells])

    def fit_minimum(self, room):
        """On a fresh page reduce excess minimum height before losing headers."""
        if self.exact or not self.minimum or self.height <= room:
            return self
        if any(c.vmerge or c.vertical for c in self.cells):
            return self
        room = max(room, max(c.needed for c in self.cells) + self.top + self.bottom)
        delta = self.height - room
        cells = [replace(c, offset=c.offset - delta * min(c.align, 2) / 2) for c in self.cells]
        return replace(self, cells=cells, height=room, minimum=0)

    def split(self, room):
        """Divide a growing row at whole lines, independently in each cell."""
        if (self.exact or self.cant_split or self.minimum + self.top + self.bottom > room
                or any(c.vertical for c in self.cells)):
            return None
        before, cuts = [], []
        used = 0
        for cell in self.cells:
            children = cell.content.items
            count = 0
            for child in children:
                end = cell.offset + child.bottom
                if end + cell.pads[BOTTOM] + self.bottom > room + 0.001:
                    break
                used = max(used, end + cell.pads[BOTTOM])
                count += 1
            if not count and children and cell.offset + children[0].y <= self.top + cell.pads[TOP]:
                return None
            head_height = children[count - 1].bottom if count else 0
            before.append(replace(cell, content=Stack(children[:count], head_height)))
            cuts.append(count)
        if not used:
            return None
        after, remaining = [], 0
        for cell, cut in zip(self.cells, cuts, strict=True):
            tail = cell.content.items[cut:]
            if not tail:
                after.append(replace(cell, content=Stack(), offset=0))
                continue
            # Keep a centered/bottom-aligned cell's remaining blank space,
            # even when its first line falls entirely in a later fragment.
            offset = self.top + max(cell.pads[TOP] - tail[0].y, cell.offset - used)
            height = max(cell.content.height, tail[-1].bottom)
            remaining = max(remaining, offset + height + cell.pads[BOTTOM])
            after.append(replace(cell, content=Stack(tail, height), offset=offset))
        if not remaining:
            return None
        return (replace(self, cells=before, height=used + self.bottom),
                replace(self, cells=after, height=remaining + self.bottom, minimum=0))

    def clips(self, cell):
        return self.exact and not cell.vertical and cell.needed > self.height - self.top - self.bottom

    def _limits(self, y):
        return y + (self.top / 2 if self.first else 0), y + self.height - (self.bottom / 2 if self.last else 0)

    def fill(self, page, x, y):
        start, end = self._limits(y)
        for cell in self.cells:
            if cell.fill and cell.width and self.height:
                page.rect(x + cell.x, start, cell.width, end - start, fill=cell.fill)

    def draw(self, page, x, y):
        start, end = self._limits(y)
        for cell in self.cells:
            left = x + cell.x
            right = left + cell.width
            top_edge, left_edge, bottom_edge, right_edge = cell.edges
            # Merged cells suppress internal borders, except where a
            # page break turns an internal edge into a page boundary.
            if self.first or not cell.joined_above:
                top_edge.draw(page, left, start, right, start)
            left_edge.draw(page, left, start, left, end)
            if self.last or not cell.joined_below:
                bottom_edge.draw(page, left, end, right, end)
            right_edge.draw(page, right, start, right, end)
            if not cell.width or not self.height:
                continue
            tx = left + cell.pads[LEFT]
            with page.background(cell.fill):
                if cell.vertical:
                    cell.draw_vertical(page, tx, y + cell.offset)
                elif self.clips(cell):
                    with page.clip(left, y + self.top, cell.width, self.height - self.top - self.bottom):
                        cell.content.draw(page, tx, y + cell.offset)
                else:
                    cell.content.draw(page, tx, y + cell.offset)


def _grow(group, needed):
    """A vertically merged cell owns the combined extent, never extra rows."""
    total = sum(box.height for box, _ in group)
    if total < needed:
        for box, _ in reversed(group):
            if not box.exact:
                box.height += needed - total
                break


def _distribute(group, compose, blocks):
    first, last = group[0][0], group[-1][0]
    total = sum(row.height for row, _ in group) - first.top - last.bottom
    source = group[0][1]
    if source.vertical:
        # A rotated block occupies the whole merged height. Its lines are
        # measured along the vertical axis and turned only when painting.
        source.offset = first.top + source.pads[TOP]
        source.span_height = max(1, total - source.pads[TOP] - source.pads[BOTTOM])
        if blocks:
            source.content = compose(blocks, source.span_height)
        for i, (_, cell) in enumerate(group):
            cell.fill = source.fill
            cell.joined_above = i > 0
            cell.joined_below = i + 1 < len(group)
        return
    offset = first.top + source.pads[TOP] + max(total - source.needed, 0) * min(source.align, 2) / 2
    if len(group) == 1:
        source.offset = offset
        return
    # Place each item on its row of origin, so it is emitted once even
    # when a page break falls inside the merged region.
    children = source.content.items
    start = 0
    for i, (box, cell) in enumerate(group):
        stop = start
        while stop < len(children):
            if i + 1 < len(group) and offset + children[stop].y >= box.height:
                break
            stop += 1
        cell.content = Stack(children[start:stop])
        cell.offset = offset
        cell.fill = source.fill
        cell.joined_above = i > 0
        cell.joined_below = i + 1 < len(group)
        offset -= box.height
        start = stop


def _boundaries(rows):
    """Adjacent rows share one border. An exact height never grows."""
    for i, row in enumerate(rows):
        row.first, row.last = i == 0, i + 1 == len(rows)
        row.top = max(c.edges[TOP].thickness for c in row.cells)
        row.bottom = max(c.edges[BOTTOM].thickness for c in row.cells)
        if i:
            upper = rows[i - 1]
            upper.bottom = row.top = max(upper.bottom, row.top) / 2
    for row in rows:
        if row.exact:
            row.top = min(row.top, row.height / 2)
            row.bottom = min(row.bottom, row.height / 2)
        else:
            row.height += row.top + row.bottom


def make_rows(table, width, compose):
    """Lay out cell contents at resolved widths, then solve row heights."""
    rows, groups, active = [], [], {}
    for n, row in enumerate(table.rows):
        grid = _logical(_grid(row, width, n == 0, n == len(table.rows) - 1))
        # The row has one interior top and bottom. Word applies the
        # largest vertical margin on each side to every cell in that row.
        for side in (TOP, BOTTOM):
            margin = max(cell.pads[side] for _, cell in grid)
            for _, cell in grid:
                cell.pads[side] = margin
        props = dict(row.props)
        height = i16(props.get(0x9407, bytes(2))) / 20
        box = RowBox([cell for _, cell in grid], abs(height), abs(height), height < 0,
                     bool(props.get(0x3466, props.get(0x3403, b"\0"))[0]),
                     bool(props.get(0x3404, b"\0")[0]), bool(props.get(0x3619, b"\0")[0]), width,
                     u16(props.get(0x548A, props.get(0x5400, bytes(2)))))
        rows.append(box)
        following = {}
        for i, cell in grid:
            key = (round(cell.x * 20), round(cell.width * 20))
            if cell.vmerge == 1 and key in active:
                following[key] = active[key]
                following[key].append((box, cell))
                continue
            vertical = None
            if not cell.hide_mark or any(getattr(p, "text", True) for p in row.cells[i]):
                if cell.vertical:
                    vertical = row.cells[i]
                else:
                    content_width = max(1, cell.width - cell.pads[LEFT] - cell.pads[RIGHT])
                    cell.content = compose(row.cells[i], content_width)
            group = [(box, cell)]
            groups.append((group, vertical))
            if cell.vmerge == 3:
                following[key] = group
            elif not box.exact and not cell.vertical:
                box.height = max(box.height, cell.needed)
        active = following
    for group, blocks in groups:
        source = group[0][1]
        if source.vmerge == 3 and not source.vertical:
            _grow(group, source.needed)
        if blocks and any(not row.minimum for row, _ in group) and all(hasattr(p, "para") for p in blocks):
            preview = compose(blocks, width)
            indent = max(p.para["indent_left_pt"] + p.para["indent_right_pt"] for p in blocks)
            length = max((getattr(child.item, "line", child.item).width for child in preview.items), default=0)
            _grow(group, max(1, indent + length) + source.pads[TOP] + source.pads[BOTTOM])
    _boundaries(rows)
    for group, blocks in groups:
        _distribute(group, compose, blocks)
    return rows
