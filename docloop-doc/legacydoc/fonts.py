"""Isolated, content-addressed font snapshots and OpenType face inventory."""

from __future__ import annotations

import hashlib
import os
import stat
import struct
import sys
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import uharfbuzz as hb

from .errors import Failure
from .files import digest

_MAX_FILE = 128 * 1024**2
_MAX_BYTES = 1024**3
_MAX_FACES = 4096
_PARALLEL_BYTES = 8 * 1024**2
SUFFIXES = {".ttf", ".otf", ".ttc", ".otc"}

# Preferences among faces supplied in the snapshot. No system fallback.
SUBSTITUTES = {
    "Arial": ["Liberation Sans", "Arimo", "Helvetica", "DejaVu Sans"],
    "Arial CYR": ["Arial", "Liberation Sans", "Arimo"],
    "Arial Gras": ["Arial", "Liberation Sans", "Arimo"],
    "Arial Narrow": ["Liberation Sans Narrow", "Arial", "Liberation Sans", "Arimo"],
    "Frutiger Light": ["Frutiger", "Calibri Light", "Carlito", "Liberation Sans", "Arial"],
    "Frutiger": ["Frutiger Light", "Calibri", "Carlito", "Liberation Sans", "Arial"],
    "Helv": ["Helvetica", "Arial", "Liberation Sans"],
    "Helvetica": ["Arial", "Liberation Sans", "Arimo"],
    "Verdana": ["DejaVu Sans", "Liberation Sans"],
    "Aptos": ["Calibri", "Carlito", "Liberation Sans"],
    "Calibri Light": ["Calibri", "Carlito", "Liberation Sans"],
    "Arial Black": ["DejaVu Sans", "Liberation Sans", "Arimo"],
    "Tahoma": ["Liberation Sans", "Arimo", "DejaVu Sans"],
    "Times New Roman": ["Liberation Serif", "Tinos", "Times", "DejaVu Serif"],
    "Times": ["Times New Roman", "Liberation Serif", "Tinos"],
    "CG Times": ["Times New Roman", "Liberation Serif", "Tinos"],
    "MS Mincho": ["ＭＳ 明朝", "Yu Mincho", "Noto Serif CJK JP", "Noto Serif JP"],
    "ＭＳ 明朝": ["MS Mincho", "Yu Mincho", "Noto Serif CJK JP", "Noto Serif JP"],
    "MS Gothic": ["ＭＳ ゴシック", "Yu Gothic", "Noto Sans CJK JP", "Noto Sans JP"],
    "ＭＳ ゴシック": ["MS Gothic", "Yu Gothic", "Noto Sans CJK JP", "Noto Sans JP"],
    "Courier New": ["Liberation Mono", "Cousine"],
    "Courier": ["Courier New", "Liberation Mono", "Cousine"],
    "Calibri": ["Carlito", "Liberation Sans"],
    "Cambria": ["Caladea", "Liberation Serif"],
    "Cambria Math": ["STIX Two Math", "DejaVu Math TeX Gyre"],
    "Arial Unicode MS": ["Arial", "Liberation Sans", "Noto Sans CJK SC"],
    # Prefer substitutes with the compact line metrics used by legacy
    # East Asian faces. Noto CJK has broad coverage but much taller lines.
    "MingLiU": ["細明體", "PMingLiU", "AR PL UMing TW", "Noto Serif CJK TC"],
    "PMingLiU": ["新細明體", "MingLiU", "AR PL UMing TW", "Noto Serif CJK TC"],
    "細明體": ["MingLiU", "PMingLiU", "AR PL UMing TW", "Noto Serif CJK TC"],
    "新細明體": ["PMingLiU", "MingLiU", "AR PL UMing TW", "Noto Serif CJK TC"],
    "標楷體": ["DFKai-SB", "KaiTi", "AR PL KaitiM Big5", "Noto Serif CJK TC"],
    "DFKai-SB": ["標楷體", "KaiTi", "AR PL KaitiM Big5", "Noto Serif CJK TC"],
    "SimSun": ["宋体", "AR PL SungtiL GB", "Noto Serif CJK SC"],
    "宋体": ["SimSun", "AR PL SungtiL GB", "Noto Serif CJK SC"],
    "FangSong": ["仿宋", "SimSun", "AR PL SungtiL GB", "Noto Serif CJK SC"],
    "FangSong_GB2312": ["FangSong", "SimSun", "AR PL SungtiL GB", "Noto Serif CJK SC"],
    "仿宋_GB2312": ["FangSong", "SimSun", "AR PL SungtiL GB", "Noto Serif CJK SC"],
    "仿宋": ["FangSong", "SimSun", "AR PL SungtiL GB", "Noto Serif CJK SC"],
    "KaiTi": ["楷体", "AR PL KaitiM GB", "SimSun", "Noto Serif CJK SC"],
    "KaiTi_GB2312": ["KaiTi", "AR PL KaitiM GB", "SimSun", "Noto Serif CJK SC"],
    "楷体_GB2312": ["KaiTi", "AR PL KaitiM GB", "SimSun", "Noto Serif CJK SC"],
    "楷体": ["KaiTi", "AR PL KaitiM GB", "SimSun", "Noto Serif CJK SC"],
    "黑体": ["SimHei", "WenQuanYi Micro Hei Mono", "WenQuanYi Micro Hei", "Noto Sans CJK SC"],
    "SimHei": ["黑体", "WenQuanYi Micro Hei Mono", "WenQuanYi Micro Hei", "Noto Sans CJK SC"],
    "Microsoft YaHei": ["微软雅黑", "WenQuanYi Micro Hei", "Noto Sans CJK SC"],
    "微软雅黑": ["Microsoft YaHei", "WenQuanYi Micro Hei", "Noto Sans CJK SC"],
    "华文中宋": ["STZhongsong", "SimSun", "AR PL SungtiL GB", "Noto Serif CJK SC"],
    "STZhongsong": ["华文中宋", "SimSun", "AR PL SungtiL GB", "Noto Serif CJK SC"],
    # A taller generic CJK face in a heading can push the first fixed-height
    # table row onto the next page. Prefer the other name, then Song faces.
    "方正小标宋简体": ["FZXiaoBiaoSong-B05S", "STZhongsong", "华文中宋", "SimSun", "宋体",
                     "AR PL SungtiL GB", "Noto Serif CJK SC"],
    "FZXiaoBiaoSong-B05S": ["方正小标宋简体", "STZhongsong", "华文中宋", "SimSun", "宋体",
                           "AR PL SungtiL GB", "Noto Serif CJK SC"],
    "Symbol": ["Standard Symbols PS", "OpenSymbol"],
    "Wingdings": ["OpenSymbol", "DejaVu Sans"],
    "Wingdings 2": ["OpenSymbol", "DejaVu Sans"],
    "WP TypographicSymbols": ["Arial", "Liberation Sans", "Arimo", "DejaVu Sans"],
    "serif": ["Times New Roman", "Liberation Serif", "DejaVu Serif"],
    "sans-serif": ["Arial", "Liberation Sans", "DejaVu Sans"],
    "monospace": ["Courier New", "Liberation Mono", "DejaVu Sans Mono"],
}
PREFERRED = set(SUBSTITUTES).union(*SUBSTITUTES.values(), {
    "PingFang SC", "PingFang TC", "Songti SC", "Songti TC", "Noto Sans SC",
    "Noto Serif SC", "Noto Sans TC", "Noto Serif TC", "Hiragino Sans", "Malgun Gothic",
    "Noto Sans CJK TC", "Microsoft JhengHei", "DFKai-SB", "STSong",
    "STZhongsong", "STFangsong", "STKaiti", "Georgia", "Verdana",
    "Aptos", "Times", "Helvetica", "Courier", "Arial Narrow", "Calibri Light",
    "WenQuanYi Zen Hei", "Noto Sans", "FreeSans", "FreeSerif", "Liberation Sans Narrow",
})


