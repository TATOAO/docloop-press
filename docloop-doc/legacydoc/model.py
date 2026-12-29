"""Build stable DocText paths from immutable binary Word stories.

The source coordinate space includes field codes, row delimiters and story
guards. The public one contains visible *and* hidden text, with canonical
offsets independent of revision display. Keep an explicit map for every span.
"""
from __future__ import annotations

import re
import struct
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from itertools import chain

from . import drawings
from .binary import MAX_RUNS, Binary, check, positions, supported, u16, u32
from .bookmarks import read_bookmarks
from .comments import read_comments
from .errors import Failure
from .fields import Field, Fields, authors, marks, read_descriptors
from .numbering import assign_labels
from .properties import Formats, revision
from .stories import BODY, Shape, layout_settings, read_sections, shapes, stories
from .tables import paragraph_borders, row_geometry

_MARKS = re.compile("[\r\x07\f]")
_OBJECTS = re.compile("[\x01\x08\x02\x05]")
_SCRIPT_GROUPS = re.compile(r"(?P<direct>\w+)|\W+")
_MAX_PARAGRAPHS = 80000
_MAX_NESTING = 32


@dataclass(slots=True)
class Span:
    start: int
    end: int
    index: int
    char: dict
    change: str | None
    field: Field | None
    text: str


@dataclass(slots=True)
class Paragraph:
    story: str
    start: int
    end: int
    mark: str
    style_id: int
    style: str
    props: tuple
    para: dict
    path: str = ""
    table_style: int = 0xFFF
    text: str = ""
    mark_char: dict = field(default_factory=dict)
    spans: list[Span] = field(default_factory=list)
    fields: list[Field] = field(default_factory=list)
    objects: list[dict] = field(default_factory=list)
    shapes: list[Shape] = field(default_factory=list)
    revisions: list[dict] = field(default_factory=list)
    revision_details: list = field(default_factory=list)
    label: object = None
    depth: int = 0
    cell_end: bool = False
    row_end: bool = False
    protected: bool = False
    list_style_id: int | None = None
    comment: dict | None = None
    references: list = field(default_factory=list)
    anchors: list = field(default_factory=list)

    @property
    def char_style_id(self):
        """The list can supply character defaults without changing the source PAPX."""
        return self.style_id if self.list_style_id is None else self.list_style_id

    def children(self):
        return chain.from_iterable(shape.blocks for shape in self.shapes)

    def canonical(self, index):
        """Map a raw scalar to its offset, collapsing non-DocText gaps."""
        i = bisect_right(self.spans, index, key=lambda s: s.index) - 1
        if i < 0:
            return 0
        span = self.spans[i]
        return min(span.end, span.start + index - span.index)

    def interval(self, start, end):
        if not 0 <= start <= end <= len(self.text):
            raise Failure("target_not_found", "No such DocText interval")
        supported(not self.protected, "Cannot edit a paragraph inside a field instruction")
        a = bisect_right(self.spans, start, key=lambda s: s.end)
        left = self.spans[a - 1] if a else None
        right = self.spans[a] if a < len(self.spans) else None
        if start == end:
            # A position with non-text on either side can have several byte
            # addresses. Only use an edge unambiguously outside a field.
            if not self.spans:
                supported(self.start == self.end, "Ambiguous insertion in an empty field")
                return self.start, self.start
            if right and not right.field:
                index = right.index + start - right.start
            elif left and left.end == start and not left.field:
                index = left.index + len(left.text)
            elif start == 0 and self.fields and self.fields[0].start == self.start:
                index = self.start
            elif end == len(self.text) and left and left.field and left.field.end == self.end:
                index = self.end
            else:
                raise Failure("unsupported_feature", "Insertion would modify a field")
            return index, index
        stop = bisect_left(self.spans, end, key=lambda s: s.end)
        check(right is not None and stop < len(self.spans), "Incomplete DocText mapping")
        lo = right.index + start - right.start
        last = self.spans[stop]
        hi = last.index + end - last.start
        supported(hi - lo == end - start, "Edit crosses a field or non-text range")
        for span in self.spans[a:stop + 1]:
            supported(not span.field and not span.change and not span.char.get("special")
                      and "symbol" not in span.char and "\ufffc" not in span.text
                      and "\x02" not in span.text, "Cannot edit a field, revision or object")
        return lo, hi

    def project(self, view="canonical"):
        if view == "canonical":
            return self.text, []
        if not self.revisions:
            return self.text, [[0, 0, len(self.text)]] if self.text else []
        exclude = "del" if view == "final" else "ins"
        text, mapping, cursor = [], [], 0
        for span in self.spans:
            if span.change == exclude:
                continue
            text.append(span.text)
            if mapping and mapping[-1][1] + mapping[-1][2] == span.start:
                mapping[-1][2] += len(span.text)
            else:
                mapping.append([cursor, span.start, len(span.text)])
            cursor += len(span.text)
        return "".join(text), mapping


