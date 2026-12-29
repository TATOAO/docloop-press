"""Floating drawings must follow the projection of their host object mark."""

import struct
import unittest
from unittest.mock import patch

from legacydoc.model import Document
from legacydoc.stories import Shape
from tests.fixtures import _art, _cp, document
from tests.test_drawings import _grouped, _shape
from tests.test_layout import _story, render


def _textbox(host, toggle=None, *, header=False, private=False):
    """Put a top-and-bottom wrapped box across the first body line."""
    box = "Secret\r\r\r"
    entries, stories = {}, {}
    body = host + "\r"
    if header:
        body = "A\fB\r"
        stories["headers"], entries[11] = _story(("", host, "", "", "", ""))
    if private:
        # The outer result is private, including any nested field results.
        positions = [i for i, c in enumerate(host) if c in "\x13\x14\x15"]
        flags = {"\x13": 3, "\x14": 0xFF, "\x15": 0xC0}
        records = b"".join(bytes((ord(host[i]), flags[host[i]])) for i in positions[:-1])
        limit = _cp(stories.get("headers", body))
        entries[17 if header else 16] = (struct.pack(f"<{len(positions) + 1}I", *positions, limit)
                                         + records + b"\x15\xa0")
    stories["header_boxes" if header else "textboxes"] = box
    i = host.index("\x08")
    raw = len(body) + i if header else i
    chars = [(raw, b"")] if raw else []
    props = struct.pack("<HB", toggle, 1) if toggle else b""
    chars.append((raw + 1, b"\x55\x08\x01" + props))
    total = _cp(body + "".join(stories.values())) + 1
    entries[41 if header else 40] = struct.pack(
        "<IIIiiiiHI", _cp(host[:i]), total, 1026, 1800, 1440, 3800, 1840, 0x2A, 0)
    entries[50] = _art(0xF000, b"") + bytes([header]) + _art(0xF002, _shape(1026, 1, 0xA00))
    entries[58 if header else 56] = (struct.pack("<III", 0, len(box) - 1, len(box))
                                     + struct.pack("<IIHIII", 1, 0, 0, 0xFFFFFFFF, 1026, 0)
                                     + struct.pack("<IIHIII", 0, 0, 1, 0, 0, 0))
    return Document(document(body, chars=chars, entries=entries, stories=stories))


class AnchorVisibilityTests(unittest.TestCase):
    def assert_box(self, page, visible):
        self.assertEqual("Secret" in page.contents, visible)
        self.assertEqual(bool(page.rects), visible)
        self.assertEqual(bool(page.clips), visible)
        # A suppressed shape must release the 20 pt it would have excluded.
        self.assertEqual(page.runs[0][1], 100 if visible else 80)

    def test_object_mark_controls_paint_and_wrapping_in_each_revision_view(self):
        for lead in ("", "X😀"):
            for toggle, final, original in ((None, True, True), (0x083C, False, False),
                                            (0x0800, False, True), (0x0801, True, False)):
                with self.subTest(lead=lead, toggle=toggle):
                    doc = _textbox(lead + "\x08Amount", toggle)
                    before = doc.inspect("format")
                    self.assert_box(render(doc)[0], final)
                    self.assert_box(render(doc, "original")[0], original)
                    self.assertEqual(doc.inspect("format"), before)
                    host, child = doc.paragraphs()
                    self.assertEqual((host.text, child.text), (lead + "\ufffcAmount", "Secret"))

    def test_repeated_header_excludes_body_text_only_when_visible(self):
        deleted = _textbox("\x08", 0x0800, header=True)
        private = _textbox("\x13 REF x \x14\x08\x15", header=True, private=True)
        for view in ("original", "final"):
            for doc, visible in ((deleted, view == "original"), (private, False)):
                pages = render(doc, view)
                self.assertEqual(len(pages), 2)
                for page in pages:
                    self.assert_box(page, visible)

    def test_mixed_revisions_keep_only_the_corresponding_shape(self):
        old = b"\x55\x08\x01\x00\x08\x01"
        new = b"\x55\x08\x01\x01\x08\x01"
        doc = Document(document("\x08A\x08B\r", chars=[(1, old), (2, b""), (3, new)]))
        host, = doc.paragraphs()
        deleted = Shape(1, 0, (90, 72, 190, 92), 0x2A)
        inserted = Shape(2, 2, (90, 72, 190, 112), 0x2A)
        host.shapes.extend((deleted, inserted))
        for view, shape in (("final", inserted), ("original", deleted)):
            with patch("legacydoc.drawings.draw_shape") as draw:
                page, = render(doc, view)
                draw.assert_called_once_with(page, shape, 90, 72)
            self.assertEqual(page.contents, "AB")
            self.assertEqual(page.runs[0][1], shape.rect[3] + 8)

    def test_private_and_hidden_results_and_field_instructions(self):
        result = "A\x13 REF x \x14\x08\x15B"
        nested = "A\x13 REF x \x14\x13 REF y \x14\x08\x15\x15B"
        instruction = "A\x13 REF \x08 \x14B\x15"
        for doc, visible in ((_textbox(result), True), (_textbox(result, 0x0802), False),
                             (_textbox(result, private=True), False),
                             (_textbox(nested, private=True), False), (_textbox(instruction), False)):
            for view in ("final", "original"):
                page, = render(doc, view)
                self.assert_box(page, visible)
                self.assertEqual(page.contents, "ABSecret" if visible else "AB")

    def test_group_and_label_obey_the_shared_anchor(self):
        doc = Document(_grouped())
        host, child = doc.paragraphs()
        host.spans[0].char = {**host.spans[0].char, "hidden": True}
        with patch("legacydoc.drawings.draw_shape") as draw:
            page, = render(doc)
            draw.assert_not_called()
        self.assertEqual(page.contents, "Head")
        self.assertEqual((len(host.shapes), child.text), (2, "A"))