@lru_cache(maxsize=2048)
def font_key(name):
    """Match family and PostScript names identically in discovery and shaping."""
    return "".join(c for c in unicodedata.normalize("NFKC", name).casefold() if c.isalnum())


def _font_roots():
    if os.name == "nt":
        yield Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        if "LOCALAPPDATA" in os.environ:
            yield Path(os.environ["LOCALAPPDATA"]) / "Microsoft/Windows/Fonts"
    elif sys.platform == "darwin":
        yield from map(Path, ["/System/Library/Fonts", "/Library/Fonts"])
        yield Path.home() / "Library/Fonts"
    else:
        yield Path.home() / ".fonts"
        yield Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "fonts"
        for root in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":"):
            if root:
                yield Path(root) / "fonts"


def discover() -> list[Path]:
    """Only the convenience CLI can opt in to system font directories."""
    paths = set()
    for folder in _font_roots():
        for path in folder.rglob("*"):
            if path.suffix.lower() in SUFFIXES and not path.is_symlink() and path.is_file():
                paths.add(path)
    return sorted(paths)


def list_fonts(directory: Path) -> list[Path]:
    if not directory.is_dir():
        raise Failure("invalid_input", "Expected a fontset directory")
    try:
        return sorted(path for path in directory.iterdir()
                      if path.suffix.lower() in SUFFIXES and (path.is_symlink() or path.is_file()))
    except OSError as exc:
        raise Failure("invalid_input", "Cannot list the fontset directory") from exc


