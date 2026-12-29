"""Join Word anchors with OfficeArt shapes and lay out inline pictures."""

from __future__ import annotations

import struct
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from math import cos, radians, sin

from .binary import check, supported, u16, u32
from .files import DOC_LIMIT
from .officeart import Art, GroupFrame, Reader, signed, warn


@dataclass(slots=True)
class Picture:
    width: float
    height: float
    art: Art
    sha256: str
    edges: tuple

    def draw(self, page, x, y):
        if not _visible(self.art):
            return
        _draw(page, self.art, x, y, self.width, self.height)
        if self.edges:
            top, left, bottom, right = self.edges
            r, b = x + self.width, y + self.height
            top.draw(page, x, y, r, y)
            left.draw(page, x, y, x, b)
            bottom.draw(page, x, b, r, b)
            right.draw(page, r, y, r, b)


class Pictures:
    """Resolve a Data-stream offset only once, even for repeating headers."""

    def __init__(self, binary, warnings):
        self.data = memoryview(binary.data)
        self.reader = Reader(binary, warnings)
        self.cache: dict[int, Picture | None] = {}
        self.total = 0

    def get(self, start):
        if start not in self.cache:
            self.cache[start] = self._read(start)
        return self.cache[start]

    def _read(self, start):
        check(0 <= start <= len(self.data) - 68, "Invalid inline picture offset")
        length = u32(self.data, start)
        check(68 <= length <= len(self.data) - start, "Invalid inline picture extent")
        self.total += length
        supported(self.total <= DOC_LIMIT, "Excessive inline picture data")
        pic = self.data[start:start + length]
        check(u16(pic, 4) == 68, "Invalid PICF header size")
        mm = u16(pic, 6)
        if mm == 0:  # NilPICFAndBinData, handled by the field reader.
            return None
        supported(mm in (100, 102), "Unsupported picture storage type")
        width, height, mx, my = struct.unpack_from("<hhHH", pic, 28)
        # PICMID scale factors are tenths of a percent. Cropping changes the
        # source rectangle within these final dimensions.
        w, h = width * mx / 20000, height * my / 20000
        check(0 < w <= 1584 and 0 < h <= 1584, "Invalid inline picture dimensions")
        check(length > 68, "Missing inline picture")
        # MM_SHAPEFILE carries a length-prefixed file name. Never follow it.
        pos = 68 if mm == 100 else 69 + pic[68]
        art = self.reader.inline(pic[pos:])
        edges = ()
        if any(pic[46:62]):
            from .tables import border
            edges = tuple(border(pic[i:i + 4]) for i in range(46, 62, 4))
        # A delayed BLIP's bytes are outside the PICF and its Data stream.
        fingerprint = sha256(pic)
        fingerprint.update(art.image_hash.encode("ascii"))
        return Picture(w, h, art, fingerprint.hexdigest(), edges)


def inline(doc, char):
    if "object_offset" not in char:
        warn(doc.warnings, "Missing inline picture offset")
        return None
    return doc._pictures.get(char["object_offset"])


def signature(obj):
    if isinstance(obj, Picture):
        return {"type": obj.art.kind, "width_pt": obj.width, "height_pt": obj.height,
                "sha256": obj.sha256}
    if obj is None:
        return {}
    result = obj.geometry()
    result["wrap_side"] = (obj.flags >> 9) & 15
    if obj.art:
        result.update(type=obj.art.kind, sha256=obj.art.fingerprint(), z=obj.art.z)
    return result


