"""Serialize a complete drawing surface to a reproducible PDF 1.7 file."""

from __future__ import annotations

import zlib
from io import BytesIO
from uuid import UUID

from PIL import Image

from .canvas import number
from .errors import Failure
from .files import PDF_LIMIT, digest
from .pdf_fonts import EmbeddedFont
from .shaping import _key, _substitute


class _PDF:
    def __init__(self):
        self.data = BytesIO(b"")
        self.data.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        self.offsets = [0, 0]  # Reserve 1 for the page tree.

    def add(self, data, obj=None):
        if obj is None:
            obj = len(self.offsets)
            self.offsets.append(0)
        self.offsets[obj] = self.data.tell()
        self.data.write(f"{obj} 0 obj\n".encode())
        self.data.write(data.encode("ascii") if isinstance(data, str) else data)
        self.data.write(b"\nendobj\n")
        if self.data.tell() > PDF_LIMIT:
            raise Failure("unsupported_feature", "Generated PDF exceeds 128 MiB")
        return f"{obj} 0 R"

    def stream(self, data, attrs="", *, compress=True):
        if compress:
            data = zlib.compress(data)
            attrs += " /Filter /FlateDecode"
        header = f"<< {attrs} /Length {len(data)} >>\nstream\n".encode()
        return self.add(header + data + b"\nendstream")

    def finish(self, pages):
        self.add(f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(pages)}] >>", 1)
        info = self.add("<< /Producer (DocLoop) /CreationDate (D:20000101000000Z) "
                        "/ModDate (D:20000101000000Z) >>")
        ident = digest(self.data.getbuffer())[:32]
        uid = UUID(hex=ident)
        xmp = (
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
            'xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/" '
            'xmp:CreateDate="2000-01-01T00:00:00Z" xmp:ModifyDate="2000-01-01T00:00:00Z" '
            'xmp:MetadataDate="2000-01-01T00:00:00Z" '
            f'xmpMM:DocumentID="uuid:{uid}" xmpMM:InstanceID="uuid:{uid}"/>'
            '</rdf:RDF></x:xmpmeta>'
        ).encode()
        metadata = self.stream(xmp, "/Type /Metadata /Subtype /XML", compress=False)
        root = self.add(f"<< /Type /Catalog /Pages 1 0 R /Metadata {metadata} >>")
        pos = self.data.tell()
        n = len(self.offsets)
        self.data.write(f"xref\n0 {n}\n0000000000 65535 f \n".encode())
        for offset in self.offsets[1:]:
            self.data.write(f"{offset:010} 00000 n \n".encode())
        self.data.write((f"trailer\n<< /Size {n} /Root {root} /Info {info} /ID [<{ident}><{ident}>] >>"
                         f"\nstartxref\n{pos}\n%%EOF\n").encode())
        return self.data.getvalue()


def _image(pdf, data):
    try:
        with Image.open(BytesIO(data), formats=("PNG", "JPEG", "BMP", "DIB", "TIFF")) as im:
            w, h = im.size
            if w * h > 32_000_000:
                raise Failure("unsupported_feature", "Image exceeds 32 megapixels")
            attrs = f"/Type /XObject /Subtype /Image /Width {w} /Height {h} /BitsPerComponent 8"
            rgb = attrs + " /ColorSpace /DeviceRGB"
            if im.format == "JPEG" and im.mode in ("RGB", "L"):
                space = "DeviceRGB" if im.mode == "RGB" else "DeviceGray"
                return pdf.stream(data, attrs + f" /ColorSpace /{space} /Filter /DCTDecode", compress=False)
            if "A" in im.getbands() or "transparency" in im.info:
                alpha = im.convert("RGBA").getchannel("A").tobytes()
                rgb += " /SMask " + pdf.stream(alpha, attrs + " /ColorSpace /DeviceGray")
            return pdf.stream(im.convert("RGB").tobytes(), rgb)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise Failure("invalid_input", "Could not decode an embedded picture") from exc