def font_id(hashes) -> str:
    return "sha256:" + digest("\n".join(sorted(hashes)).encode("ascii"))


@dataclass(frozen=True, slots=True, eq=False)
class Face:
    path: Path
    checksum: str
    index: int
    families: tuple[str, ...]
    family: str
    postscript: str
    weight: int
    italic: bool
    upem: int
    ascent: int
    descent: int
    gap: int
    bbox: tuple[int, int, int, int]
    cap_height: int
    angle: float
    underline_size: int
    strike_size: int
    strike_offset: int
    ideographic_base: float | None

    @property
    def bold(self):
        return self.weight >= 600


def _ideographic_base(font, os2):
    """Position of the ideographic em-box bottom relative to the Roman baseline."""
    if not font.get_nominal_glyph(0x4E00):
        return None
    upem = font.face.upem
    bottom = font.get_layout_baseline("ideo", "ltr", "hani", "dflt")
    if bottom is None and len(os2) >= 72:
        # Many legacy faces lack BASE but define an exact em in OS/2.
        ascent, descent = struct.unpack_from(">hh", os2, 68)
        if ascent - descent == upem:
            bottom = descent
    return bottom / upem if bottom is not None and -upem <= bottom <= 0 else None


def _face(hb_face, path, checksum):
    tags = set(hb_face.table_tags)
    if not tags.issuperset({"head", "hhea", "hmtx", "cmap"}) or not hb_face.glyph_count:
        raise Failure("invalid_input", f"Incomplete font: {path.name}")
    if not tags.intersection({"glyf", "CFF ", "CFF2"}):
        raise Failure("unsupported_feature", "Font lacks embeddable outlines")
    families = {
        name.strip() for record in hb_face.list_names()
        if record.name_id in (1, 16)
        and (name := hb_face.get_name(record.name_id, record.language))
    }
    families.discard("")
    if not families:
        raise Failure("invalid_input", f"Font has no family name: {path.name}")
    family = hb_face.get_name(16) or hb_face.get_name(1) or min(families)
    postscript = hb_face.get_name(6) or family.replace(" ", "")

    # HarfBuzz validates the OpenType directory and exposes raw tables. The
    # embedding flags and global box have fixed offsets in every table version.
    os2 = hb_face.reference_table("OS/2").data
    if "OS/2" in tags and len(os2) < 64:
        raise Failure("invalid_input", "Incomplete OS/2 font table")
    if int.from_bytes(os2[8:10], "big") & 0x0302:
        raise Failure("environment", f"Cannot embed and subset {family}")
    selection = int.from_bytes(os2[62:64], "big")
    head = hb_face.reference_table("head").data
    if len(head) < 54 or not 16 <= int.from_bytes(head[18:20], "big") <= 16384:
        raise Failure("invalid_input", "Invalid font header")
    bbox = struct.unpack_from(">4h", head, 36)
    font = hb.Font(hb_face)
    weight = int(font.get_style_value(hb.StyleTag.WEIGHT))
    italic = bool(font.get_style_value(hb.StyleTag.ITALIC) or selection & 513)
    if head[45] & 1 or selection & 32:
        weight = max(weight, 700)
    ascent, below, gap = font.get_font_extents("ltr")
    descent = -below
    metric = hb.OTMetricsTag
    # Use Windows clipping metrics unless USE_TYPO_METRICS is requested.
    if os2 and not selection & 128:
        height = ascent + descent + gap
        ascent = font.get_metric_position(metric.HORIZONTAL_CLIPPING_ASCENT) or ascent
        descent = font.get_metric_position(metric.HORIZONTAL_CLIPPING_DESCENT) or descent
        gap = max(0, height - ascent - descent)
    return Face(path, checksum, hb_face.index, tuple(sorted(families)), family, postscript,
                weight, italic, hb_face.upem, ascent, descent, gap, bbox,
                font.get_metric_position(metric.CAP_HEIGHT) or ascent,
                font.get_style_value(hb.StyleTag.SLANT_ANGLE),
                font.get_metric_position(metric.UNDERLINE_SIZE) or 0,
                font.get_metric_position(metric.STRIKEOUT_SIZE) or 0,
                font.get_metric_position(metric.STRIKEOUT_OFFSET) or 0,
                _ideographic_base(font, os2))


