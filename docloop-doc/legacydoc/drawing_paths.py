"""OfficeArt vector primitives in point coordinates, with a top-left origin."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, nullcontext
from math import hypot

from .officeart import signed, warn

# MS-ODRAW 2.4.15, lengths as multiples of the line width.
_DASH = {
    1: (3, 1), 2: (1, 1), 3: (3, 1, 1, 1), 4: (3, 1, 1, 1, 1, 1),
    5: (1, 3), 6: (4, 3), 7: (8, 3), 8: (4, 3, 1, 3), 9: (8, 3, 1, 3),
    10: (8, 3, 1, 3, 1, 3),
}
_DIAMOND = ((.5, 0), (1, .5), (.5, 1), (0, .5))
_HEXAGON = ((.25, 0), (.75, 0), (1, .5), (.75, 1), (.25, 1), (0, .5))
_PARALLELOGRAM = ((.2, 0), (1, 0), (.8, 1), (0, 1))
_POLYGONS = {
    4: _DIAMOND,
    5: ((.5, 0), (1, 1), (0, 1)),
    6: ((0, 0), (1, 1), (0, 1)),
    7: _PARALLELOGRAM,
    8: ((0, 0), (1, 0), (.8, 1), (.2, 1)),
    9: _HEXAGON,
    10: ((.3, 0), (.7, 0), (1, .3), (1, .7), (.7, 1), (.3, 1), (0, .7), (0, .3)),
    13: ((0, .25), (.7, .25), (.7, 0), (1, .5), (.7, 1), (.7, .75), (0, .75)),
    15: ((0, 0), (.75, 0), (1, .5), (.75, 1), (0, 1)),
    110: _DIAMOND, 111: _PARALLELOGRAM, 117: _HEXAGON,
    118: ((0, .25), (1, 0), (1, 1), (0, 1)),
    119: ((0, 0), (1, 0), (.8, 1), (.2, 1)),
    121: ((.25, 0), (1, 0), (1, 1), (0, 1), (0, .25)),
    127: ((.5, 0), (1, 1), (0, 1)),
    128: ((0, 0), (1, 0), (.5, 1)),
    177: ((0, 0), (1, 0), (1, .75), (.5, 1), (0, .75)),
}


def _color(value, default):
    # OfficeArtCOLORREF stores RGB in low-to-high byte order. There is no
    # desktop palette in batch rendering, so use stable light-paper colors.
    if value >> 24 == 255:
        return default
    if value & 0x10000000:
        return {1: "000000", 5: "FFFFFF", 8: "000000", 17: "FFFFFF"}.get(value & 255, default)
    if value & 0x09000000:
        return {0: "FFFFFF", 1: "000000", 2: "808080", 4: "FFFFFF"}.get(value & 255, default)
    return value.to_bytes(4, "little")[:3].hex().upper()


def appearance(art):
    """Resolve the fill, line color and line width shared by geometry and text."""
    fill = stroke = None
    picture = art.kind == 75
    if (art.flag(0x1BF, 16, not picture) and art.flag(0x17F, 1, True)
            and art.get(0x182, 65536)):
        fill = _color(art.get(0x181, 0xFFFFFF), "FFFFFF")
    if (art.flag(0x1FF, 8, not picture) and art.flag(0x17F, 8, True)
            and art.get(0x1C1, 65536)):
        stroke = _color(art.get(0x1C0), "000000")
    width = max(0, min(1584, signed(art.get(0x1CB, 9525)) / 12700))
    return fill, stroke, width


def _points(art, x, y, w, h, normalized):
    flip_x, flip_y = art.flips
    if flip_x:
        x, w = x + w, -w
    if flip_y:
        y, h = y + h, -h
    return [(x + w * u, y + h * v) for u, v in normalized]


def _polyline(points):
    return [("M", *points[0]), *(("L", *p) for p in points[1:])]


def _round_rect(x, y, w, h, radius):
    # Cubic approximation to a quarter circle, tangent to both edges.
    k = radius * (1 - .55228475)
    r, b = x + w, y + h
    return [
        ("M", x + radius, y), ("L", r - radius, y),
        ("C", r - k, y, r, y + k, r, y + radius), ("L", r, b - radius),
        ("C", r, b - k, r - k, b, r - radius, b), ("L", x + radius, b),
        ("C", x + k, b, x, b - k, x, b - radius), ("L", x, y + radius),
        ("C", x, y + k, x + k, y, x + radius, y), ("Z",),
    ]


def _custom(art, x, y, w, h, fill, stroke):
    """Translate pVertices and pSegmentInfo to independent paths (MS-ODRAW 2.3.6)."""
    vertices = art.array(0x145, {4: "<hh", 8: "<ii"})
    if not vertices:
        return []
    left, top, right, bottom = art.geometry()
    if right == left or bottom == top:
        return []
    # 0x80000000..0x8000007F are guide references, not literal positions.
    if any(-2147483648 <= v <= -2147483521 for p in vertices for v in p):
        return []
    points = _points(art, x, y, w, h, (((a - left) / (right - left), (b - top) / (bottom - top))
                                       for a, b in vertices))
    segments = art.array(0x146, {2: "<H"})
    if not segments:
        mode = art.get(0x144, 1)
        if mode > 3:
            return []
        size = 3 if mode >= 2 else 1
        if (len(points) - 1) % size:
            return []
        steps = [(2, 0), (mode >> 1, (len(points) - 1) // size)]
        if mode & 1:
            steps.append((3, 1))
    else:
        steps = [(s >> 13, s & 8191) for s, in segments]
    paths, path, index = [], [], 0
    face, edge = fill, stroke
    for opcode, n in [*steps, (4, 0)]:
        if opcode == 2:  # MoveTo consumes one point even when n is zero.
            if index >= len(points):
                return []
            path.append(("M", *points[index]))
            index += 1
        elif opcode in (0, 1):
            size = 3 if opcode else 1
            if not path or index + n * size > len(points):
                return []
            for _ in range(n):
                if opcode:
                    path.append(("C", *points[index], *points[index + 1], *points[index + 2]))
                else:
                    path.append(("L", *points[index]))
                index += size
        elif opcode == 3 and path:
            path.append(("Z",))
        elif opcode == 4:
            if path:
                paths.append((path, face, edge))
            path, face, edge = [], fill, stroke
        elif opcode == 5 and n >> 8 == 10:
            face = None
        elif opcode == 5 and n >> 8 == 11:
            edge = None
        elif opcode != 5 or not 12 <= n >> 8 <= 20:  # Ignore editing hints.
            return []
    return paths


def _arrow(page, art, end, tip, other, color, width):
    kind = art.get(0x1D0 + end)
    x, y = tip
    a, b = other
    distance = hypot(a - x, b - y)
    if not distance or not 1 <= kind <= 5:
        return tip
    u, v = (a - x) / distance, (b - y) / distance
    # Office line end sizes include a minimum legible size for thin lines.
    scale = max(2, width)
    base = scale * (2, 3, 5)[min(art.get(0x1D2 + 2 * end, 1), 2)] / 2
    length = scale * (2, 3, 5)[min(art.get(0x1D3 + 2 * end, 1), 2)]

    def point(along, across=0):
        return x + u * length * along - v * base * across, y + v * length * along + u * base * across

    if kind == 4:
        cx, cy = point(.5)
        page.ellipse(cx - base, cy - base, 2 * base, 2 * base, fill=color)
    elif kind == 5:
        page.path(_polyline([point(1, 1), tip, point(1, -1)]), stroke=color, line_width=width)
        return tip
    else:
        if kind == 3:
            points = [tip, point(.5, 1), point(1), point(.5, -1)]
        else:
            points = [tip, point(1, 1)]
            if kind == 2:
                points.append(point(.7))
            points.append(point(1, -1))
        page.path(_polyline(points) + [("Z",)], fill=color)
    return point(min(.5, distance / (2 * length)))


def _connector(page, art, x, y, w, h, stroke, width):
    if not stroke:
        return
    points = [(0, 0)]
    if 33 <= art.kind <= 36:
        # The OfficeArt adjust values use a 21600-unit geometry square.
        mid = signed(art.get(0x147, 10800)) / 21600 if art.kind > 33 else 1
        cross = signed(art.get(0x148, 10800)) / 21600 if art.kind > 34 else 1
        last = signed(art.get(0x149, 10800)) / 21600 if art.kind > 35 else 1
        points += [(mid, 0), (mid, cross), (last, cross), (last, 1)][:art.kind - 32]
    points.append((1, 1))
    points = _points(art, x, y, w, h, points)
    # Zero-length runs are common in straight horizontal/vertical connectors.
    points = [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]
    if len(points) < 2:
        return
    points[0] = _arrow(page, art, 0, points[0], points[1], stroke, width)
    points[-1] = _arrow(page, art, 1, points[-1], points[-2], stroke, width)
    page.path(_polyline(points), stroke=stroke, line_width=width)


def _image(page, art, x, y, w, h):
    top, bottom, left, right = (signed(art.get(k)) / 65536 for k in range(0x100, 0x104))
    if left + right >= 1 or top + bottom >= 1:
        warn(page.canvas.warnings, "Invalid OfficeArt crop rectangle")
        return
    cropped = left or right or top or bottom
    with page.clip(x, y, w, h) if cropped else nullcontext():
        flip_x, flip_y = art.flips
        if flip_x:
            x, w = x + w, -w
        if flip_y:
            y, h = y + h, -h
        w /= 1 - left - right
        h /= 1 - top - bottom
        page.image(x - left * w, y - top * h, w, h, art.image)


def _vector(page, art, x, y, w, h, fill, stroke, width):
    if art.kind == 20 or 32 <= art.kind <= 36:
        _connector(page, art, x, y, w, h, stroke, width)
    elif art.kind in (3, 120):
        page.ellipse(x, y, w, h, fill, stroke, width)
    elif art.kind in (2, 116, 176):
        ratio = .5 if art.kind == 116 else min(.5, art.get(0x147, 3600) / 21600)
        page.path(_round_rect(x, y, w, h, min(w, h) * ratio), fill, stroke, width)
    elif art.kind in _POLYGONS:
        points = _points(art, x, y, w, h, _POLYGONS[art.kind])
        page.path(_polyline(points) + [("Z",)], fill, stroke, width)
    else:
        if art.kind not in (1, 75, 109, 202):
            paths = _custom(art, x, y, w, h, fill, stroke)
            if paths:
                for commands, face, edge in paths:
                    page.path(commands, face, edge, width)
                return
            warn(page.canvas.warnings, "Unsupported OfficeArt geometry shown by its bounds")
        page.rect(x, y, w, h, fill, stroke, width)


@contextmanager
def oriented(page, angle, x, y, w, h):
    """A Word Spa rectangle is already in page orientation for quarter turns."""
    cx, cy = x + w / 2, y + h / 2
    angle %= 360
    if 45 <= angle % 180 < 135:
        w, h = h, w
        x, y = cx - w / 2, cy - h / 2
    with page.rotate(angle, cx, cy) if angle else nullcontext():
        yield x, y, w, h


def paint(page, art, x, y, w, h):
    fill, stroke, width = appearance(art)
    if fill and art.get(0x180) not in (0, 3):
        warn(page.canvas.warnings, "Patterned and shaded shape fills are approximated")
    if art.image and art.kind not in (1, 75, 109, 202):
        warn(page.canvas.warnings, "Nonrectangular picture fill shown by its bounds")
    with ExitStack() as contexts:
        x, y, w, h = contexts.enter_context(oriented(page, art.angle, x, y, w, h))
        pattern = _DASH.get(art.get(0x1CE))
        if pattern and width:
            contexts.enter_context(page.dash([n * width for n in pattern]))
        if art.flag(0x23F, 2):
            color = _color(art.get(0x201, 0x808080), "808080")
            shadow = min(1, art.get(0x204, 65536) / 65536)
            dx, dy = (signed(art.get(k, 25400)) / 12700 for k in (0x205, 0x206))
            with page.opacity(shadow, shadow):
                _vector(page, art, x + dx, y + dy, w, h, color if fill or art.image else None,
                        color if stroke else None, width)
        alpha = min(1, art.get(0x182, 65536) / 65536)
        line_alpha = min(1, art.get(0x1C1, 65536) / 65536)
        if 0 < alpha < 1 or 0 < line_alpha < 1:
            contexts.enter_context(page.opacity(alpha, line_alpha))

        if art.image:
            if fill:
                page.rect(x, y, w, h, fill=fill)
            _image(page, art, x, y, w, h)
            if stroke:
                page.rect(x, y, w, h, stroke=stroke, line_width=width)
        else:
            _vector(page, art, x, y, w, h, fill, stroke, width)
