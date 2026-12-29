"""Reduced OfficeArt drawings. No third-party documents, images or fonts."""

import struct
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pypdfium2
from PIL import Image

from legacydoc import drawings
from legacydoc.canvas import Canvas
from legacydoc.errors import Failure
from legacydoc.fonts import FontSet
from legacydoc.layout import paginate
from legacydoc.model import Document
from legacydoc.save import rewrite
from legacydoc.stories import Shape
from tests.fixtures import _art, document
from tests.font_fixture import write_font


def _shape(spid, kind, flags, *atoms):
    fsp = _art(0xF00A, struct.pack("<II", spid, flags), kind, 2)
    return _art(0xF004, fsp + b"".join(atoms))


def _properties(*items, tertiary=False):
    data, extra = b"", b""
    for key, value in items:
        if isinstance(value, bytes):
            extra += value
            key, value = key | 0x8000, len(value)
        data += struct.pack("<HI", key, value)
    return _art(0xF122 if tertiary else 0xF00B, data + extra, len(items), 3)


def _drawing(shapes, options=b""):
    root = _shape(1024, 0, 5, _art(0xF009, bytes(16), 0, 1))
    return _art(0xF000, options) + b"\0" + _art(0xF002, _art(0xF003, root + shapes))


def _box(kind, *coords):
    return _art(kind, struct.pack("<4i", *coords), 0, int(kind == 0xF009))


def _grouped():
    # Nested groups have independent origins, unit systems and aspect ratios.
    # Only the outer group owns a PlcSpa. The innermost textbox owns the text.
    frame = _shape(1026, 0, 0x201, _box(0xF009, 100, -50, 300, 150))
    oval = _shape(1027, 3, 0xA02, _box(0xF00F, 100, -50, 300, 150),
                  _properties((0x181, 0x00FF00)))
    child = _shape(1028, 0, 0x203, _box(0xF009, 0, 0, 200, 100),
                   _box(0xF00F, 130, -30, 290, 130))
    box = _shape(1029, 202, 0xA02, _box(0xF00F, 25, 5, 175, 80),
                 _properties((0x80, 65536), (0x81, 12700), (0x87, 4),
                             (0x181, 0xFF), (0x1FF, 0x80000)),
                 _properties((0x1FF, 0x400000), tertiary=True))
    nested = _art(0xF003, frame + oval + _art(0xF003, child + box))
    entries = {
        40: struct.pack("<IIIiiiiHI", 0, 11, 1026, 200, 400, 2200, 2400, 0x74, 0),
        50: _drawing(nested),
        56: struct.pack("<III", 0, 3, 4)
            + struct.pack("<IIHIII", 1, 0, 0, 0xFFFFFFFF, 1029, 0)
            + struct.pack("<IIHIII", 0, 0, 1, 0, 0, 0),
    }
    return document("\x08Head\r", chars=[(1, b"\x55\x08\x01")],
                    stories={"textboxes": "A\r\r\r"}, entries=entries)


def _png(color):
    out = BytesIO()
    image = Image.new("RGB", (4, 4), "white")
    image.paste(color, (2, 0, 4, 4))
    image.save(out, "PNG")
    return out.getvalue()


def _blip(png):
    return _art(0xF01E, bytes(32) + b"\xff" + png, 0x6E1, 0)


def _entry(blip, *, delay=None):
    name = "Logo\0".encode("utf-16-le")
    header = struct.pack("<BB16sHIII4B", 6, 6, bytes(16), 255, len(blip), 1,
                         delay or 0, 0, len(name), 0, 0)
    return _art(0xF007, header + name + (blip if delay is None else b""), 6, 2)


def _picture_data(blip, *, delay=None, pib=(0x4104, 1)):
    shape = _shape(1026, 75, 0xA00, _properties((0x102, 32768), pib))
    filename = b"missing-picture.png"
    contents = bytes([len(filename)]) + filename + shape + _entry(blip, delay=delay)
    head = bytearray(68)
    struct.pack_into("<IHH", head, 0, len(head) + len(contents), 68, 102)
    struct.pack_into("<hhHH", head, 28, 1600, 400, 500, 1500)
    return b"pad" + head + contents


