"""Page layout from synthetic binary Word documents with known font metrics."""

import struct
import unittest
from contextlib import nullcontext

from legacydoc.errors import Failure
from legacydoc.layout import paginate
from legacydoc.model import Document
from legacydoc.stories import BODY, Shape
from tests.fixtures import controls, document, textbox


class Page:
    def __init__(self, width, height):
        self.width, self.height = width, height
        self.runs, self.lines, self.rects, self.clips = [], [], [], []
        self.rotations = []

    def text(self, x, y, text, char):
        self.runs.append((x, y, text))

    def line(self, x1, y1, x2, y2, width=.5, color="000000"):
        self.lines.append((x1, y1, x2, y2, width, color))

    def rect(self, x, y, width, height, fill=None, stroke=None, line_width=.5):
        self.rects.append((x, y, width, height, fill))

    def clip(self, x, y, width, height):
        self.clips.append((x, y, width, height))
        return nullcontext()

    def background(self, fill):
        return nullcontext()

    def rotate(self, angle, x, y):
        self.rotations.append((angle, x, y))
        return nullcontext()

    @property
    def contents(self):
        return "".join(t for x, y, t in self.runs)


class Canvas:
    def __init__(self):
        self.pages = []
        self.warnings = []

    def page(self, width, height):
        page = Page(width, height)
        self.pages.append(page)
        return page

    def metrics(self, text, char):
        return 8, 2, 10

    def measure(self, text, char):
        return 5 * len(text)

    def advances(self, text, char):
        return [5] * len(text)


def render(doc, view="final"):
    canvas = Canvas()
    count = paginate(doc, canvas, view=view)
    assert count == len(canvas.pages)
    return canvas.pages


def short_page(doc, height):
    doc.sections[0].update(page_width_pt=160, page_height_pt=height + 20,
                           margin_left_pt=20, margin_right_pt=10, margin_bottom_pt=10, margin_top_pt=10)
    return doc


def _story(slots):
    text, positions = "", [0] * 7
    for slot in slots:
        text += slot + "\r\r" if slot else ""
        positions.append(len(text))
    return text, struct.pack("<14I", *positions, len(text) + 1)