def _child_box(parent, child, box):
    """Map child coordinates through the group's *own* origin and scale."""
    x, y, right, bottom = box
    left0, top0, right0, bottom0 = parent.local
    a, b, c, d = child.child
    w, h = right - x, bottom - y
    if parent.swapped:
        w, h = h, w
    sx = w / (right0 - left0) if right0 != left0 else 0
    sy = h / (bottom0 - top0) if bottom0 != top0 else 0
    # Rotate the child's center around the group center, then reflect about
    # the specified axes. Its own orientation is handled separately in paint.
    dx = (a + c - left0 - right0) * sx / 2
    dy = (b + d - top0 - bottom0) * sy / 2
    angle = radians(parent.angle)
    u, v = cos(angle), sin(angle)
    dx, dy = u * dx - v * dy, v * dx + u * dy
    cx = (x + right) / 2 + (-dx if parent.page_flips & 64 else dx)
    cy = (y + bottom) / 2 + (-dy if parent.page_flips & 128 else dy)
    rw, rh = abs((c - a) * sx) / 2, abs((d - b) * sy) / 2
    local_swapped = 45 <= (child.angle - child.parent_angle) % 180 < 135
    if child.swapped != local_swapped:
        rw, rh = rh, rw
    result = (cx - rw, cy - rh, cx + rw, cy + rh)
    supported(all(abs(t) < 10_000_000 for t in result), "Excessive group transform")
    return result


def _join(art, shapes, owner, rect, warnings):
    for child in art.children:
        if not art.local or not child.child:
            warn(warnings, "Missing OfficeArt child coordinates")
            continue
        # A reflection reverses the sense of an inherited rotation.
        mirrored = bool(child.flags & 64) != bool(child.flags & 128)
        child.parent_angle = -art.angle if mirrored else art.angle
        child.parent_flips = art.page_flips
        child.parent_visible = _visible(art)
        child_box = _child_box(art, child, rect)
        item = shapes.get(child.spid)
        if item is not None:
            # A grouped textbox has an FTXBXS but normally no PlcSpa. Give
            # it a concrete anchor so layout can flow its own text blocks.
            if item.anchor < 0:
                item.anchor, item.flags, item.rect = owner.anchor, owner.flags, child_box
            item.art = child
            # Position the group once. Centering the child separately would
            # discard its offset within the group's coordinate system.
            child.frame = GroupFrame(owner.rect, placement(owner), character_relative(owner),
                                     layout_in_cell(owner))
        _join(child, shapes, owner, child_box, warnings)


def attach(binary, shapes, warnings):
    """Attach the drawing tree without dropping unmatched textbox stories."""
    by_id = {s.spid: s for s in shapes}
    if not by_id:
        return
    data = binary.entry(50)
    if data:
        for art in Reader(binary, warnings).floating(data):
            shape = by_id.get(art.spid)
            if shape is not None:
                shape.art = art
                if shape.anchor >= 0:
                    _join(art, by_id, shape, shape.rect, warnings)
    if any(s.art is None for s in by_id.values()):
        warn(warnings, "Missing OfficeArt drawing for a Word shape")
    if any(s.anchor < 0 for s in by_id.values()):
        warn(warnings, "Unplaced textbox retained in the document model")


def _visible(art):
    return (art.parent_visible and not art.flags & 8 and not art.flag(0x3BF, 2)
            and art.flag(0x3BF, 1, True))


def visible(shape):
    return shape.art is None or _visible(shape.art)


def centered(shape):
    return shape.art is not None and shape.art.get(0x87) in (3, 4, 5, 8, 9)


def rectangular_textbox(shape):
    """Rectangles without a separate inscribed text rectangle."""
    art = shape.art
    return art is not None and art.kind in (1, 109, 202) and not art.props.get(0x157)


def grouped(shape):
    return shape.art is not None and bool(shape.art.frame)


def character_relative(shape):
    """A character anchor refines the column origin in Word's two-bit Spa."""
    if grouped(shape):
        return shape.art.frame.character_relative
    # Word also writes zero-based posrelh values corresponding to Spa.bx.
    # A character position (3) has to fall back to a column (2) in Spa.
    return bool(shape.art and (shape.flags >> 1) & 3 == 2 and shape.art.get(0x390) in (3, 4))


def layout_in_cell(shape):
    """Use the table cell's content box for in-cell drawing anchors."""
    if grouped(shape):
        return shape.art.frame.in_cell
    return shape.art is None or shape.art.flag(0x3BF, 0x8000, True)