@dataclass(slots=True)
class Row:
    cells: list
    mark: Paragraph
    props: tuple


@dataclass(slots=True)
class Table:
    story: str
    path: str = ""
    rows: list[Row] = field(default_factory=list)

    def children(self):
        for row in self.rows:
            yield from chain.from_iterable(row.cells)


def _paragraphs(blocks):
    for block in blocks:
        if isinstance(block, Paragraph):
            yield block
        yield from _paragraphs(block.children())


def _name_paths(blocks, parent):
    p = t = 0
    for block in blocks:
        if isinstance(block, Paragraph):
            block.path = f"{parent}/p[{p}]"
            p += 1
        else:
            block.path = f"{parent}/tbl[{t}]"
            t += 1
            for r, row in enumerate(block.rows):
                for c, cell in enumerate(row.cells):
                    _name_paths(cell, f"{block.path}/tr[{r}]/tc[{c}]")


def _segments(start, end, text):
    """Make each inline object a separate span even inside a shared CHPX."""
    pos = start
    for match in _OBJECTS.finditer(text, start, end):
        if pos < match.start():
            yield pos, match.start()
        yield match.start(), match.end()
        pos = match.end()
    if pos < end:
        yield pos, end


def _codepoints(text, char):
    if text in ("\x01", "\x08"):
        return "\ufffc"
    if "symbol" in char:
        code = char["symbol"]
        supported(not 0xD800 <= code <= 0xDFFF, "Invalid symbol character")
        return text.replace("(", chr(code))
    return text


def _revision_data(stamp, **context):
    return {**(stamp if isinstance(stamp, dict) else {"data": stamp}), **context}


def _add_revision(p, mark, lo, hi, **context):
    kind, name, stamp = mark
    if context:
        stamp = _revision_data(stamp, **context)
    if p.revisions:
        prev = p.revisions[-1]
        if (prev["type"] == kind and prev["end"] == lo and prev.get("author") == name
                and p.revision_details[-1] == stamp and prev["start"] < lo < hi):
            prev["end"] = hi
            return
    item = {"type": kind, "start": lo, "end": hi, "id": f"{p.start}.{len(p.revisions)}"}
    if name:
        item["author"] = name
    p.revisions.append(item)
    p.revision_details.append(stamp)