def _inline(blip, *, delay=None):
    # Inline BLIPs ignore the complex bit and length on pib.
    data = _picture_data(blip, delay=delay, pib=(0xC104, 0xFFFF))
    word = bytes(delay) + blip if delay is not None else b""
    binary = SimpleNamespace(word=word, data=data)
    warnings = []
    return SimpleNamespace(binary=binary, _pictures=drawings.Pictures(binary, warnings),
                           warnings=warnings)


def _surface():
    return Canvas(FontSet(Path(), {}, ())).page(144, 144)


def _figure(kind, rect, *props, flags=0xA00):
    data = _drawing(_shape(1027, kind, flags, _properties(*props)))
    shape = Shape(1027, 0, rect, 0x74)
    page = _surface()
    drawings.attach(SimpleNamespace(word=b"", entry=lambda _: data), [shape], page.canvas.warnings)
    drawings.draw_shape(page, shape, *rect[:2])
    return shape, page


def _pixels(page):
    with pypdfium2.PdfDocument(page.canvas.pdf()) as pdf:
        return pdf[0].render(scale=1).to_pil().convert("RGB")


def _render(doc):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        write_font(root / "font.ttf", "Times New Roman")
        canvas = Canvas(FontSet.create(root / "fonts", root))
        paginate(doc, canvas)
        return canvas.pdf()


