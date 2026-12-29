"""Resolve row properties and paginate tables without an external renderer."""

import struct
import unittest
from unittest.mock import patch

from legacydoc.errors import Failure
from legacydoc.layout import paginate
from legacydoc.model import Document
from legacydoc.stories import BODY, Shape
from legacydoc.tables import row_geometry
from tests.fixtures import document
from tests.test_layout import Canvas, Page, render, short_page


def _table(*rows):
    text, paras = "", []
    for cells, extra in rows:
        text += "".join(cell + "\x07" for cell in cells)
        paras.append((len(text), bytes(2)))
        text += "\x07"
        paras.append((len(text), bytes(2) + b"\x17\x24\x01" + extra))
    return Document(document(text, paras=paras))


def _insert(count=1, width=50):
    return struct.pack("<HBBH", 0x7621, 0, count, 20 * width)


def _height(points):
    return struct.pack("<Hh", 0x9407, points * 20)


def _range(code, raw):
    return struct.pack("<HB", code, len(raw)) + raw


class TableTests(unittest.TestCase):
    def test_word97_cell_grid_and_horizontal_merge(self):
        raw = struct.pack("<B3h", 2, -50, 550, 950)
        raw += struct.pack("<H18xH18x", 3, 1)
        record = struct.pack("<HH", 0xD608, 1 + len(raw)) + raw
        doc = _table((["A", ""], record))
        cells = row_geometry(doc.stories[BODY][0].rows[0])["cells"]
        self.assertEqual([c["left_pt"] for c in cells], [-2.5, 27.5])
        self.assertEqual([c["width_pt"] for c in cells], [30, 20])
        self.assertEqual([c["horizontal_merge"] for c in cells], ["start", "continue"])
        page, = render(doc)
        self.assertEqual(page.runs, [(87.5, 80, "A")])

    def test_row_program_with_repeated_ranges_and_border_color(self):
        props = _insert(3) + struct.pack("<HBBH", 0x7623, 1, 3, 600)
        props += _range(0xD634, struct.pack("<BBBBH", 0, 3, 10, 3, 60))
        props += _range(0xD632, struct.pack("<BBBBH", 1, 2, 2, 3, 100))
        props += _range(0xD62F, bytes.fromhex("0102081234560008010000"))
        props += _range(0xD62D, bytes.fromhex("0203000000FF102030000000"))
        doc = _table((["A", "B", "C"], props))
        cells = row_geometry(doc.stories[BODY][0].rows[0])["cells"]
        self.assertEqual([c["left_pt"] for c in cells], [0, 50, 80])
        self.assertEqual([c["padding_pt"] for c in cells],
                         [[0, 3, 0, 3], [0, 5, 0, 3], [0, 3, 0, 3]])
        self.assertEqual(cells[1]["borders"][3], {"kind": 1, "width_pt": 1, "color": "123456"})
        self.assertEqual(cells[2]["fill"], "102030")
        page, = render(doc)
        self.assertEqual(page.runs, [(93, 80, "A"), (145, 80, "B"), (173, 80, "C")])
        self.assertIn((170, 72, 30, 10, "102030"), page.rects)
        self.assertIn((170, 72, 170, 82, 1, "123456"), page.lines)

    def test_vertical_merge_aligns_across_rows(self):
        start = _range(0xD62B, bytes([0, 3])) + _range(0xD62C, bytes([0, 1, 2]))
        end = _range(0xD62B, bytes([0, 1]))
        doc = _table((["M", "A"], _insert(2) + start), (["", "B"], _insert(2) + end))
        page, = render(doc)
        self.assertEqual(sorted(page.runs), [(90, 90, "M"), (140, 80, "A"), (140, 90, "B")])

    def test_bottom_to_top_text_uses_the_entire_merged_height(self):
        props = _insert(2, width=20) + _height(15)
        first = struct.pack("<HBBH", 0x7629, 0, 1, 3) + _range(0xD62B, bytes([0, 3]))
        last = _range(0xD62B, bytes([0, 1]))
        doc = _table((["Column", "A"], props + first), (["", "B"], props + last))
        grid = row_geometry(doc.stories[BODY][0].rows[0])
        self.assertEqual(grid["cells"][0]["text_flow"], 3)
        page, = render(doc)
        self.assertEqual(page.rotations, [(270, 100, 87)])
        self.assertEqual(page.runs, [(85, 85, "Column"), (110, 80, "A"), (110, 95, "B")])

    def test_rotated_tc80_cell_grows_to_unwrapped_text(self):
        raw = struct.pack("<B2hH18x", 1, 0, 200, 1 << 2)
        record = struct.pack("<HH", 0xD608, 1 + len(raw)) + raw
        doc = _table((["Hello"], record), (["A"], _insert()))
        page, = render(doc)
        self.assertEqual(page.rotations, [(90, 95, 84.5)])
        self.assertEqual(page.runs[-1], (90, 105, "A"))

    def test_repeat_head_row_and_paginate_cells_independently(self):
        header = _insert(2) + b"\x04\x34\x01"
        doc = _table((["H", "I"], header), (["A\vB\vC", "D"], _insert(2)))
        first, second = render(short_page(doc, 30))
        self.assertEqual((first.contents, second.contents), ("HIABD", "HIC"))
        self.assertEqual(second.runs[-1], (20, 28, "C"))

    def test_tall_row_preserves_bottom_aligned_shorter_cell(self):
        props = _insert(2) + _range(0xD62C, bytes([1, 2, 2]))
        doc = _table((["A\vB\vC\vD", "Z"], props))
        first, second = render(short_page(doc, 20))
        self.assertEqual((first.contents, second.contents), ("AB", "CDZ"))
        self.assertEqual(second.runs[-1], (70, 28, "Z"))

    def test_oversized_minimum_allows_a_growing_row_to_split(self):
        doc = _table((["A\vB\vC\vD"], _insert() + _height(40)))
        first, second = render(short_page(doc, 20))
        self.assertEqual((first.contents, second.contents), ("AB", "CD"))

    def test_borders_count_toward_a_full_page_minimum(self):
        edges = _range(0xD62F, bytes.fromhex("000105000000FF04010000"))
        doc = _table((["A\vB\vC"], _insert() + edges + _height(20)))
        pages = render(short_page(doc, 20))
        self.assertEqual([p.contents for p in pages], ["A", "B", "C"])

    def test_table_note_only_reserves_the_reference_fragment(self):
        text = "A\vB\vC\vD\x02\x07\x07"
        props = bytes(2) + b"\x17\x24\x01" + _insert()
        data = document(text, paras=[(len(text) - 1, bytes(2)), (len(text), props)],
                        stories={"footnotes": "Note\r\r"}, entries={
                            2: struct.pack("<IIH", 7, len(text) + 1, 1),
                            3: struct.pack("<III", 0, 5, 6),
                        })
        first, second = render(short_page(Document(data), 30))
        self.assertEqual((first.contents, second.contents), ("ABC", "D1Note"))

    def test_long_note_does_not_force_an_oversized_row_off_the_page(self):
        text, note = "A\x02\vB\vC\vD\x07\x07", "a\vb\vc\vd\ve\r"
        props = bytes(2) + b"\x17\x24\x01" + _insert()
        data = document(text, paras=[(len(text) - 1, bytes(2)), (len(text), props)],
                        stories={"footnotes": note + "\r"}, entries={
                            2: struct.pack("<IIH", 1, len(text) + 1, 1),
                            3: struct.pack("<III", 0, len(note), len(note) + 1),
                        })
        canvas = Canvas()
        paginate(short_page(Document(data), 27), canvas)
        self.assertEqual([p.contents for p in canvas.pages], ["A1a", "bc", "de", "BC", "D"])
        self.assertTrue(all(10 < y <= 37 for p in canvas.pages for x, y, t in p.runs))
        self.assertFalse(canvas.warnings)

    def test_centered_table_follows_unequal_column_widths(self):
        props = _insert(width=20) + struct.pack("<HH", 0x548A, 1)
        doc = short_page(_table((["A"], props), (["B"], props)), 10)
        doc.sections[0].update(columns=2, column_gap_pt=10, column_widths_pt=[30, 90])
        page, = render(doc)
        self.assertEqual(page.runs, [(25, 18, "A"), (95, 18, "B")])

    def test_current_page_in_a_repeated_heading_and_split_row(self):
        counter = "\x13PAGE\x140\x15"
        header = _insert() + b"\x04\x34\x01"
        doc = _table((["H" + counter], header), ([f"A{counter}\vB{counter}"], _insert()))
        first, second = render(short_page(doc, 20))
        self.assertEqual((first.contents, second.contents), ("H1A1", "H2B2"))

    def test_merged_cells_close_at_page_breaks_only(self):
        borders = _range(0xD62F, bytes.fromhex("000105000000FF08010000"))
        start = _range(0xD62B, bytes([0, 3]))
        end = _range(0xD62B, bytes([0, 1]))
        doc = _table((["M", "A"], _insert(2) + borders + start),
                     (["", "B"], _insert(2) + borders + end))
        page, = render(doc)
        self.assertEqual(len(page.lines), 2)
        first, second = render(short_page(doc, 14))
        self.assertEqual([len(p.lines) for p in (first, second)], [2, 2])
        self.assertEqual(first.contents + second.contents, "MAB")

    def test_keep_follow_moves_a_short_table_as_a_unit(self):
        marker = bytes(2) + b"\x17\x24\x01" + _insert() + b"\x19\x36\x01"
        data = document("P\rA\x07\x07B\x07\x07", paras=[
            (4, bytes(2)), (5, marker), (7, bytes(2)), (8, marker),
        ])
        first, second = render(short_page(Document(data), 20))
        self.assertEqual((first.contents, second.contents), ("P", "AB"))

    def test_first_cell_keep_with_next_moves_linked_rows_only(self):
        props = _insert(2)
        doc = _table((["A", "a"], props), (["B", "b"], props), (["C", "c"], props))
        doc.stories[BODY][0].rows[1].cells[0][0].para["keep_with_next"] = True
        first, second = render(short_page(doc, 20))
        self.assertEqual((first.contents, second.contents), ("Aa", "BbCc"))

    def test_terminator_of_a_nested_table_does_not_add_a_blank_line(self):
        depth = struct.pack("<HI", 0x6649, 2)
        data = document("A\r\r\x07\x07B\r", paras=[
            (2, bytes(2) + depth + b"\x4b\x24\x01"),
            (3, bytes(2) + depth + b"\x4c\x24\x01" + _insert()),
            (4, bytes(2)), (5, bytes(2) + b"\x17\x24\x01" + _insert()),
        ])
        page, = render(Document(data))
        self.assertEqual(page.runs, [(90, 80, "A"), (90, 90, "B")])

    def test_unsplittable_row_moves_to_fresh_page(self):
        doc = _table((["A"], _insert()), (["B\vC"], _insert() + b"\x66\x34\x01"))
        self.assertEqual([p.contents for p in render(short_page(doc, 20))], ["A", "BC"])

    def test_adjacent_borders_are_counted_once(self):
        edges = _range(0xD62F, bytes.fromhex("000105000000FF08010000"))
        doc = _table((["A"], _insert() + edges), (["B"], _insert() + edges))
        page, = render(doc)
        self.assertEqual(page.runs, [(90, 81, "A"), (90, 92, "B")])

    def test_following_cell_fill_does_not_obscure_shared_rule(self):
        edge = _range(0xD62F, bytes.fromhex("000104000000FF04010000"))
        fill = _range(0xD62D, bytes.fromhex("0001000000FF102030000000"))
        doc = _table((["A"], _insert() + edge), (["B"], _insert() + fill))
        order = []
        with patch.object(Page, "line", side_effect=lambda *a: order.append("rule")), \
                patch.object(Page, "rect", side_effect=lambda *a, **k: order.append("fill")):
            render(doc)
        self.assertEqual(order, ["fill", "rule"])

    def test_shape_outside_cell_uses_row_origin_and_column_edge(self):
        bottom = _range(0xD62C, bytes([1, 2, 2]))
        doc = _table((["A\vB", "C"], _insert(2) + bottom))
        p = doc.stories[BODY][0].rows[0].cells[1][0]
        shape = Shape(1, p.start, (3, 5, 13, 15), 2 << 1 | 2 << 3 | 3 << 5)
        p.shapes.append(shape)
        with patch("legacydoc.drawings.layout_in_cell", return_value=False), \
                patch("legacydoc.drawings.draw_shape") as draw:
            page, = render(doc)
        draw.assert_called_once_with(page, shape, 93, 77)

    def test_tallest_content_and_bottom_margin_can_be_in_separate_cells(self):
        margin = _range(0xD632, struct.pack("<BBBBH", 0, 1, 4, 3, 80))
        doc = _table((["A", "B\vC"], _insert(2) + margin), (["D"], _insert()))
        row = row_geometry(doc.stories[BODY][0].rows[0])
        self.assertEqual([c["padding_pt"][2] for c in row["cells"]], [4, 0])
        self.assertEqual(render(doc)[0].runs[-1], (90, 104, "D"))

    def test_page_break_does_not_inherit_the_previous_bottom_border(self):
        edge = _range(0xD62F, bytes.fromhex("000104000000FF10010000"))
        doc = _table((["A"], _insert() + edge), (["B"], _insert()))
        first, second = render(short_page(doc, 12))
        self.assertEqual(first.runs, [(20, 18, "A")])
        self.assertEqual(second.runs, [(20, 18, "B")])

    def test_repeat_heading_takes_priority_over_excess_minimum_height(self):
        header = _insert() + b"\x04\x34\x01"
        doc = _table((["H"], header), (["A"], _insert()), (["B"], _insert() + _height(24)))
        first, second = render(short_page(doc, 30))
        self.assertEqual((first.contents, second.contents), ("HA", "HB"))

    def test_centered_table_honors_trailing_row_indent(self):
        props = _insert() + struct.pack("<HHHBH", 0x548A, 1, 0xF618, 3, 200)
        page, = render(short_page(_table((["A"], props)), 30))
        self.assertEqual(page.runs, [(55, 18, "A")])

    def test_exact_height_clips_overflow(self):
        doc = _table((["A\vB"], _insert() + _height(-11)), (["C"], _insert()))
        page, = render(doc)
        self.assertEqual(page.clips, [(90, 72, 50, 11)])
        self.assertEqual(page.runs[-1], (90, 91, "C"))

    def test_exact_height_warns_once_on_text_hidden_by_wrapping(self):
        props = _insert(width=45) + _height(-11)
        doc = _table((["120000000.55"], props), (["A\vB\vC"], props))
        canvas = Canvas()
        paginate(doc, canvas)
        warning, = canvas.warnings
        self.assertEqual(warning["code"], "x-docloop-doc.clipped_content")
        self.assertEqual(warning["count"], 3)
        self.assertEqual(warning["details"]["first_page"], 1)
        self.assertEqual(warning["details"]["boundary"], "cell")
        self.assertEqual(warning["first_anchor"], {
            "story": BODY, "path": "/body/tbl[0]/tr[0]/tc[0]/p[0]", "offset": 9,
        })

    def test_clipped_descenders_and_trailing_whitespace_do_not_warn(self):
        doc = _table((["gyp\v  "], _insert() + _height(-9)))
        canvas = Canvas()
        paginate(doc, canvas)
        self.assertTrue(canvas.pages[0].clips)
        self.assertFalse(canvas.warnings)

    def test_unsplittable_row_larger_than_physical_page_warns_separately(self):
        doc = _table((["A\vB\vC\vD"], _insert() + b"\x66\x34\x01"))
        canvas = Canvas()
        paginate(short_page(doc, 20), canvas)
        warning, = canvas.warnings
        self.assertEqual(warning["code"], "x-docloop-doc.clipped_content")
        self.assertEqual(warning["count"], 1)
        self.assertEqual(warning["details"], {"boundary": "page", "first_page": 1})
        self.assertEqual(warning["first_anchor"]["offset"], 6)
        self.assertIn("outside the page", warning["message"])

    def test_malformed_grids_are_rejected(self):
        for props in (_insert(2), _insert(64), _insert(0)):
            with self.subTest(props=props), self.assertRaises(Failure):
                render(_table((["A"], props)))