class Document:
    def __init__(self, source: bytes, *, editing=False):
        self.binary = Binary(source, editing=editing)
        self.warnings = []
        self.stories = {}
        self.notes = {}
        self.comment_starts = set()
        self._pictures = drawings.Pictures(self.binary, self.warnings)
        self.has_text_revisions = False
        self._paragraph_count = self._span_count = 0
        try:
            self._read()
        except (ValueError, IndexError, KeyError, OverflowError, struct.error) as exc:
            raise Failure("invalid_input", f"Malformed Word document structure: {exc}") from exc

    def _read(self):
        b = self.binary
        self.track_revisions = bool(b.dop[5] & 128)
        self.default_tab_pt = (u16(b.dop, 10) or 720) / 20
        self.settings = {
            "track_revisions": self.track_revisions,
            "default_tab_pt": self.default_tab_pt,
            **layout_settings(b.dop),
        }
        self.formats = Formats(b)
        self._field_descriptors = read_descriptors(b, self.warnings)
        self.authors = authors(b.entry(51)) if self.formats.revisions else []
        self.section_starts, self.sections = read_sections(b)
        self._breaks = frozenset(self.section_starts[1:])
        for name, (a, z) in stories(b, self.sections):
            self.stories[name] = self._blocks(name, a, z, "/body" if name == BODY else "")
            if name.startswith("word/comments.xml#"):
                self.comment_starts.add(a)
        for kind, entry in (("footnotes", 2), ("endnotes", 46)):
            raw = b.entry(entry)
            if raw:
                for num, cp in enumerate(positions(raw, 2)[:-1], start=1):
                    name = f"word/{kind}.xml#{num}"
                    check(name in self.stories, "Note reference without a matching story")
                    self.notes[b.coords.index(cp)] = name
        self.comments = read_comments(b)
        if self.comments:
            self._annotate()
        self._attach()
        self.bookmarks = read_bookmarks(b)
        if self.bookmarks or self.notes:
            self._anchors()
        assign_labels(self)
        if self.formats.revisions:
            self.warnings.append({
                "code": "x-docloop-doc.revisions",
                "message": "Revision marks are retained. Formatting history and deleted paragraph joins "
                           "are not reconstructed in the projected views.",
            })

    def paragraphs(self):
        for blocks in self.stories.values():
            yield from _paragraphs(blocks)

    def _anchors(self):
        paragraphs = sorted(self.paragraphs(), key=lambda p: p.start)

        def add(index, **anchor):
            n = bisect_right(paragraphs, index, key=lambda p: p.start) - 1
            if n < 0 or index > paragraphs[n].end + bool(paragraphs[n].mark):
                self.warnings.append({"code": "x-docloop-doc.anchor",
                                      "message": "A note or bookmark lies outside a visible paragraph."})
                return
            p = paragraphs[n]
            if index > p.end:
                anchor["after_mark"] = True
            p.anchors.append({"offset": p.canonical(index), **anchor})

        for pos, story in self.notes.items():
            add(pos, kind="note", story=story)
        for item in self.bookmarks:
            properties = {"flags": item.flags} if item.flags else {}
            add(item.start, kind="bookmark", name=item.name, role="start", **properties)
            add(item.end, kind="bookmark", name=item.name, role="end")

    def _annotate(self):
        # Only main-story paragraphs exist at these CPs. Keep independent
        # local offsets so an earlier edit need not look like a moved note.
        body = list(_paragraphs(self.stories[BODY]))
        for story, item in self.comments.items():
            check(story in self.stories, "Missing comment text")
            first = next(_paragraphs(self.stories[story]), None)
            if first:
                first.comment = item.metadata
            points = [("reference", item.reference)]
            if item.selection:
                points.extend(zip(("start", "end"), item.selection))
            for role, index in points:
                i = bisect_right(body, index, key=lambda p: p.start) - 1
                if i < 0 or index > body[i].end:
                    self.warnings.append({"code": "x-docloop-doc.comment_anchor",
                                          "message": "A comment boundary lies outside a visible paragraph."})
                    continue
                p = body[i]
                p.references.append({"story": story, "role": role, "offset": p.canonical(index)})

    def _attach(self):
        b = self.binary
        objects = [*shapes(b), *shapes(b, True)]
        if not objects:
            return
        drawings.attach(b, objects, self.warnings)
        hosts = sorted(self.paragraphs(), key=lambda p: p.start)
        counts = {}
        for obj in sorted(objects, key=lambda s: s.anchor):
            n = bisect_right(hosts, obj.anchor, key=lambda p: p.start) - 1
            if n < 0 or hosts[n].end < obj.anchor:
                if not obj.text_range:
                    continue
                self.warnings.append({"code": "x-docloop-doc.unplaced_textbox",
                                      "message": "A shape has text but no recoverable anchor."})
                name = f"word/textbox{obj.spid}.xml"
                self.stories[name] = self._blocks(name, *obj.text_range, "")
                continue
            p = hosts[n]
            if obj.text_range:
                i = counts.get(n, 0)
                counts[n] = i + 1
                obj.blocks = self._blocks(p.story, *obj.text_range, f"{p.path}/txbx[{i}]")
            p.shapes.append(obj)
            p.objects.append({"offset": p.canonical(obj.anchor), **drawings.signature(obj)})

    def _paragraph(self, story, a, z, mark):
        b = self.binary
        run = b.paras.at(z if mark else max(a, z - 1))
        index, name, props, fmt = self.formats.paragraph(run)
        p = Paragraph(story, a, z, mark, index, name, props, fmt)
        data = dict(props)
        p.depth = u32(data[0x6649]) if 0x6649 in data else int(bool(data.get(0x2416, b"\0")[0]))
        p.row_end = bool(data.get(0x2417, b"\0")[0] or data.get(0x244C, b"\0")[0])
        p.cell_end = mark == "\x07" or bool(data.get(0x244B, b"\0")[0])
        if p.cell_end or p.row_end:
            p.depth = max(p.depth, 1)
        supported(p.depth <= _MAX_NESTING, "Excessive table nesting")
        self._paragraph_count += 1
        supported(self._paragraph_count <= _MAX_PARAGRAPHS, "Too many paragraphs")
        return p

    def _blocks(self, story, start, stop, prefix):
        b = self.binary
        fields = Fields(b, self.formats, start, stop, self._field_descriptors)
        parts = []
        cursor = start
        for m in _MARKS.finditer(b.text, start, stop):
            if m[0] == "\f" and m.end() not in self._breaks:
                continue  # An inline manual page break, not a section boundary.
            parts.append(self._paragraph(story, cursor, m.start(), m[0]))
            cursor = m.end()
        if cursor < stop:
            parts.append(self._paragraph(story, cursor, stop, ""))
        blocks = []
        i = 0
        while i < len(parts):
            if parts[i].depth:
                table, i = self._table(parts, i, 1)
                blocks.append(table)
            else:
                blocks.append(parts[i])
                i += 1
        _name_paths(blocks, prefix)
        for p in parts:
            self._populate(p, fields)
        return blocks

    def _table(self, parts, i, depth):
        table = Table(parts[i].story)
        cells, cell = [], []
        while i < len(parts) and parts[i].depth >= depth:
            p = parts[i]
            if p.depth > depth:
                nested, i = self._table(parts, i, depth + 1)
                cell.append(nested)
                continue
            i += 1
            if not p.row_end:
                cell.append(p)
                if p.cell_end:
                    cells.append(cell)
                    cell = []
                continue
            check(p.start == p.end, "Nonempty table row delimiter")
            if cell:
                cells.append(cell)
                cell = []
            check(cells, "Table row without cells")
            info = dict(p.props)
            style = u16(info[0x563A]) if 0x563A in info else 0xFFF
            if style != 0xFFF:
                for item in chain.from_iterable(cells):
                    if isinstance(item, Paragraph):
                        item.table_style = style
                        run = self.binary.paras.at(item.end)
                        _, _, item.props, item.para = self.formats.paragraph(run, style)
            table.rows.append(Row(cells, p, self.formats.style(style).table + p.props))
            cells = []
        check(not cell and not cells and table.rows, "Incomplete table row")
        return table, i

    def _populate(self, p, fields):
        b, f = self.binary, self.formats
        z = p.end + int(bool(p.mark))
        mark_index = z - 1
        p.mark_char = f.character(b.chars.at(mark_index), p.style_id, p.table_style)
        p.fields = fields.starts(p.start, z)
        offset = 0
        for left, right, item in fields.visible(p.start, p.end):
            for run in b.chars.between(left, right):
                char = f.character(run, p.style_id, p.table_style)
                change = None
                if f.revisions:
                    for kind, _, _ in marks(f.direct_char(run), self.authors):
                        if kind in ("ins", "del"):
                            change = kind
                            break
                for a, end in _segments(max(run.start, left), min(run.stop, right), b.text):
                    text = _codepoints(b.text[a:end], char)
                    if b.text[a] == "\x01":
                        picture = drawings.inline(self, char)
                        p.objects.append({"offset": offset, **drawings.signature(picture)})
                    p.spans.append(Span(offset, offset + len(text), a, char, change, item, text))
                    offset += len(text)
                    self._span_count += 1
                    supported(self._span_count <= MAX_RUNS, "Too many visible text spans")
        p.text = "".join(s.text for s in p.spans)
        for item in p.fields:
            item.offset = p.canonical(item.start)
            if item.result in (None, item.end - 1):
                # A field without cached text gets its visibility from
                # the start marker. There is no result run to inspect.
                char = f.character(b.chars.at(item.start), p.style_id, p.table_style)
                item.hidden_marker = bool(char.get("hidden") or char.get("field_hidden"))
        # A multi-paragraph field can contain blank result paragraphs or
        # entire hidden paragraphs. No editable interval can cross its edge.
        p.protected = ((not p.text and p.start < p.end)
                       or fields.inside(p.start) or fields.inside(p.end))
        if f.revisions:
            for run in b.chars.between(p.start, z):
                for mark in marks(f.direct_char(run), self.authors):
                    a, end = max(run.start, p.start), min(run.stop, p.end)
                    kind, name, stamp = mark
                    if kind in ("ins", "del"):
                        self.has_text_revisions = True
                    if p.mark and run.stop > p.end:
                        if kind in ("ins", "del"):
                            _add_revision(p, (f"para_mark_{kind}", name, stamp), offset, offset)
                        else:
                            _add_revision(p, mark, offset, offset, paragraph_mark=True)
                    if a < end:
                        lo, hi = p.canonical(a), p.canonical(end)
                        if lo == hi:
                            # Nonprinting field codes map to the same DocText point.
                            # Preserve their internal offsets when the prefix moves.
                            gap = a - p.start - lo
                            _add_revision(p, mark, lo, hi, hidden_range=[gap, gap + end - a])
                        else:
                            _add_revision(p, mark, lo, hi)
            if revision(p.props):
                for mark in marks(p.props, self.authors):
                    _add_revision(p, mark, 0, offset)

    def inspect(self, detail="text", view="canonical", scope=None):
        if detail not in ("outline", "text", "format") or view not in ("canonical", "final", "original"):
            raise Failure("invalid_request", "Unsupported inspection detail or projection")
        wanted = scope and (scope.get("story") or scope["start"]["story"])
        selected = None
        if scope:
            selected = {p.path: ([lo, hi] if "start" in scope else None)
                        for p, lo, hi in scoped(self.paragraphs(), scope)}
        result = []
        for name, blocks in self.stories.items():
            if wanted and wanted != name:
                continue
            items = _serialize(blocks, detail, view)
            if selected is not None:
                items = list(_filtered(items, selected))
            result.append({"story": name, "blocks": items})
        return {"stories": result, "sections": self.sections, "settings": self.settings.copy()}


