"""Synthetic, public-domain shapes for offline font/PDF tests."""

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen


def write_font(path, family="Fixture", *, bold=False, italic=False, fs_type=0,
               codepoints=range(32, 127)):
    """Build a font with reproducible metrics and distinguishable glyphs."""
    names = {cp: f"uni{cp:04X}" for cp in codepoints}
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder([".notdef", *names.values()])
    builder.setupCharacterMap(names)
    outlines, metrics = {}, {}
    for cp, name in {0: ".notdef", **names}.items():
        width = 250 if cp == 32 else 1000 if cp >= 0x3000 else 500
        pen = TTGlyphPen(None)
        if cp != 32:
            # Stems with varied lengths make raster equality checks meaningful.
            for i in range(3):
                x = 30 + (width - 60) * i // 3
                height = 220 + ((cp >> (3 * i)) & 7) * 70
                pen.moveTo((x, 0))
                pen.lineTo((x, height))
                pen.lineTo((x + width // 5, height))
                pen.lineTo((x + width // 5, 0))
                pen.closePath()
        outlines[name] = pen.glyph()
        metrics[name] = width, 0 if cp == 32 else 30
    builder.setupGlyf(outlines)
    builder.setupHorizontalMetrics(metrics)
    builder.setupHorizontalHeader(ascent=800, descent=-200, lineGap=0)
    style = (("Bold" if bold else "") + ("Italic" if italic else "")) or "Regular"
    builder.setupNameTable({
        "familyName": family, "styleName": style, "fullName": family + " " + style,
        "psName": family.replace(" ", "") + "-" + style,
    })
    builder.setupOS2(
        usWeightClass=700 if bold else 400, fsType=fs_type,
        fsSelection=(32 * bold + italic) or 64,
        sTypoAscender=800, sTypoDescender=-200,
        usWinAscent=800, usWinDescent=200,
    )
    builder.setupPost()
    builder.font["head"].macStyle = bold + 2 * italic
    builder.font["head"].created = builder.font["head"].modified = 3029529600
    builder.save(path)
