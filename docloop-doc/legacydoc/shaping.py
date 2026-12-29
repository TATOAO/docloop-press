"""Match runs to the supplied faces and shape in document points."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import NamedTuple

import uharfbuzz as hb

from .errors import Failure
from .fonts import SUBSTITUTES, Face, FontSet, open_blob
from .fonts import font_key as _key
from .inline import HEIGHT_NEUTRAL_SPACES, font_text

_ALIASES = {_key(name): tuple(map(_key, choices)) for name, choices in SUBSTITUTES.items()}
_WESTERN = tuple(map(_key, ["Times New Roman", "Liberation Serif", "Arial", "Liberation Sans",
                            "DejaVu Serif", "DejaVu Sans", "Carlito"]))
_EASTERN = tuple(map(_key, ["SimSun", "PMingLiU", "Noto Serif CJK SC", "Noto Sans CJK SC",
                            "AR PL UMing CN", "WenQuanYi Micro Hei"]))
_JAPANESE = set(map(_key, ["MS Mincho", "ＭＳ 明朝", "MS Gothic", "ＭＳ ゴシック"]))
_FIXED = _JAPANESE | set(map(_key, [
    "SimSun", "宋体", "SimHei", "黑体", "KaiTi", "楷体", "KaiTi_GB2312", "楷体_GB2312",
    "FangSong", "仿宋", "FangSong_GB2312", "仿宋_GB2312", "MingLiU", "細明體", "DFKai-SB", "標楷體",
]))
_CJK = _FIXED | set(map(_key, [
    "PMingLiU", "新細明體", "STZhongsong", "华文中宋", "方正小标宋简体", "FZXiaoBiaoSong-B05S",
]))
_BIG5 = set(map(_key, ["PMingLiU", "新細明體", "MingLiU", "細明體", "DFKai-SB", "標楷體"]))
_IDEO_BASE = {key: -.14 for key in _FIXED}
_IDEO_BASE.update({key: -.20 for key in _BIG5 | {"华文中宋", "stzhongsong"}})
# Approximate ascent and descent in em, used only when a family is missing.
_LINE_BOX = {
    "arialblack": (1.10, .31), "arialunicodems": (1.07, .27),
    "frutigerlight": (.91, .25), "wingdings": (.90, .21), "wingdings2": (.84, .21),
}
_SYMBOL = {
    "symbol": {0xB7: "•", 0xA8: "♦"},
    "wptypographicsymbols": {0x27: "§", 0x3D: "’", 0x40: "”", 0x41: "“"},
    "wingdings2": {0x52: "☑", 0xA3: "□"},
    "wingdings": {0xA7: "▪", 0x6E: "■", 0x75: "◆", 0x6C: "●", 0x9F: "•",
                  0xA8: "□", 0x6F: "□", 0xFD: "☒", 0xFB: "✗",
                  0xFC: "✓", 0xFE: "☑", 0x71: "❑", 0xD8: "➢"},
}


def _symbol(name, char):
    # WordPerfect symbols can occupy ASCII slots. Other legacy symbol
    # fonts may be stored either in the low byte or at U+F000 + byte.
    cp = ord(char)
    if cp < 256 or 0xF000 <= cp <= 0xF0FF:
        return _SYMBOL.get(name, {}).get(cp & 255, char)
    return char


def document_codepoints(documents, view):
    """Include both the stored symbol and its substitute if the face is absent."""
    for doc in documents:
        for text, char in font_text(doc, view):
            if char.get("all_caps") or char.get("small_caps"):
                text = text.upper()
            yield from map(ord, text)
            symbol = char.get("symbol_font")
            latin = _key(symbol or char.get("font") or "")
            other = _key(symbol or char.get("font_other") or "")
            if latin in _SYMBOL or other in _SYMBOL:
                for c in text:
                    yield ord(_symbol(_family(c, latin, latin, other), c))


def _asian(c):
    return (0x2E80 <= ord(c) <= 0xD7FF or 0xF900 <= ord(c) <= 0xFAFF
            or 0xFE10 <= ord(c) <= 0xFE6F or 0xFF01 <= ord(c) <= 0xFFEF
            or 0x20000 <= ord(c) <= 0x3FFFF or 0x1100 <= ord(c) <= 0x11FF)


def _family(c, latin, asian, other):
    if ord(c) < 128:
        return latin
    if _asian(c):
        return asian
    if 0xE000 <= ord(c) <= 0xF8FF:
        return latin
    return other or latin


class Glyph(NamedTuple):
    gid: int
    text: str
    advance: float
    x: float
    y: float


@dataclass(slots=True)
class Run:
    face: Face
    requested: str
    size: float
    scale: float
    shift: float
    fake_bold: bool
    fake_italic: bool
    glyphs: list[Glyph]


class Shaped(NamedTuple):
    runs: list[Run]
    widths: tuple[float, ...]
    metrics: tuple[float, float, float]  # Full font box for backgrounds.
    line_metrics: tuple[float, float, float]


def _points(ascent, descent):
    return ascent / 20, descent / 20, (ascent + descent) / 20


def _metrics(face, name, size, shift):
    # Preserve approximate legacy line boxes for missing families. Modern
    # substitutes range from 1.0 to 1.45 em for the same ideographs. A short
    # substitute bullet also changes the leading of every list paragraph.
    fallback = _substitute(name, face)
    if fallback in _JAPANESE:
        ascent, descent = .86 * size, .14 * size
    elif fallback in _CJK:
        ascent = (.97 if fallback in _BIG5 else 1.) * size
        descent = 1.297 * size - ascent
    elif fallback in _LINE_BOX:
        a, d = _LINE_BOX[fallback]
        ascent, descent = a * size, d * size
    elif fallback == "symbol" and _key(face.family) == "opensymbol":
        ascent, descent = .92 * size, .31 * size
    else:
        ascent = (face.ascent + face.gap) * size / face.upem
        descent = face.descent * size / face.upem
    return max(0, round((ascent + shift) * 20)), max(0, round((descent - shift) * 20))


def _substitute(name, face):
    """Return the normalized requested name only if another face was used."""
    if name in face.families:
        return None
    key = _key(name)
    return None if key in map(_key, (*face.families, face.postscript)) else key


def _width_factor(name, face):
    # Arial Narrow is 82% of its regular counterpart. Carlito, a humanist
    # sans fallback for Frutiger Light, has slightly narrower Latin text.
    requested, actual = _key(name), _key(face.family)
    if requested == "arialnarrow" and actual in ("arial", "liberationsans", "arimo"):
        return .82
    if requested == "frutigerlight" and actual == "carlito":
        return 1.05
    return 1.


class Shaper:
    def __init__(self, fonts: FontSet):
        self.faces = fonts.faces
        self.names = {}
        for face in self.faces:
            for name in (*face.families, face.postscript):
                self.names.setdefault(_key(name), []).append(face)
        self.blobs = {}
        self.loaded = {}
        self._choices = {}
        self._matches = {}
        self._cache = {}

    def font(self, face):
        if face not in self.loaded:
            try:
                if face.path not in self.blobs:
                    self.blobs[face.path] = open_blob(face.path)
                self.loaded[face] = hb.Font(hb.Face(self.blobs[face.path], face.index))
            except (hb.HarfBuzzError, OSError) as exc:
                raise Failure("environment", "Could not open the font snapshot") from exc
        return self.loaded[face]

    def _candidates(self, name, bold, italic, east):
        key = name, bold, italic, east
        if key not in self._choices:
            def score(f):
                return f.italic != italic, abs(f.weight - (700 if bold else 400))
            choices = []
            if len(self._choices) * len(self.faces) >= 131072:
                self._choices.clear()
            for family in (name, *_ALIASES.get(name, ()), *(_EASTERN if east else _WESTERN)):
                choices.extend(sorted(self.names.get(family, ()), key=score))
            choices.extend(sorted(self.faces, key=score))
            if not choices:
                raise Failure("environment", "No usable font faces")
            self._choices[key] = list(dict.fromkeys(choices))
        return self._choices[key]

    def _match(self, requested, bold, italic, char):
        key = requested, bold, italic, char
        if key not in self._matches:
            name = _key(requested)
            choices = self._candidates(name, bold or name in ("arialblack", "arialgras"), italic, _asian(char))
            cp = ord(char)
            if name not in self.names:
                char = _symbol(name, char)
            face = choices[0]
            if not (unicodedata.category(char) == "Cf" or 0xFE00 <= cp <= 0xFE0F):
                for candidate in choices:
                    if self.font(candidate).get_nominal_glyph(ord(char)):
                        face = candidate
                        break
            if len(self._matches) >= 65536:
                self._matches.clear()
            self._matches[key] = face, char
        return self._matches[key]

    def shape(self, text, char):
        symbol = char.get("symbol_font")
        name = symbol or char.get("font") or "Times New Roman"
        size = char.get("size_pt", 10) or 10
        east_hint = char.get("font_hint") == 1
        # A hint can be inherited by a Latin paragraph. Repeated spaces
        # forming blank fields are ambiguous, individual word gaps are not.
        blank = east_hint and text.isspace() and (
            len(text) > 1 or char.get("_east_blank", False) or char.get("underline", "none") != "none"
        )
        key = (text, name, symbol or char.get("font_east_asia") or name, symbol or char.get("font_other"),
               size, char.get("bold", False), char.get("italic", False),
               char.get("spacing_pt", 0), char.get("scale_percent", 100) or 100,
               char.get("position_pt", 0), char.get("superscript", False),
               char.get("subscript", False), char.get("all_caps", False),
               char.get("small_caps", False), char.get("kerning_pt"), east_hint, blank)
        if key in self._cache:
            return self._cache[key]
        result = self._shape(*key)
        if len(text) <= 128:
            if len(self._cache) >= 4096:
                self._cache.clear()
            self._cache[key] = result
        return result

    def _shape(self, text, latin, asian, other, size, bold, italic, spacing, scale, shift,
               superscript, subscript, caps, small_caps, kern, east_hint, blank):
        if superscript or subscript:
            shift += size * (.35 if superscript else -.14)
            size *= .65
        scale /= 100
        widths = [0.] * len(text)
        ascent = descent = line_ascent = line_descent = 0
        runs = []
        chars, indices = [], []

        def flush():
            if not chars:
                return
            self._glyphs(runs[-1], "".join(chars), indices, widths, spacing, kern)
            chars.clear()
            indices.clear()

        previous = None
        asian_context = east_hint and (blank or any(_asian(c) for c in text))
        for i, source in enumerate(text or " "):
            name = _family(source, latin, asian, other)
            # sprmCIdctHint also applies to standalone symbols such as boxes.
            if asian_context and source.isspace():
                name = asian
            elif east_hint and unicodedata.east_asian_width(source) == "A":
                category = unicodedata.category(source)[0]
                if category == "S" or asian_context and category == "P":
                    name = asian
            # Ambiguous punctuation also appears in Western words. A split
            # apostrophe must not raise the line to the East Asian font box.
            if source in "‘’“”—…·" and any(_asian(t) for t in text[max(0, i-1):i+2]):
                name = asian
            em = size * .8 if small_caps and not caps and source.islower() else size
            for c in source.upper() if caps or small_caps else source:
                face, c = self._match(name, bold, italic, c)
                group = face, name, em
                if group != previous:
                    flush()
                    previous = group
                    a, d = _metrics(face, name, em, shift)
                    ascent, descent = max(a, ascent), max(d, descent)
                    measured = False
                    if not text:
                        break
                    runs.append(Run(face, name, em, scale * _width_factor(name, face), shift,
                                    bold and not face.bold, italic and not face.italic, []))
                # A padding space may use a taller fallback face. Count its
                # box only when another glyph in this group needs it.
                if not measured and source not in HEIGHT_NEUTRAL_SPACES:
                    line_ascent, line_descent = max(a, line_ascent), max(d, line_descent)
                    measured = True
                chars.append(c)
                indices.append(i)
        flush()
        box = _points(ascent, descent)
        line = _points(line_ascent, line_descent) if line_ascent or line_descent else box
        return Shaped(runs, tuple(widths), box, line)

    def _glyphs(self, run, text, indices, widths, spacing, kern):
        buf = hb.Buffer()
        buf.add_str(text)
        # Keep individual marks when possible. Suppressing glyphs for joiners
        # and variation selectors still retains their text in the cluster.
        buf.cluster_level = hb.BufferClusterLevel.MONOTONE_CHARACTERS
        buf.flags |= hb.BufferFlags.REMOVE_DEFAULT_IGNORABLES
        buf.language = "und"
        buf.guess_segment_properties()
        # Word 97-2003 defaults to no kerning or discretionary ligatures.
        hb.shape(self.font(run.face), buf, {"kern": bool(kern) and run.size >= kern,
                                           "liga": False, "clig": False})
        infos = buf.glyph_infos
        starts = sorted({g.cluster for g in infos})
        lengths = dict(zip(starts, starts[1:] + [len(text)]))
        unit = run.size / run.face.upem
        fallback = _substitute(run.requested, run.face)
        # Center the substitute's ideographic em in the same box as the
        # requested legacy face. This changes ink positions, not line pitch.
        base = run.face.ideographic_base
        rise = (_IDEO_BASE.get(fallback, base) - base) * run.size if base is not None else 0
        for info, pos in zip(infos, buf.glyph_positions):
            start = info.cluster
            end = lengths.pop(start, start)
            chars = text[start:end]
            advance = pos.x_advance * unit
            offset = pos.x_offset * unit
            if fallback in _FIXED and len(chars) == 1:
                if 32 <= ord(chars) < 127:
                    advance = run.size / 2
                elif chars in "\u00a0\u2002\uff64":
                    advance = run.size
            elif fallback == "arialblack" and len(chars) == 1:
                # Keep tabular figures and narrow solidi in the heavy face's
                # proportions. Its capitals, except the single stem I, occupy
                # at least a digit's width. Center narrower fallback outlines.
                if "0" <= chars <= "9":
                    advance = run.size * 2 / 3
                elif chars in "/\\":
                    advance = run.size * 5 / 18
                elif "A" <= chars <= "Z" and chars != "I":
                    width = max(advance, run.size * 2 / 3)
                    offset += (width - advance) / 2
                    advance = width
            advance = max(0., advance * run.scale + spacing * len(chars))
            run.glyphs.append(Glyph(info.codepoint, chars, advance, offset * run.scale,
                                    rise + pos.y_offset * unit))
            widths[indices[start]] += advance
