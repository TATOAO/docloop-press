"""Index an explicit fontset and embed selected TrueType faces on demand."""

import hashlib
import io
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from fontTools.ttLib import TTCollection, TTFont
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont as PDFont

from errors import Failure

EXTENSIONS = {".ttf", ".otf", ".ttc", ".otc"}


@dataclass(frozen=True)
class Face:
    path: Path
    digest: str
    index: int
    family: str
    aliases: frozenset[str]
    rank: tuple
    unavailable: str


def line_metrics(font):
    """Return top-to-baseline and single-line advance, in ems."""
    em = font["head"].unitsPerEm
    os2, hhea = font["OS/2"], font["hhea"]
    if os2.fsSelection & (1 << 7):  # USE_TYPO_METRICS
        ascent, descent, gap = os2.sTypoAscender, -os2.sTypoDescender, os2.sTypoLineGap
    else:
        ascent, descent = os2.usWinAscent, os2.usWinDescent
        # Only the part of the horizontal-header line box outside the Windows
        # cell is external leading. Adding the full gap can count it twice.
        gap = max(0, hhea.ascent - hhea.descent + hhea.lineGap - ascent - descent)
    height = ascent + gap + descent
    if min(em, ascent, height) <= 0 or descent < 0:
        return 1.0, 1.2
    # Retain the em-box baseline for legacy faces without capital metrics.
    cap = getattr(os2, "sCapHeight", 0)
    above = max(ascent + gap, cap) if cap > 0 else em
    return above / em, max(above, height) / em


def describe(font, path, digest, index):
    names = font["name"]
    family = names.getBestFamilyName()
    if not family:
        raise ValueError("Missing family name")
    aliases = frozenset(record.toUnicode(errors="replace").casefold()
                        for record in names.names if record.nameID in (1, 4, 6, 16))
    metrics = font.get("OS/2")
    reason = ""
    if "glyf" not in font or "fvar" in font:
        reason = "only static TrueType outlines are supported"
    elif metrics is None or metrics.fsType & 0x0302:
        # Restricted license, no subsetting, or bitmap-only embedding.
        reason = "outline embedding and subsetting permission unavailable"
    weight = getattr(metrics, "usWeightClass", 400)
    width = getattr(metrics, "usWidthClass", 5)
    style = getattr(metrics, "fsSelection", 0)
    regular = not (style & 0x21) and weight == 400 and width == 5
    rank = (not regular, abs(weight - 400), abs(width - 5), digest, index)
    return Face(path, digest, index, family, aliases, rank, reason)


def check_file(path):
    if path.is_symlink() or not path.is_file():
        raise Failure("invalid_input", "Expected regular files in the fontset")


def inspect_faces(path, digest):
    check_file(path)
    with path.open("rb") as stream:
        collection = stream.read(4) == b"ttcf"
        stream.seek(0)
        # Lazy reads access the name and OS/2 tables without loading glyph data.
        with (TTCollection if collection else TTFont)(stream, lazy=True) as source:
            fonts = source.fonts if collection else [source]
            return [describe(font, path, digest, index) for index, font in enumerate(fonts)]


class Fontset:
    def __init__(self, directory, expected, warn, deadline):
        self.loaded = {}
        self.metrics = {}
        self.by_name = defaultdict(list)
        self.faces = []
        self.failures = {}
        files = []
        for path in directory.iterdir():
            if path.suffix.casefold() not in EXTENSIONS:
                continue
            if time.monotonic() > deadline:
                raise Failure("timeout", "Fontset verification deadline exceeded")
            check_file(path)
            with path.open("rb") as stream:
                files.append((hashlib.file_digest(stream, "sha256").hexdigest(), path))
        if not files:
            raise Failure("invalid_input", "Empty fontset")
        files.sort()
        joined = "\n".join(digest for digest, _ in files)
        if "sha256:" + hashlib.sha256(joined.encode("ascii")).hexdigest() != expected:
            raise Failure("invalid_input", "Fontset SHA-256 mismatch")

        for digest, path in files:
            if time.monotonic() > deadline:
                raise Failure("timeout", "Fontset indexing deadline exceeded")
            try:
                self.faces.extend(inspect_faces(path, digest))
            except (OSError, Failure):
                raise
            except Exception:
                warn("x-press-py.fontset", f"Cannot inspect font with SHA-256 {digest}", "environment")
        if not self.faces:
            raise Failure("invalid_input", "No readable font faces")
        self.faces.sort(key=lambda face: face.rank)
        for face in self.faces:
            for name in face.aliases:
                self.by_name[name].append(face)

    def load(self, face):
        if face in self.loaded:
            return self.loaded[face]
        if face in self.failures or face.unavailable:
            return None
        check_file(face.path)
        data = face.path.read_bytes()
        if hashlib.sha256(data).hexdigest() != face.digest:
            raise Failure("invalid_input", "Font changed after verification")
        try:
            # The embedding decision must apply to these exact bytes.
            with TTFont(io.BytesIO(data), fontNumber=face.index, lazy=True) as font:
                if describe(font, face.path, face.digest, face.index) != face:
                    raise Failure("invalid_input", "Font metadata changed after verification")
                metrics = line_metrics(font)
            # ReportLab may retain a registration even when the PostScript name collides.
            font = PDFont(f"press-{face.digest}-{face.index}", io.BytesIO(data), subfontIndex=face.index)
            pdfmetrics.registerFont(font)
            if pdfmetrics.getFont(font.fontName) is not font:
                raise ValueError("Duplicate PostScript name")
        except Failure:
            raise
        except Exception:
            self.failures[face] = "PDF backend could not embed this face"
            return None
        self.loaded[face] = font
        self.metrics[font.fontName] = metrics
        return font

    def select(self, name, warn=None):
        candidates = self.by_name.get(name.casefold(), []) if name else self.faces
        for face in candidates:
            font = self.load(face)
            if font:
                if warn and face.rank[0]:
                    warn("w:rFonts", f"Regular unavailable, using {font.face.name.decode('ascii', 'replace')}",
                         "environment")
                return font
        if name:
            substitute = self.select(None)
            reason = self.reason(candidates[0]) if candidates else "family unavailable"
            family = substitute.face.familyName.decode("utf-8", "replace")
            if warn:
                warn("w:rFonts", f"Substituted {family} for {name} ({reason})", "environment")
            return substitute
        raise Failure("unsupported_feature", "No usable font face: " + self.reason(self.faces[0]))

    def reason(self, face):
        return face.unavailable or self.failures[face]

    def provenance(self):
        return [{"sha256": face.digest, "index": face.index,
                 "postscript": font.face.name.decode("ascii", "replace")}
                for face, font in self.loaded.items()]