def reference(shape):
    """Return the anchoring rectangle and an optional child displacement."""
    if not grouped(shape):
        return shape.rect, 0, 0
    box = shape.art.frame.rect
    return box, shape.rect[0] - box[0], shape.rect[1] - box[1]


def _margins(art, start, dx, dy):
    return [signed(art.get(start + i, default) if art else default) / 12700
            for i, default in enumerate((dx, dy, dx, dy))]


def _text_angle(art):
    if art is None:
        return 0
    # MSOTXFL sets the flow direction relative to the shape.
    flow = {1: 90, 2: -90, 3: 90, 5: 90}.get(art.get(0x88), 0)
    return art.angle + flow + 90 * (art.get(0x89) % 4)


@contextmanager
def text_frame(page, shape, x, y):
    """Lay out and clip text in the same coordinate system as its geometry."""
    from .drawing_paths import appearance, oriented
    a, b, r, d = shape.rect
    fill = appearance(shape.art)[0] if shape.art else None
    with oriented(page, _text_angle(shape.art), x, y, r - a, d - b) as box:
        x, y, w, h = box
        with page.clip(x, y, max(0, w), max(0, h)), page.background(fill):
            yield box


def textbox(shape):
    """Return inner left, top, right, bottom in points and vertical alignment."""
    art = shape.art
    lpad, top, rpad, bottom = _margins(art, 0x81, 91440, 45720)
    if art and shape.rect:
        a, b, r, d = shape.rect
        w, h = r - a, d - b
        if 45 <= _text_angle(art) % 180 < 135:
            w, h = h, w
        boxes = art.array(0x157, {16: "<4i"})
        if boxes:
            x0, y0, x1, y1 = art.geometry()
            left, upper, right, lower = boxes[0]
            if x0 <= left < right <= x1 and y0 <= upper < lower <= y1:
                lpad += w * (left - x0) / (x1 - x0)
                rpad += w * (x1 - right) / (x1 - x0)
                top += h * (upper - y0) / (y1 - y0)
                bottom += h * (y1 - lower) / (y1 - y0)
        elif art.kind in (4, 110):
            # The diamond's text rectangle joins the four edge midpoints.
            lpad, top, rpad, bottom = lpad + w / 4, top + h / 4, rpad + w / 4, bottom + h / 4
        elif art.kind in (3, 120):
            # Inscribe inside the ellipse remaining after margins and stroke.
            stroke = art.get(0x1CB, 9525) / 12700 if art.flag(0x1FF, 8, True) else 0
            x = max(0, w - lpad - rpad)
            y = max(0, h - top - bottom)
            dx = (x - max(0, x - stroke) * 2 ** -0.5) / 2
            dy = (y - max(0, y - stroke) * 2 ** -0.5) / 2
            lpad, top, rpad, bottom = lpad + dx, top + dy, rpad + dx, bottom + dy
    anchor = art.get(0x87) if art else 0
    align = anchor % 3 if anchor < 6 else 2 if anchor in (7, 9) else 0
    return lpad, top, rpad, bottom, align


def placement(shape):
    """Return horizontal/vertical alignment and four wrap distances in pt."""
    art = shape.art
    if grouped(shape):
        return art.frame.placement
    return (art.get(0x38F) if art else 0, art.get(0x391) if art else 0,
            *_margins(art, 0x384, 114300, 0))


def draw_shape(page, shape, x, y):
    """Paint geometry at the positioned top left. Layout owns textbox text."""
    if shape.art and shape.rect:
        a, b, r, d = shape.rect
        _draw(page, shape.art, x, y, r - a, d - b)


def _draw(page, art, x, y, w, h):
    if not _visible(art):
        return
    if art.flags & 1:
        for child in art.children:
            if child.frame or not child.child or not art.local:
                continue
            a, b, r, d = _child_box(art, child, (x, y, x + w, y + h))
            _draw(page, child, a, b, r - a, d - b)
        return
    from .drawing_paths import paint
    paint(page, art, x, y, w, h)