def _fonts(pdf, canvas):
    fonts, substitutions, missing = {}, {}, set()
    canvas.requested_fonts.clear()
    for page in canvas.pages:
        for command in page.commands:
            if isinstance(command, str) or command[0] != "text":
                continue
            run = command[3]
            canvas.requested_fonts.add(run.requested)
            if run.face not in fonts:
                fonts[run.face] = EmbeddedFont(run.face, canvas.shaper.font(run.face), len(fonts))
            fonts[run.face].add(run)
            if _substitute(run.requested, run.face):
                substitutions.setdefault(run.requested, set()).add(run.face.postscript)
            for glyph in run.glyphs:
                if not glyph.gid:
                    missing.update(glyph.text)
    for font in fonts.values():
        font.embed(pdf)
    warnings = []
    if substitutions:
        names = sorted(substitutions)
        absent = [name for name in names if _key(name) not in canvas.shaper.names]
        used = sorted({f.postscript for f in fonts})
        warnings.append({
            "code": "environment", "feature": "x-docloop-doc.font_substitution",
            "count": len(names),
            "message": f"Substituted {', '.join(names)}. Embedded faces: {', '.join(used)}",
            "details": {"missing": absent, "embedded": used,
                        "substitutions": {k: sorted(substitutions[k]) for k in names}},
        })
    if missing:
        warnings.append({
            "code": "environment", "feature": "x-docloop-doc.missing_glyphs", "count": len(missing),
            "message": f"No supplied font covers {len(missing)} distinct character(s).",
            "details": {"codepoints": [f"U+{ord(c):04X}" for c in sorted(missing)]},
        })
    # Page selection may differ on subsequent exports of the same canvas.
    features = {"x-docloop-doc.font_substitution", "x-docloop-doc.missing_glyphs"}
    canvas.warnings[:] = [w for w in canvas.warnings if w.get("feature") not in features]
    canvas.warnings.extend(warnings)
    return fonts


def write_pdf(canvas):
    if not canvas.pages:
        raise Failure("invalid_input", "Cannot emit an empty PDF")
    pdf = _PDF()
    fonts = _fonts(pdf, canvas)
    images, states, pages = {}, {}, []
    for page in canvas.pages:
        ops, faces, pics, alpha = [], {}, {}, {}
        for command in page.commands:
            if isinstance(command, str):
                ops.append(command)
            elif command[0] == "image":
                _, x, y, w, h, data = command
                if data not in images:
                    images[data] = (f"Im{len(images)}", _image(pdf, data))
                name, ref = images[data]
                pics[name] = ref
                ops.append(f"q {number(w)} 0 0 {number(h)} {number(x)} {number(y)} cm /{name} Do Q")
            elif command[0] == "opacity":
                _, fill, stroke = command
                if command not in states:
                    ref = pdf.add(f"<< /Type /ExtGState /ca {number(fill)} /CA {number(stroke)} >>")
                    states[command] = f"GS{len(states)}", ref
                name, ref = states[command]
                alpha[name] = ref
                ops.append(f"q /{name} gs")
            else:
                _, x, y, run, rgb = command
                font = fonts[run.face]
                faces[font.name] = font.ref
                ops.append(font.draw(x, y, run, rgb))
        resources = []
        for label, entries in (("Font", faces), ("XObject", pics), ("ExtGState", alpha)):
            if entries:
                items = " ".join(f"/{name} {ref}" for name, ref in entries.items())
                resources.append(f"/{label} << {items} >>")
        contents = pdf.stream("\n".join(ops).encode())
        pages.append(pdf.add(f"<< /Type /Page /Parent 1 0 R /Resources << {' '.join(resources)} >> "
                             f"/MediaBox [0 0 {number(page.width)} {number(page.height)}] "
                             f"/Contents {contents} >>"))
    return pdf.finish(pages)