class LayoutTests(unittest.TestCase):
    def test_column_and_manual_page_breaks_do_not_add_lines(self):
        doc = short_page(Document(document("A\x0eB\fC\r")), 20)
        doc.sections[0].update(columns=2, column_gap_pt=10, column_widths_pt=[30, 90])
        first, second = render(doc)
        self.assertEqual(first.runs, [(20, 18, "A"), (60, 18, "B")])
        self.assertEqual(second.runs, [(20, 18, "C")])

    def test_leading_page_break_carries_unconsumed_space_before(self):
        for flag, after, baseline in ((0, 0, 87), (0, 5, 82), (4, 0, 80)):
            dop = bytearray(500)
            dop[8] = flag
            doc = Document(document("A\r\fB\r", entries={31: dop}))
            a, b = doc.stories[BODY]
            a.para["space_after_pt"], b.para["space_before_pt"] = after, 7
            first, second = render(doc)
            self.assertEqual(first.contents, "A")
            self.assertEqual(second.runs, [(90, baseline, "B")])

    def test_new_section_discounts_spacing_on_preceding_mark(self):
        text = "A\fB\r"
        sed = struct.pack("<HIHI", 0, 0xFFFFFFFF, 0, 0xFFFFFFFF)
        doc = Document(document(text, entries={6: struct.pack("<III", 0, 2, len(text)) + sed * 2}))
        a, b = doc.stories[BODY]
        a.para["space_after_pt"], b.para["space_before_pt"] = 3, 7
        first, second = render(doc)
        self.assertEqual(first.contents, "A")
        self.assertEqual(second.runs, [(90, 84, "B")])

    def test_unequal_columns_rebreak_the_continuation_only(self):
        doc = short_page(Document(document("abcde fghij klmno\r")), 10)
        doc.sections[0].update(columns=2, column_gap_pt=10, column_widths_pt=[30, 90])
        p = doc.stories[BODY][0]
        p.para["widow_control"] = False
        page, = render(doc)
        self.assertEqual(page.runs, [(20, 18, "abcde "), (60, 18, "fghij klmno")])

    def test_page_fields_in_a_split_paragraph_use_their_final_page(self):
        counter = "\x13PAGE\x140\x15"
        total = "\x13NUMPAGES\x140\x15"
        doc = Document(document(f"{counter}/{total}\f{counter}/{total}\r"))
        doc.sections[0]["page_number_start"] = 9
        self.assertEqual([page.contents for page in render(doc)], ["9/2", "10/2"])

    def test_identical_paragraph_borders_join_without_a_double_seam(self):
        edge = b"\x08\x01\x00\x01"
        props = bytes(2) + b"".join(struct.pack("<H", 0x6424 + side) + edge for side in range(4))
        doc = Document(document("A\rB\rC\r", paras=[(4, props)]))
        page, = render(doc)
        self.assertEqual(page.runs, [(90, 82, "A"), (90, 92, "B"), (90, 104, "C")])
        horizontal = [y1 for x1, y1, x2, y2, width, color in page.lines if y1 == y2]
        self.assertEqual(horizontal, [72.5, 95.5])

    def test_odd_section_pads_and_restarts_page_number(self):
        text = "A\r\fB \x13 PAGE \x140\x15\r"
        sed = struct.pack("<HIHI", 0, 0xFFFFFFFF, 0, 0xFFFFFFFF)
        doc = short_page(Document(document(text, entries={
            6: struct.pack("<III", 0, 3, len(text)) + sed * 2,
        })), 10)
        doc.sections[1].update({"break": 4, "page_number_start": 12})
        first, blank, new = render(doc)
        self.assertEqual((first.contents, blank.contents, new.contents), ("A", "", "B 12"))

    def test_continuous_section_starts_both_columns_below_the_title(self):
        text = "Title\fA\x0eB\r"
        sed = struct.pack("<HIHI", 0, 0xFFFFFFFF, 0, 0xFFFFFFFF)
        doc = short_page(Document(document(text, entries={
            6: struct.pack("<III", 0, 6, len(text)) + sed * 2,
        })), 70)
        doc.sections[1] = {**doc.sections[0], "index": 1, "break": 0, "columns": 2, "column_gap_pt": 10}
        page, = render(doc)
        self.assertEqual(page.runs, [(20, 18, "Title"), (20, 28, "A"), (90, 28, "B")])

    def test_running_story_slots_mirrored_margins_and_pagination_fields(self):
        story, positions = _story(("even", "odd", "", "\x13PAGE\x140\x15/\x13NUMPAGES\x140\x15", "first", ""))
        flags = bytearray(500)
        flags[0], flags[6] = 1, 32
        data = document("A\fB\fC\r", entries={11: positions, 31: flags}, stories={"headers": story})
        doc = short_page(Document(data), 50)
        doc.sections[0].update(different_first_page=True, header_distance_pt=5, footer_distance_pt=4)
        first, even, odd = render(doc)
        self.assertEqual((first.contents, even.contents, odd.contents), ("firstA", "evenB", "odd3/3C"))
        self.assertEqual(first.runs[1][:2], (20, 23))
        self.assertEqual(even.runs[1][:2], (10, 23))
        self.assertEqual(odd.runs[1][:2], (20, 64))
        self.assertEqual(render(doc)[-1].runs, odd.runs)

    def test_keep_with_next_chain_and_contextual_spacing(self):
        doc = short_page(Document(document("A\rB\rC\rD\r")), 30)
        _, b, c, _ = doc.stories[BODY]
        b.para.update(keep_with_next=True, space_after_pt=5, contextual_spacing=True)
        c.para.update(keep_with_next=True, space_before_pt=3, contextual_spacing=True)
        first, second = render(doc)
        self.assertEqual((first.contents, second.contents), ("A", "BCD"))
        self.assertEqual([y for x, y, text in second.runs], [18, 28, 38])

    def test_widow_control_moves_two_lines(self):
        doc = short_page(Document(document("A\vB\vC\vD\r")), 30)
        p, = doc.stories[BODY]
        p.para["widow_control"] = True
        self.assertEqual([page.contents for page in render(doc)], ["AB", "CD"])
        p.para["widow_control"] = False
        self.assertEqual([page.contents for page in render(doc)], ["ABC", "D"])

    def test_final_multiple_spacing_is_not_an_extra_line(self):
        doc = short_page(Document(document("A\vB\vC\r")), 40)
        p, = doc.stories[BODY]
        p.para["line_spacing"] = {"rule": "multiple", "value": 1.5}
        page, = render(doc)
        self.assertEqual(page.runs, [(20, 18, "A"), (20, 33, "B"), (20, 48, "C")])

    def test_fixed_and_collapsing_adjacent_margins(self):
        for flag, distance in ((0, 7), (4, 12)):
            dop = bytearray(544)
            dop[512] = flag
            doc = Document(document("A\rB\r", entries={31: dop}))
            a, b = doc.stories[BODY]
            a.para["space_after_pt"], b.para["space_before_pt"] = 7, 5
            page, = render(doc)
            self.assertEqual(page.runs[-1][1], 90 + distance)

    def test_footnote_reserves_room_on_its_reference_page(self):
        text = "A\rB\rC\x02\r"
        data = document(text, stories={"footnotes": "Note\r\r"}, entries={
            2: struct.pack("<IIH", 5, len(text) + 1, 1), 3: struct.pack("<III", 0, 5, 6),
        })
        first, second = render(short_page(Document(data), 30))
        self.assertEqual((first.contents, second.contents), ("AB", "C1Note"))
        self.assertEqual(second.runs[-1], (20, 38, "Note"))
        self.assertEqual(len(second.lines), 1)

    def test_custom_note_separator_and_shared_margins(self):
        text = "A\x02B\x02\r"
        for marker in ("Notes", "\x03"):
            story = marker + "\r\r"
            last = len(story)
            entries = {
                2: struct.pack("<IIIHH", 1, 3, len(text) + 1, 1, 1),
                3: struct.pack("<IIII", 0, 4, 8, 9),
                11: struct.pack("<14I", 0, *([last] * 12), last + 1),
            }
            stories = {"footnotes": "One\rTwo\r\r", "headers": story}
            doc = Document(document(text, stories=stories, entries=entries))
            for name, blocks in doc.stories.items():
                if "footnotes" in name:
                    blocks[0].para.update(space_before_pt=3, space_after_pt=4)
            page, = render(short_page(doc, 60))
            self.assertEqual(page.runs[-2:], [(20, 50, "One"), (20, 64, "Two")])
            if marker == "Notes":
                self.assertEqual(page.runs[1], (20, 36, "Notes"))
                self.assertFalse(page.lines)
            else:
                self.assertEqual(page.lines[0][:4], (20, 34, 150, 34))

    def test_long_footnote_continues_without_repeating_or_losing_lines(self):
        text, note = "A\x02\r", "a\vb\vc\vd\ve\vf\r"
        data = document(text, stories={"footnotes": note + "\r"}, entries={
            2: struct.pack("<IIH", 1, len(text) + 1, 1),
            3: struct.pack("<III", 0, len(note), len(note) + 1),
        })
        pages = render(short_page(Document(data), 37))
        self.assertEqual([p.contents for p in pages], ["A1ab", "cde", "f"])
        self.assertTrue(all(10 < y <= 47 for p in pages for x, y, text in p.runs))

    def test_endnote_is_emitted_once_after_the_body(self):
        text = "A\x02\rB\r"
        data = document(text, stories={"endnotes": "Note\r\r"}, entries={
            46: struct.pack("<IIH", 1, len(text) + 1, 1), 47: struct.pack("<III", 0, 5, 6),
        })
        page, = render(short_page(Document(data), 30))
        self.assertEqual(page.runs, [(20, 18, "A1"), (20, 28, "B"), (20, 38, "Note")])

    def test_a_top_bottom_object_clears_only_overlapping_lines(self):
        doc = short_page(Document(document("A\vB\rC\r")), 100)
        p = doc.stories[BODY][0]
        p.shapes.append(Shape(1, p.start, (20, 10, 80, 50), 2 << 1 | 2 << 3 | 1 << 5))
        page, = render(doc)
        self.assertEqual(page.runs, [(20, 18, "A"), (20, 68, "B"), (20, 78, "C")])

    def test_side_wrap_releases_the_text_width_below_a_picture(self):
        text = "aaaaa bbbbb ccccc ddddd eeeee fffff"
        doc = short_page(Document(document(text + "\r")), 100)
        p = doc.stories[BODY][0]
        p.shapes.append(Shape(1, p.start, (0, 0, 50, 10), 2 << 1 | 2 << 3 | 2 << 5))
        page, = render(doc)
        self.assertEqual(page.runs, [(79, 18, "aaaaa bbbbb "), (20, 28, "ccccc ddddd eeeee fffff")])
        self.assertEqual(page.contents, text)

    def test_header_logo_wraps_body_before_first_line_indent(self):
        story, positions = _story(("", "Logo", "", "", "", ""))
        doc = short_page(Document(document("A\r", entries={11: positions}, stories={"headers": story})), 100)
        doc.sections[0]["header_distance_pt"] = 0
        p = doc.stories[BODY][0]
        p.para.update(indent_left_pt=10, indent_first_line_pt=4)
        header = doc.stories["word/header1.xml"][0]
        header.shapes.append(Shape(1, header.start, (0, 0, 50, 20), 1 << 1 | 1 << 3 | 2 << 5))
        page, = render(doc)
        self.assertEqual(page.runs[-1], (63, 18, "A"))

    def test_revision_view_and_textbox_labels(self):
        files = controls()
        pending = Document(files["pending"])
        self.assertEqual(render(pending)[0].contents, "Amount 100")
        self.assertEqual(render(pending, "original")[0].contents, "Amount 10")
        page, = render(Document(files["shape-900"]))
        self.assertIn("Total 900", page.contents)
        self.assertEqual(len(page.clips), 1)

    def test_clipped_textbox_reports_its_own_paragraph(self):
        canvas = Canvas()
        paginate(Document(textbox("A\vB\vC\vD\vE\vF")), canvas)
        warning, = canvas.warnings
        self.assertEqual(warning["code"], "x-docloop-doc.clipped_content")
        self.assertEqual(warning["count"], 2)
        self.assertEqual(warning["details"]["boundary"], "textbox")
        self.assertEqual(warning["first_anchor"], {
            "story": BODY, "path": "/body/p[0]/txbx[0]/p[0]", "offset": 8,
        })

    def test_expired_deadline_before_any_paint(self):
        canvas = Canvas()
        with self.assertRaises(Failure) as error:
            paginate(Document(document("A\r")), canvas, deadline=0)
        self.assertEqual(error.exception.code, "timeout")
        self.assertFalse(canvas.pages)