def scoped(paragraphs, scope):
    """Select (paragraph, start, end) triples for inspect and find.within."""
    if scope is None:
        for p in paragraphs:
            yield p, 0, len(p.text)
        return
    if isinstance(scope.get("start"), dict):
        first, last = scope["start"], scope["end"]
    elif "start" in scope:
        first = dict(scope, offset=scope["start"])
        last = dict(scope, offset=scope["end"])
    else:
        first = last = scope
    if "pid" in first or "pid" in last:
        raise Failure("target_not_found", "Binary documents expose paths, not paragraph IDs")
    if first["story"] != last["story"]:
        raise Failure("invalid_request", "A scope cannot cross stories")
    group = (p for p in paragraphs if p.story == first["story"])
    if "offset" not in first:
        path = scope.get("path")
        found = False
        for p in group:
            if not path or p.path == path or (
                    not path.rsplit("/", 1)[-1].startswith("p[") and p.path.startswith(path + "/")):
                found = True
                yield p, 0, len(p.text)
            elif found:
                break  # All descendants of a block are contiguous.
        if not found:
            raise Failure("target_not_found", "No matching story or block")
        return
    start, end = first["offset"], last["offset"]
    selected = []
    for p in group:
        if not selected and p.path == last["path"] and p.path != first["path"]:
            raise Failure("invalid_request", "Reversed range")
        if selected or p.path == first["path"]:
            selected.append(p)
            if p.path == last["path"]:
                break
    else:
        raise Failure("target_not_found", "No paragraph at the requested path")
    if start > len(selected[0].text) or end > len(selected[-1].text) or min(start, end) < 0:
        raise Failure("target_not_found", "No paragraph at the requested offset")
    if len(selected) == 1 and start > end:
        raise Failure("invalid_request", "Reversed range")
    for i, p in enumerate(selected):
        yield p, start if i == 0 else 0, end if i == len(selected) - 1 else len(p.text)