def open_blob(path):
    """Use HarfBuzz's file mapping when available, including for collections."""
    try:
        return hb.Blob.from_file_path(str(path))
    except (hb.HarfBuzzError, OSError):
        # Some Windows C runtimes cannot open a UTF-8 filename with fopen.
        # Python uses wide path APIs. Retain the same per-file byte limit.
        if str(path).isascii():
            raise
        with path.open("rb") as stream:
            data = stream.read(_MAX_FILE + 1)
        if len(data) > _MAX_FILE:
            raise Failure("unsupported_feature", "Font exceeds 128 MiB")
        return hb.Blob(data)


def _coverage(face):
    chars = face.unicodes
    # A Windows symbol cmap can answer low-byte requests via U+F000..F0FF.
    # These aliases are visible to the shaper but absent from Face.unicodes.
    symbols = hb.Set()
    symbols.add_range(0xF000, 0xF0FF)
    symbols &= chars
    if symbols:
        font = hb.Font(face)
        chars.update(cp & 255 for cp in symbols if font.get_nominal_glyph(cp & 255))
    return chars


def _faces(path, checksum, coverage=None):
    try:
        blob = open_blob(path)
        count = hb.Face(blob).count
        if not count:
            raise Failure("invalid_input", f"Cannot read font {path.name}")
        if count > 256:
            raise Failure("unsupported_feature", "Font collection exceeds 256 faces")
        records = []
        for i in range(count):
            face = hb.Face(blob, i)
            records.append(_face(face, path, checksum))
            if coverage is not None:
                coverage |= _coverage(face)
        return records
    except (hb.HarfBuzzError, OSError, ValueError, OverflowError, TypeError) as exc:
        raise Failure("invalid_input", f"Cannot read font {path.name}") from exc


def _snapshot(job):
    """Hash exactly the bytes we copy. Keep even large collections off the heap."""
    path, folder, index, expected = job
    temp = folder / f"{index:04}.tmp"
    checksum = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as src, temp.open("wb") as dst:
            if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                raise Failure("invalid_input", "Expected a regular font file")
            while data := src.read(512 * 1024):
                size += len(data)
                if size > expected:
                    raise Failure("invalid_input", "Font file changed during snapshot")
                checksum.update(data)
                dst.write(data)
    except OSError as exc:
        raise Failure("invalid_input", f"Cannot copy font {path.name}") from exc
    if size != expected:
        raise Failure("invalid_input", "Font file changed during snapshot")
    sha = checksum.hexdigest()
    copy = temp.rename(folder / f"{index:04}-{sha[:12]}{path.suffix.lower()}")
    return copy, sha