class DrawingTests(unittest.TestCase):
    def test_nested_text_uses_parent_anchor_and_both_coordinate_systems(self):
        doc = Document(_grouped())
        self.assertEqual(doc.warnings, [])
        host, label = list(doc.paragraphs())
        self.assertEqual(label.text, "A")
        self.assertEqual(label.path, host.path + "/txbx[0]/p[0]")
        parent, box = host.shapes
        self.assertEqual((parent.anchor, parent.flags), (box.anchor, box.flags))
        self.assertEqual(box.rect, (35, 34, 95, 94))
        self.assertLess(parent.art.z, box.art.z)
        self.assertTrue(drawings.centered(box))
        self.assertTrue(drawings.rectangular_textbox(box))
        self.assertTrue(drawings.layout_in_cell(box))
        self.assertEqual(drawings.textbox(box), (1, 3.6, 7.2, 3.6, 1))
        self.assertFalse(box.art.flag(0x1FF, 8, True))
        page = _surface()
        drawings.draw_shape(page, parent, 10, 20)
        self.assertEqual(_pixels(page).getpixel((50, 50)), (0, 255, 0))
        drawings.draw_shape(page, box, 35, 34)
        self.assertEqual(_pixels(page).getpixel((50, 50)), (255, 0, 0))

    def test_grouped_text_is_searchable_once_inside_its_painted_box(self):
        doc = Document(_grouped(), editing=True)
        host, label = doc.paragraphs()
        edited, _ = rewrite(doc, label.start, label.end, "ABC")
        reopened = Document(edited)
        self.assertEqual(next(reopened.paragraphs()).objects, host.objects)
        with pypdfium2.PdfDocument(_render(reopened)) as pdf:
            self.assertEqual(len(pdf), 1)
            page = pdf[0]
            text = page.get_textpage()
            contents = text.get_text_bounded()
            self.assertCountEqual(contents.split(), ["Head", "ABC"])
            x, y, right, top = text.get_charbox(contents.index("A"))
            pixels = page.render(scale=1).to_pil().convert("RGB")
            bottom = int(page.get_height() - y)
            self.assertEqual(pixels.getpixel((int(x - 3), bottom)), (255, 0, 0))
            # The automatic foreground should lighten the dark red fill.
            glyph = pixels.crop((int(x), int(page.get_height() - top), int(right), bottom))
            self.assertGreater(glyph.getextrema()[1][1], 80)

    def test_data_stream_picture_survives_a_length_changing_text_edit(self):
        data = _picture_data(_blip(_png("blue")))
        special = struct.pack("<HBHI", 0x0855, 1, 0x6A03, 3)
        raw = document("memo\x01\r", chars=[(4, b""), (5, special)], data=data)
        doc = Document(raw, editing=True)
        old = next(doc.paragraphs()).objects[0]
        self.assertEqual(old["offset"], 4)
        edited, _ = rewrite(doc, 0, 4, "before image")
        reopened = Document(edited)
        block = reopened.inspect()["stories"][0]["blocks"][0]
        self.assertEqual(block["text"], "before image\ufffc")
        self.assertEqual(block["x-docloop-doc.objects"], [{**old, "offset": 12}])
        with pypdfium2.PdfDocument(_render(reopened)) as pdf:
            page = pdf[0]
            self.assertEqual(page.get_textpage().get_text_bounded(), "before image")
            image, = page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_IMAGE])
            _, _, right, top = image.get_bounds()
            pixels = page.render(scale=1).to_pil().convert("RGB")
            self.assertEqual(pixels.getpixel((int(right - 4), int(page.get_height() - top + 4))),
                             (0, 0, 255))

    def test_child_rotates_about_group_center_and_inherits_parent_alignment(self):
        frame = _shape(1030, 0, 0x201, _box(0xF009, 0, 0, 100, 100),
                       _properties((4, 90 << 16), (0x38F, 2), (0x390, 3), (0x391, 3),
                                   (0x3BF, 0x80000000)))
        box = _shape(1031, 202, 0xA02, _box(0xF00F, 0, 0, 50, 25))
        binary = SimpleNamespace(word=b"", entry=lambda _: _drawing(_art(0xF003, frame + box)))
        owner = Shape(1030, 1, (20, 20, 60, 100), 0x54)
        child = Shape(1031, -1, (), 0, (0, 2))
        drawings.attach(binary, [owner, child], [])
        self.assertTrue(drawings.grouped(child))
        self.assertTrue(drawings.character_relative(child))
        self.assertFalse(drawings.layout_in_cell(child))
        self.assertEqual(drawings.placement(child), (2, 3, 9, 0, 9, 0))
        self.assertEqual(drawings.reference(child), (owner.rect, 30, 0))
        self.assertEqual(child.rect, (50, 20, 60, 60))
        with drawings.text_frame(_surface(), child, 50, 20) as bounds:
            self.assertEqual(bounds, (35, 35, 40, 10))

    def test_quarter_turn_exchanges_flip_axes_for_vertical_connector(self):
        _, page = _figure(34, (50, 20, 50, 90), (4, 90 << 16), (0x1D1, 1),
                          (0x1CB, 25400), flags=0xB40)
        pixels = _pixels(page)
        self.assertEqual(pixels.getpixel((48, 85)), (0, 0, 0))
        self.assertEqual(pixels.getpixel((48, 24)), (255, 255, 255))

    def test_diamond_opacity_and_displaced_shadow(self):
        _, page = _figure(110, (20, 20, 100, 100), (0x181, 0xFF), (0x182, 32768),
                          (0x1FF, 0x80000), (0x23F, 0x20002), (0x205, 127000), (0x206, 127000))
        pixels = _pixels(page)
        self.assertIn(pixels.getpixel((60, 26)), [(255, 127, 127), (255, 128, 128)])
        self.assertEqual(pixels.getpixel((104, 68)), (128, 128, 128))
        self.assertEqual(pixels.getpixel((21, 21)), (255, 255, 255))

    def test_freeform_cubic_and_its_inner_text_rectangle(self):
        points = struct.pack("<3H10h", 5, 5, 0xFFF0, 0, 21600, 0, 0, 21600, 0,
                             21600, 21600, 0, 21600)
        segments = struct.pack("<8H", 5, 5, 2, 0x4000, 0x2001, 1, 0x6001, 0x8000)
        text = struct.pack("<3H4i", 1, 1, 16, 5400, 10800, 16200, 21600)
        obj, page = _figure(0, (20, 20, 100, 100), (0x145, points), (0x146, segments),
                            (0x157, text), (0x181, 0xFF0000))
        self.assertEqual(drawings.textbox(obj), (27.2, 43.6, 27.2, 3.6, 0))
        self.assertFalse(drawings.rectangular_textbox(obj))
        self.assertEqual(page.canvas.warnings, [])
        pixels = _pixels(page)
        self.assertEqual(pixels.getpixel((60, 60)), (0, 0, 255))
        self.assertEqual(pixels.getpixel((40, 24)), (255, 255, 255))
        with self.assertRaisesRegex(Failure, "Truncated OfficeArt array"):
            _figure(0, (20, 20, 100, 100), (0x145, points[:-1]))

    def test_inline_picmid_scale_embedded_name_two_uids_and_crop(self):
        doc = _inline(_blip(_png("blue")))
        char = {"object_offset": 3}
        pic = drawings.inline(doc, char)
        self.assertIs(pic, drawings.inline(doc, char))
        self.assertEqual((pic.width, pic.height), (40, 30))
        self.assertEqual(doc.warnings, [])
        page = _surface()
        pic.draw(page, 30, 20)
        image = _pixels(page)
        self.assertEqual(image.getpixel((36, 31)), (0, 0, 255))
        self.assertEqual(image.getpixel((28, 31)), (255, 255, 255))
        self.assertEqual(image.getpixel((66, 51)), (255, 255, 255))
        other = drawings.inline(_inline(_blip(_png("green"))), char)
        self.assertNotEqual(drawings.signature(pic), drawings.signature(other))

    def test_delayed_inline_picture_hash_includes_data_outside_the_picf(self):
        red, blue = _png("red"), _png("blue")
        size = max(len(red), len(blue))
        one, two = [_inline(_blip(data.ljust(size, b"\0")), delay=71) for data in (red, blue)]
        self.assertEqual(one.binary.data, two.binary.data)
        char = {"object_offset": 3}
        self.assertNotEqual(drawings.signature(drawings.inline(one, char)),
                            drawings.signature(drawings.inline(two, char)))

    def test_single_uid_raster_formats(self):
        for fmt, kind, instance in (("JPEG", 0xF01D, 0x46A), ("DIB", 0xF01F, 0x7A8),
                                    ("TIFF", 0xF029, 0x6E4)):
            with self.subTest(fmt=fmt):
                data = BytesIO()
                Image.new("RGB", (4, 4), "red").save(data, fmt)
                doc = _inline(_art(kind, bytes(16) + b"\xff" + data.getvalue(), instance, 0))
                page = _surface()
                drawings.inline(doc, {"object_offset": 3}).draw(page, 30, 20)
                red, green, blue = _pixels(page).getpixel((45, 30))
                self.assertGreater(red, 250)
                self.assertLess(max(green, blue), 5)

    def test_delayed_floating_picture_uses_word_document_and_hashes_actual_bytes(self):
        def read(color):
            blob = _blip(_png(color))
            options = _art(0xF001, _entry(blob, delay=71), 1)
            pic = _shape(1027, 75, 0xA40, _properties((0x4104, 1)))
            data = _drawing(pic, options)
            binary = SimpleNamespace(word=bytes(71) + blob, entry=lambda i: data if i == 50 else b"")
            shape = Shape(1027, 0, (0, 0, 40, 40), 0x74)
            warnings = []
            drawings.attach(binary, [shape], warnings)
            self.assertEqual(warnings, [])
            return shape

        red, blue = read("red"), read("blue")
        self.assertNotEqual(drawings.signature(red), drawings.signature(blue))
        page = _surface()
        drawings.draw_shape(page, blue, 10, 5)
        pixels = _pixels(page)
        self.assertEqual(pixels.getpixel((13, 20)), (0, 0, 255))
        self.assertEqual(pixels.getpixel((43, 20)), (255, 255, 255))

    def test_unsupported_image_keeps_dimensions_and_warns(self):
        doc = _inline(_art(0xF01B, b"unsupported", 0x216, 0))
        pic = drawings.inline(doc, {"object_offset": 3})
        self.assertEqual((pic.width, pic.height), (40, 30))
        self.assertTrue(drawings.signature(pic)["sha256"])
        self.assertEqual(doc.warnings[0]["code"], "unsupported_feature")

    def test_truncated_objects_and_bad_offsets_fail_before_drawing(self):
        for offset in (-1, 4, 50000):
            with self.subTest(offset=offset), self.assertRaises(Failure):
                drawings.inline(_inline(_blip(_png("blue"))), {"object_offset": offset})
        doc = _inline(_blip(_png("blue"))[:-1])
        with self.assertRaisesRegex(Failure, "OfficeArt record"):
            drawings.inline(doc, {"object_offset": 3})
        bad = _shape(1027, 1, 0xA00, _properties((0x8380, 80)))
        binary = SimpleNamespace(word=b"", entry=lambda _: _drawing(bad))
        with self.assertRaisesRegex(Failure, "complex OfficeArt property"):
            drawings.attach(binary, [Shape(1027, 0, (0, 0, 1, 1), 0)], [])