def _filtered(blocks, selected):
    for block in blocks:
        if "children" in block:
            children = list(_filtered(block.pop("children"), selected))
            if children:
                block["children"] = children
        if block["path"] in selected:
            limits = selected[block["path"]]
            if limits is not None:
                # Return whole enclosing paragraphs to preserve canonical offsets.
                block["x-docloop-doc.scope"] = limits
            yield block
        elif block.get("children"):
            if block["type"] == "tbl":
                yield block
            else:
                yield from block["children"]


def _effective_char(char):
    # Physical Data offsets and hints between identical faces have no
    # formatting effect. Keep both in the raw model for save validation.
    if "object_offset" in char:
        char = char.copy()
        del char["object_offset"]
    if (char.get("font_hint") in (0, 1)
            and char["font"] == char["font_east_asia"] == char.get("font_other", char["font"])):
        char = char.copy()
        del char["font_hint"]
    return char


def _effective_runs(span):
    """Expose formatting independently of physical run boundaries."""
    char = _effective_char(span.char)
    if char.get("font_hint") not in (0, 1):
        yield span.start, span.end, char
        return
    # MS-DOC sprmCIdctHint disambiguates a script. Letters, ideographs
    # and numbers already select a font slot from their code points.
    # Keep hints on blanks, symbols and punctuation in a mixed run. The
    # raw verifier checks the original records, including redundant hints.
    plain = char.copy()
    del plain["font_hint"]
    for part in _SCRIPT_GROUPS.finditer(span.text):
        yield span.start + part.start(), span.start + part.end(), plain if part.lastgroup == "direct" else char


