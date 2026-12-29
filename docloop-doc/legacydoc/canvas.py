"""A document drawing surface in points, with the origin at the top left."""

from __future__ import annotations

import math
from contextlib import contextmanager

from .errors import Failure
from .fonts import FontSet
from .shaping import Shaper

_MAX_TEXT = 8_000_000
_MAX_COMMANDS = 1_000_000


class Canvas:
    def __init__(self, fonts: FontSet):
        self.fonts = fonts
        self.shaper = Shaper(fonts)
        self.pages = []
        self._text_count = self._command_count = 0
        self.requested_fonts = set()
        self.warnings = []

    def measure(self, text, char):
        return sum(self.advances(text, char))

    def advances(self, text, char):
        return self.shaper.shape(text, char).widths

    def metrics(self, text, char):
        return self.shaper.shape(text, char).line_metrics

    def page(self, width, height):
        if len(self.pages) >= 1000:
            raise Failure("unsupported_feature", "PDF exceeds 1000 pages")
        if min(width, height) <= 0:
            raise Failure("invalid_input", "Invalid page dimensions")
        page = Page(self, width, height)
        self.pages.append(page)
        return page

    def pdf(self):
        from .pdfwriter import write_pdf

        try:
            return write_pdf(self)
        finally:
            # HarfBuzz may memory-map the private copies, particularly relevant
            # when the caller removes the snapshot on Windows.
            self.shaper.loaded.clear()
            self.shaper.blobs.clear()

    def close(self):
        """Release cached glyphs and break page references before rasterization."""
        self.pages.clear()
        self.shaper = None


def number(value):
    if not math.isfinite(value) or abs(value) > 1e9:
        raise Failure("invalid_input", "Out-of-range PDF coordinate")
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _numbers(*coords):
    return " ".join(map(number, coords))


def _channels(rgb):
    try:
        channels = bytes.fromhex(rgb)
        if len(channels) != 3:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise Failure("invalid_input", "Expected a six-digit RGB color") from exc
    return channels


def color(rgb):
    if rgb == "auto":
        return "0 0 0"
    return _numbers(*(v / 255 for v in _channels(rgb)))


def _auto_foreground(background):
    red, green, blue = _channels(background)
    return "FFFFFF" if 299 * red + 587 * green + 114 * blue < 128000 else "000000"