def _copies(paths, work):
    total, jobs = 0, []
    try:
        for i, path in enumerate(paths):
            if path.is_symlink() or not path.is_file():
                raise Failure("invalid_input", f"Expected a regular font file: {path.name}")
            size = path.stat().st_size
            if size > _MAX_FILE:
                raise Failure("unsupported_feature", "Font exceeds 128 MiB")
            total += size
            if total > _MAX_BYTES:
                raise Failure("unsupported_feature", "Fontset exceeds 1 GiB")
            jobs.append((path, work, i, size))
    except OSError as exc:
        raise Failure("invalid_input", "Cannot inspect the supplied fonts") from exc
    if total < _PARALLEL_BYTES or len(paths) == 1:
        return list(map(_snapshot, jobs))
    # Large collections can dominate startup. Hash independent streams
    # concurrently. Join all workers before parsing or removing the snapshot.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(_snapshot, jobs))


def _automatic(paths, requested, codepoints):
    """Keep preferred faces plus any installed alternatives that fill a gap."""
    preferred = {font_key(name) for name in PREFERRED.union(requested)}
    missing = hb.Set(codepoints)
    chosen, fallback = [], []
    for path in paths:
        try:
            if path.stat().st_size > _MAX_FILE:
                continue
            coverage = hb.Set() if missing else None
            records = _faces(path, "", coverage)
        except (Failure, OSError):
            continue
        if any(font_key(name) in preferred for f in records for name in (*f.families, f.postscript)):
            chosen.append(path)
            if coverage:
                missing -= coverage
        else:
            if coverage:
                coverage &= missing
            fallback.append((path, coverage))
    if not chosen:
        return [path for path, _ in fallback]
    # Wait until all preferred faces have contributed. Keep alternate styles
    # for the remaining characters, independent of file and directory order.
    if missing:
        for path, coverage in fallback:
            if not coverage:
                continue
            coverage &= missing
            if coverage:
                chosen.append(path)
    return chosen


@dataclass
class FontSet:
    path: Path
    manifest: dict
    faces: tuple[Face, ...]

    @property
    def id(self) -> str:
        return self.manifest["id"]

    @property
    def families(self) -> set[str]:
        return {n for file in self.manifest["files"] for n in file["families"]}

    @property
    def postscript(self) -> set[str]:
        return {n for file in self.manifest["files"] for n in file["postscript"]}

    @classmethod
    def create(cls, work: Path, directory: Path | None = None, expected: str | None = None,
               *, requested=(), codepoints=()):
        auto = directory is None
        paths = _automatic(discover(), requested, codepoints) if auto else list_fonts(directory)
        if len(paths) > 2048:
            raise Failure("unsupported_feature", "Fontset exceeds 2048 files")
        work.mkdir(exist_ok=False)
        files, faces = [], []
        for copy, checksum in _copies(paths, work):
            records = _faces(copy, checksum)
            if len(faces) + len(records) > _MAX_FACES:
                raise Failure("unsupported_feature", "Too many faces in fontset")
            families = sorted({name for f in records for name in f.families})
            faces.extend(records)
            files.append({"file": copy.name, "sha256": checksum, "families": families,
                          "postscript": sorted({f.postscript for f in records})})
        if not files:
            raise Failure("environment", "No usable fonts. Supply an explicit --fonts directory")
        identifier = font_id(file["sha256"] for file in files)
        if expected is not None and identifier != expected:
            raise Failure("invalid_input", "Fontset ID does not match the directory contents")
        # File names and directory iteration order do not participate in fontset IDs.
        faces.sort(key=lambda f: (f.checksum, f.index))
        return cls(work, {"schema": "docloop.fontset/1", "id": identifier, "files": files}, tuple(faces))