def _runs(p):
    runs = []
    for span in p.spans:
        for start, end, char in _effective_runs(span):
            if runs and runs[-1]["char"] == char:
                runs[-1]["end"] = end
            else:
                supported(len(runs) < MAX_RUNS, "Too many inspected character runs")
                runs.append({"start": start, "end": end, "char": char})
    return runs


def _paragraph_data(p, detail, view):
    text, mapping = p.project(view)
    if detail == "outline":
        text = text[:40]
        mapping = [[a, b, min(n, 40 - a)] for a, b, n in mapping if a < 40]
    item = {"type": "p", "path": p.path, "style": p.style, "text": text}
    if view != "canonical":
        item["map"] = mapping
    if detail != "outline":
        item["revisions"] = p.revisions
        if p.mark == "\f":
            item["x-docloop-doc.section_break"] = True
        if p.revision_details:
            item["x-docloop-doc.revision_data"] = p.revision_details
        if p.fields:
            item["x-docloop-doc.fields"] = [f.summary() for f in p.fields]
        if p.objects:
            item["x-docloop-doc.objects"] = p.objects
        if p.comment is not None:
            item["x-docloop-doc.comment"] = p.comment
        if p.references:
            item["x-docloop-doc.references"] = p.references
        if p.anchors:
            item["x-docloop-doc.anchors"] = p.anchors
        if p.label:
            item["x-docloop-doc.label"] = {"text": p.label.text, "follow": p.label.follow,
                                            "alignment": p.label.alignment}
    if detail == "format":
        item["para"] = p.para
        edges = paragraph_borders(dict(p.props))
        borders = {side: {"kind": edge.kind, "width_pt": edge.width, "space_pt": edge.space,
                          "color": edge.color}
                   for side, edge in zip(("top", "left", "bottom", "right", "between"), edges, strict=True)
                   if edge.width}
        if borders:
            item["para"] = {**p.para, "borders": borders}
        item["runs"] = _runs(p)
        if p.label:
            item["x-docloop-doc.label"]["char"] = p.label.char
        if p.mark:
            # A nonempty source paragraph can still print an empty line.
            item["x-docloop-doc.mark"] = _effective_char(p.mark_char)
    return item


def _table_data(table, detail):
    item = {"type": "tbl", "path": table.path, "rows": len(table.rows),
            "cols": max((len(row.cells) for row in table.rows), default=0)}
    if detail == "outline":
        return item
    changes = []
    grid = []
    for i, row in enumerate(table.rows):
        if row.mark.revisions:
            changes.extend(dict(m, id=f"row-{i}.{m['id']}") for m in row.mark.revisions)
        if detail == "format":
            try:
                grid.append(row_geometry(row, first=i == 0, last=i == len(table.rows) - 1))
            except (IndexError, KeyError, ValueError, struct.error) as exc:
                raise Failure("invalid_input", f"Malformed Word table row: {exc}") from exc
    if changes:
        item["revisions"] = changes
        item["x-docloop-doc.revision_data"] = [
            _revision_data(stamp, row=i) for i, row in enumerate(table.rows)
            for stamp in row.mark.revision_details
        ]
    if grid:
        item["x-docloop-doc.grid"] = grid
    return item


def _serialize(blocks, detail, view):
    result = []
    for block in blocks:
        if isinstance(block, Paragraph):
            item = _paragraph_data(block, detail, view)
        else:
            item = _table_data(block, detail)
        children = _serialize(block.children(), detail, view)
        if children:
            item["children"] = children
        result.append(item)
    return result