class Page:
    def __init__(self, canvas, width, height):
        self.canvas = canvas
        self.width = width
        self.height = height
        self.commands = []
        self._foreground = "000000"
        self._line_shading = None

    @contextmanager
    def background(self, fill):
        """Inherit auto text color from the closest shaded cell or paragraph."""
        previous = self._foreground
        if fill and fill != "auto":
            self._foreground = _auto_foreground(fill)
        try:
            yield
        finally:
            self._foreground = previous

    @contextmanager
    def text_line(self):
        """Paint all character backgrounds before drawing the line's glyphs.

        Kerning and East Asian punctuation compression can make adjacent runs
        overlap. A later highlight must not erase the previous letter.
        """
        start = len(self.commands)
        outer, self._line_shading = self._line_shading, []
        try:
            yield
        finally:
            if self._line_shading:
                self.commands[start:start] = self._line_shading
            self._line_shading = outer

    def _emit(self, command, *, shading=False):
        self.canvas._command_count += 1
        if self.canvas._command_count > _MAX_COMMANDS:
            raise Failure("unsupported_feature", "Excessive PDF drawing operations")
        if shading and self._line_shading is not None:
            self._line_shading.append(command)
        else:
            self.commands.append(command)

    def text(self, x, y, text, char):
        if not text or char.get("hidden"):
            return
        self.canvas._text_count += len(text)
        if self.canvas._text_count > _MAX_TEXT:
            raise Failure("unsupported_feature", "Excessive PDF text")
        shaped = self.canvas.shaper.shape(text, char)
        foreground = char.get("color", "auto")
        highlight = _HIGHLIGHT.get(char.get("highlight")) or char.get("shading")
        if highlight == "auto":
            highlight = None
        if foreground == "auto":
            foreground = _auto_foreground(highlight) if highlight else self._foreground
        if highlight:
            a, _, h = shaped.metrics
            box = _numbers(x, self.height - y + a - h, sum(shaped.widths), h)
            self._emit(f"q {color(highlight)} rg {box} re f Q", shading=True)
        for run in shaped.runs:
            if not run.glyphs:
                continue
            self.canvas.requested_fonts.add(run.requested)
            self._emit(("text", x, self.height - y + run.shift, run, foreground))
            end = x + sum(g.advance for g in run.glyphs)
            if char.get("underline", "none") != "none" or char.get("strike") or char.get("double_strike"):
                gap = char.get("_underline_width", 0) if run is shaped.runs[-1] else 0
                self._decorate(run, x, end, y - run.shift, char, foreground, gap)
            x = end

    def _decorate(self, run, x, text_end, y, char, foreground, gap):
        size = run.size
        unit = size / run.face.upem
        weight = max(.3, run.face.underline_size * unit or size / 20)
        ink = char.get("underline_color", "auto")
        if ink == "auto":
            ink = foreground
        style = char.get("underline", "none")
        # Leave space for descenders. The font supplies stroke thickness
        # but its post-table offset often puts the line on the baseline.
        base = y + size * .11 + weight / 2
        if style == "words":
            pos = start = x
            for glyph in run.glyphs:
                if glyph.text.isspace():
                    if pos > start:
                        self.line(start, base, pos, base, weight, ink)
                    start = pos + glyph.advance
                pos += glyph.advance
            if pos > start:
                self.line(start, base, pos, base, weight, ink)
        elif style != "none":
            # A justified line may leave a gap between two underlined words.
            end = text_end + gap
            heavy = style == "thick" or style.endswith("_heavy")
            pattern = _DASHES.get(style.removesuffix("_heavy"))
            if style.startswith("wave"):
                self._wave(x, end, base, weight, ink, heavy)
                if style == "wave_double":
                    self._wave(x, end, base + 3 * weight, weight, ink, False)
            elif pattern:
                with self.dash([n * weight for n in pattern]):
                    self.line(x, base, end, base, weight * (2 if heavy else 1), ink)
            else:
                self.line(x, base, end, base, weight * (2 if heavy else 1), ink)
                if style == "double":
                    self.line(x, base + 2 * weight, end, base + 2 * weight, weight, ink)
        if char.get("double_strike") or char.get("strike"):
            weight = max(.3, run.face.strike_size * unit or size / 20)
            base = y - (run.face.strike_offset * unit or size * .28)
            self.line(x, base, text_end, base, weight, foreground)
            if char.get("double_strike"):
                self.line(x, base + 2 * weight, text_end, base + 2 * weight, weight, foreground)

    def _wave(self, start, end, y, weight, ink, heavy):
        count = min(4096, max(1, round((end - start) / (3 * weight))))
        step = (end - start) / count
        commands = [("M", start, y)]
        for i in range(count):
            x = start + step * i
            control = y + (weight if i % 2 else -weight)
            commands.append(("C", x + .33 * step, control, x + .67 * step, control, x + step, y))
        self.path(commands, stroke=ink, line_width=weight * (2 if heavy else 1))

    def line(self, x1, y1, x2, y2, width=.5, color="000000"):
        self.path([("M", x1, y1), ("L", x2, y2)], stroke=color, line_width=width)

    def path(self, commands, fill=None, stroke=None, line_width=.5):
        if not fill and not stroke:
            return
        ops = ["q"]
        if fill:
            ops.append(color(fill) + " rg")
        if stroke:
            ops.append(color(stroke) + " RG " + number(line_width) + " w")
        for op, *coords in commands:
            if op == "Z":
                ops.append("h")
            else:
                coords[1::2] = [self.height - v for v in coords[1::2]]
                ops.append(_numbers(*coords) + " " + {"M": "m", "L": "l", "C": "c"}[op])
        ops.append("B" if fill and stroke else "f" if fill else "S")
        self._emit(" ".join(ops) + " Q")

    def rect(self, x, y, width, height, fill=None, stroke=None, line_width=.5):
        self.path([("M", x, y), ("L", x + width, y), ("L", x + width, y + height),
                   ("L", x, y + height), ("Z",)], fill, stroke, line_width)

    def ellipse(self, x, y, width, height, fill=None, stroke=None, line_width=.5):
        a, b = width / 2, height / 2
        x, y = x + a, y + b
        u, v = .55228475 * a, .55228475 * b
        self.path([("M", x + a, y), ("C", x + a, y + v, x + u, y + b, x, y + b),
                   ("C", x - u, y + b, x - a, y + v, x - a, y),
                   ("C", x - a, y - v, x - u, y - b, x, y - b),
                   ("C", x + u, y - b, x + a, y - v, x + a, y), ("Z",)], fill, stroke, line_width)

    def image(self, x, y, width, height, data):
        self._emit(("image", x, self.height - y - height, width, height, data))

    @contextmanager
    def dash(self, pattern):
        self._emit("q [" + _numbers(*pattern) + "] 0 d")
        try:
            yield
        finally:
            self._emit("Q")

    @contextmanager
    def opacity(self, fill, stroke):
        self._emit(("opacity", fill, stroke))
        try:
            yield
        finally:
            self._emit("Q")

    @contextmanager
    def clip(self, x, y, width, height):
        self._emit("q " + _numbers(x, self.height - y - height, width, height) + " re W n")
        try:
            yield
        finally:
            self._emit("Q")

    @contextmanager
    def rotate(self, deg, cx, cy):
        cy = self.height - cy
        angle = math.radians(deg)
        c, s = math.cos(angle), math.sin(angle)
        self._emit("q " + _numbers(c, -s, s, c, cx * (1 - c) - cy * s,
                                            cy * (1 - c) + cx * s) + " cm")
        try:
            yield
        finally:
            self._emit("Q")


_DASHES = {
    "dotted": (1, 2), "dash": (4, 2), "dash_long": (8, 3),
    "dot_dash": (1, 2, 4, 2), "dot_dot_dash": (1, 2, 1, 2, 4, 2),
}
_HIGHLIGHT = {
    "black": "000000", "blue": "0000FF", "cyan": "00FFFF", "green": "00FF00",
    "magenta": "FF00FF", "red": "FF0000", "yellow": "FFFF00", "white": "FFFFFF",
    "darkBlue": "000080", "darkCyan": "008080", "darkGreen": "008000",
    "darkMagenta": "800080", "darkRed": "800000", "darkYellow": "808000",
    "gray": "808080", "lightGray": "C0C0C0",
}
