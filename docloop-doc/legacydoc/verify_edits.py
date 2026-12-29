"""Independently predict and check what an edited document should contain.

Re-read the returned CFB image before a later operation can use it. The
comparison includes hidden field instructions, subdocuments and formatting
outside the selection. Different fragmentation of identical runs is harmless.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from itertools import accumulate, chain, groupby, pairwise, zip_longest
from operator import itemgetter

from .binary import positions, u16
from .errors import Failure
from .fields import FIELD_TABLES
from .model import Document
from .properties import PARA_FLAGS, TOGGLES, records, same_format

# A point-based setting supersedes an alternative in characters or lines.
_ALTERNATIVES = {
    "indent_left_pt": "left_chars", "indent_right_pt": "right_chars",
    "indent_first_line_pt": "first_chars", "space_before_pt": "before_lines",
    "space_after_pt": "after_lines",
}
# Direct properties that an explicit formatting change can legitimately
# replace. Include older Word encodings and alternative units for the same
# setting. Other opcodes must survive intact even *inside* the selection.
_EDITABLE = {
    **{name: (code,) for code, name in {**TOGGLES, **PARA_FLAGS}.items()},
    "bold": (0x0835, 0x085C), "italic": (0x0836, 0x085D),
    "font": (0x4A4F, 0x4A51, 0x4A5E), "font_east_asia": (0x4A50,),
    "size_pt": (0x4A43, 0x4A61), "position_pt": (0x4845,), "spacing_pt": (0x8840,),
    "scale_percent": (0x4852,), "underline": (0x2A3E,), "color": (0x2A42, 0x6870),
    "highlight": (0x2A0C,), "superscript": (0x2A48,), "subscript": (0x2A48,),
    "style_id": (), "alignment": (0x2403, 0x2461), "outline_level": (0x2640,),
    "line_spacing": (0x6412,), "space_before_pt": (0xA413, 0x245B, 0x4458),
    "space_after_pt": (0xA414, 0x245C, 0x4459),
    "indent_left_pt": (0x840F, 0x845E, 0x4456, 0x4610, 0x465F),
    "indent_right_pt": (0x840E, 0x845D, 0x4455),
    "indent_first_line_pt": (0x8411, 0x8460, 0x4457),
}


def _require(ok, what, paragraph=None):
    if not ok:
        details = None if paragraph is None else {"story": paragraph.story, "path": paragraph.path}
        raise Failure("unsupported_feature", f"Reopened document differs in {what}", details=details)


def _patched(text, edits):
    parts = []
    cursor = 0
    for start, stop, value in edits:
        _require(cursor <= start <= stop <= len(text), "edit positions")
        parts.extend((text[cursor:start], value))
        cursor = stop
    parts.append(text[cursor:])
    return "".join(parts)


class _Offsets:
    """Old raw scalar offsets to new ones, accounting for inserted text."""

    def __init__(self, changes):
        self.changes = changes
        self.ends = [(end, start == end) for start, end, _ in changes]
        self.shift = list(accumulate((len(v) + a - b for a, b, v in changes), initial=0))

    def at(self, offset, *, after=False):
        # At an insertion the paragraph starts *before* the new text, while
        # its original first character (possibly a note/shape) moves forward.
        return offset + self.shift[bisect_right(self.ends, (offset, after))]

    def boundary(self, position, *, after=False):
        i = bisect_right(self.ends, (position, after))
        if i < len(self.changes):
            start, end, text = self.changes[i]
            if start < position < end:
                position = min(position, start + len(text))
        return position + self.shift[i]


def _selection_tables(old, new, offsets):
    """Check each start against its indexed end in scalar coordinates.

    Equal positions can mask a swapped index. Compare the actual pairing
    records as well as names, annotation tags and the resulting ranges.
    """
    for number, label in ((22, "bookmark"), (42, "comment")):
        first, last = old.entry(number), old.entry(number + 1)
        saved, limits = new.entry(number), new.entry(number + 1)
        if not any((first, last, saved, limits)):
            continue
        _require(all((first, last, saved, limits)), f"{label} tables")
        starts, ends = positions(first, 4), positions(last, 0)
        count = len(starts) - 1
        records = 4 * len(starts)
        _require(len(ends) == count + 1 and len(first) == len(saved) and len(last) == len(limits)
                 and first[records:] == saved[records:], f"{label} pairing")
        left, right = positions(saved, 4), positions(limits, 0)
        _require(all(a <= b for table in (left, right) for a, b in pairwise(table)), f"{label} order")
        latest_range = None
        paired = set()
        for i, cp in enumerate(starts[:-1]):
            j = u16(first, records + 4 * i)
            _require(j < count and j not in paired, f"{label} index")
            paired.add(j)
            a, b = old.coords.index(cp), old.coords.index(ends[j])
            _require(a <= b, f"{label} range")
            if a < b:
                latest_range = a
            # In a group of tied starts, a point following a nonempty
            # range shares its new start. Earlier points remain on the left.
            follows = a == latest_range
            expected = (offsets.boundary(a, after=follows),
                        offsets.boundary(b, after=follows and a == b))
            actual = (new.coords.index(left[i]), new.coords.index(right[j]))
            _require(expected == actual, f"{label} range")


def _boundaries(old, new, changes, offsets):
    _require(old.settings == new.settings and not new.has_text_revisions, "document settings or pending changes")
    _require(old.sections == new.sections and
             [offsets.at(i) for i in old.section_starts] == new.section_starts, "sections")
    _require(list(old.stories) == list(new.stories), "story identities")
    _require({offsets.at(i, after=True): name for i, name in old.notes.items()} == new.notes,
             "note anchors")
    _selection_tables(old.binary, new.binary, offsets)
    _require(len(old.bookmarks) == len(new.bookmarks), "bookmark count")
    for item, saved in zip(old.bookmarks, new.bookmarks, strict=True):
        _require((item.name, item.flags) == (saved.name, saved.flags), "bookmark name or flags")
    _require(old.comments.keys() == new.comments.keys(), "comment identities")
    _require({offsets.at(i, after=True) for i in old.comment_starts} == new.comment_starts,
             "leading comment markers")
    records = 4 * (1 + len(old.comments))
    _require(old.binary.entry(4)[records:] == new.binary.entry(4)[records:], "comment tags")
    for name, item in old.comments.items():
        saved = new.comments[name]
        _require(saved.metadata == item.metadata and saved.reference == offsets.at(item.reference, after=True),
                 "comment details or reference")
        _require((saved.selection is None) == (item.selection is None), "comment range")
        if item.selection and item.selection[0] != item.selection[1]:
            _require(saved.selection[0] < saved.selection[1], "collapsed comment range")
    _require(old.binary.data == new.binary.data, "picture and field data")
    _require(old.binary.prcs == new.binary.prcs, "piece attributes")
    for number, name in ((1, "stylesheet"), (21, "bookmark names"),
                         (36, "comment authors"), (37, "comment bookmarks"),
                         (50, "drawing data"), (51, "revision authors"), (112, "comment metadata")):
        _require(old.binary.entry(number) == new.binary.entry(number), name)
    _require(old.formats.fonts == new.formats.fonts[:len(old.formats.fonts)], "existing font names")
    fonts = old.binary.entry(15)
    _require(fonts[2:] == new.binary.entry(15)[2:len(fonts)], "existing font records")
    _require(_patched(old.binary.text, changes) == new.binary.text, "raw Word text")
    for name, (a, b) in old.binary.stories.items():
        _require((offsets.at(a), offsets.at(b)) == new.binary.stories[name], "story boundaries")


def _field_tables(old, new, offsets):
    # The text model reads delimiter characters. Other readers can rely on
    # the separate field tables instead. Check both, including UTF-16 offsets.
    for index, story in FIELD_TABLES.items():
        first, second = old.entry(index), new.entry(index)
        start, stop = old.stories[story]
        count = sum(old.text.count(ch, start, stop) for ch in "\x13\x14\x15")
        if len(first) != 4 + 6 * count and (first or count):
            raise Failure("invalid_input", "Word field table disagrees with the delimiter count")
        if not first and not second:
            continue
        _require(len(first) == len(second), "field table size")
        before, after = positions(first, 2, strict=True), positions(second, 2, strict=True)
        n = 4 * len(before)
        _require(first[n:] == second[n:], "field table records")
        a = old.coords.cp(start)
        b = new.coords.cp(new.stories[story][0])
        for i, cp in enumerate(before[:-1]):  # The final CP is a sentinel.
            moved = offsets.at(old.coords.index(a + cp), after=True)
            _require(new.coords.cp(moved) == b + after[i], "field table positions")


def _unchanged(raw, editable):
    if not editable:
        return raw
    return b"".join(raw[a:b] for code, _, a, b in records(raw) if code not in editable)


def _raw_chars(binary, a, b, editable=()):
    for run in binary.chars.between(a, b):
        yield min(run.stop, b) - max(run.start, a), (_unchanged(run.raw, editable), run.prm)


def _companion_properties(doc, start, end, char):
    # MS-DOC has separate complex-script settings for the same user-facing
    # font controls. An ordinary Latin inspection cannot verify these.
    expected = {}
    for key, code in (("bold", 0x085C), ("italic", 0x085D)):
        if key in char:
            expected[code] = bytes([char[key]])
    if "size_pt" in char:
        expected[0x4A61] = int(2 * char["size_pt"]).to_bytes(2, "little")
    if not expected and "font" not in char:
        return
    for run in doc.binary.chars.between(start, end):
        direct = dict(doc.formats.direct_char(run))
        _require(all(direct.get(key) == value for key, value in expected.items()),
                 "complex-script character properties")
        if "font" in char:
            _require(0x4A5E in direct and doc.formats.font(u16(direct[0x4A5E])) == char["font"],
                     "complex-script font")


def _preserved_runs(old, new, offsets, group, changes, char, para):
    # Unknown direct properties cannot be checked through inspect(). Compare
    # their raw bytes outside the selection, including invisible fields, table
    # row delimiters, end marks and story guards.
    mask = [(a, b) for a, b, _ in changes]
    editable = {code for key in (char or para or {}) for code in _EDITABLE[key]}
    if char:
        mask = [s.paragraph.interval(s.start, s.end) for s in group]
        for start, end in mask:
            _companion_properties(new, start, end, char)
            before = _raw_chars(old.binary, start, end, editable)
            after = _raw_chars(new.binary, start, end, editable)
            _require(_same_runs(before, after), "unrelated character properties")
    cursor = 0
    length = len(old.binary.text)
    for start, end in chain(mask, [(length, length)]):
        if cursor < start:
            before = _raw_chars(old.binary, cursor, start)
            after = _raw_chars(new.binary, offsets.at(cursor, after=True), offsets.at(start))
            _require(_same_runs(before, after), "unselected character properties")
        cursor = end

    # PAPX is authoritative only at real paragraph marks. In particular a
    # table's row delimiter carries the grid and is absent from DocText.
    selected = {s.paragraph.end for s in group} if para else set()
    sections = set(old.section_starts[1:])
    for match in re.finditer("[\r\x07\f]", old.binary.text):
        index = match.start()
        if match[0] == "\f" and index + 1 not in sections:
            continue
        first = old.binary.paras.at(index)
        second = new.binary.paras.at(offsets.at(index, after=True))
        if index in selected:
            # The initial style index is checked in _formatting.
            _require(first.prm == second.prm and
                     _unchanged(first.raw[2:], editable) == _unchanged(second.raw[2:], editable),
                     "unrelated paragraph properties")
        else:
            _require((first.raw, first.prm) == (second.raw, second.prm), "unselected paragraph properties")


def _segments(p, start, end):
    if start >= end:
        return
    i = bisect_right(p.spans, start, key=lambda s: s.end) if start else 0
    while i < len(p.spans):
        span = p.spans[i]
        if span.start >= end:
            break
        yield min(end, span.end) - max(start, span.start), span.char
        i += 1


def _inherited(p, selection):
    # Replacements retain the first selected character. For typing, consider
    # the preceding then the following text, never a field or object marker.
    at = selection.start
    for offset in ((at,) if at < selection.end else (at - 1, at)):
        if 0 <= offset < len(p.text) and p.text[offset] not in "\ufffc\x02":
            i = bisect_right(p.spans, offset, key=lambda s: s.end)
            span = p.spans[i]
            if not span.field and not span.char.get("special") and "symbol" not in span.char:
                return span.index + offset - span.start, span.char
    return p.end, p.mark_char


def _expected_runs(p, selected, value, char):
    cursor = 0
    for s in selected:
        yield from _segments(p, cursor, s.start)
        if char:
            for size, old in _segments(p, s.start, s.end):
                updated = {**old, **char}
                if "font" in char:
                    updated["font_other"] = char["font"]
                yield size, updated
        elif value:
            size = len(value) - value.count("\r")
            inherited = _inherited(p, s)[1]
            # Independently predict the script hint of each retained scalar.
            # Direct CHPX bytes are also checked in _replacement_properties.
            spans = list(_segments(p, s.start, s.end))
            if len(spans) > 1 and all(same_format(inherited, style) for _, style in spans):
                for length, style in spans:
                    if not size:
                        break
                    yield min(length, size), style
                    size -= min(length, size)
            if size:
                yield size, inherited
        cursor = s.end
    yield from _segments(p, cursor, len(p.text))


def _coalesce(runs):
    for props, adjacent in groupby(runs, key=itemgetter(1)):
        yield sum(length for length, _ in adjacent), props


def _same_runs(before, after):
    return all(a == b for a, b in zip_longest(_coalesce(before), _coalesce(after)))


def _replacement_properties(old, new, offsets, selection, value):
    """Check unprojected properties and identify lost mixed formatting."""
    p = selection.paragraph
    a, b = selection.interval()
    first = old.binary.chars.at(a if a < b else _inherited(p, selection)[0])
    changed = set()
    hint_end = None
    if a < b and first.stop < b:
        initial = old.formats.character(first, p.char_style_id, p.table_style)
        hint = dict(old.formats.direct_char(first)).get(0x286F)
        for run in old.binary.chars.between(first.stop, b):
            current = old.formats.character(run, p.char_style_id, p.table_style)
            changed.update(key for key in initial.keys() | current.keys()
                           if key != "font_hint" and initial.get(key) != current.get(key))
            if dict(old.formats.direct_char(run)).get(0x286F) != hint:
                hint_end = min(run.stop, b)

    def expected():
        # With uniform visible formatting, overlapping characters keep their
        # raw run properties. This includes language hints and save metadata.
        width = 0 if changed else min(b - a, len(value))
        if width:
            yield from _raw_chars(old.binary, a, a + width)
        elif p.mark and a == b == p.end and value.startswith("\r"):
            yield from _raw_chars(old.binary, p.end, p.end + 1)
            width = 1
        if width < len(value):
            yield len(value) - width, (first.raw, first.prm)

    moved = offsets.at(a)
    after = _raw_chars(new.binary, moved, moved + len(value))
    _require(_same_runs(expected(), after), "replacement character properties", p)
    if "\r" in value and p.mark:
        # Splitting a nested cell leaves the cell-end flag on its old mark.
        original = old.binary.paras.at(p.end)
        raw = original.raw[:2] + _unchanged(original.raw[2:], {0x244B})
        inserted = new.binary.paras.at(moved + value.index("\r"))
        _require((inserted.raw, inserted.prm) == (raw, original.prm), "inserted paragraph properties", p)
    # A hint can select another script's font on ambiguous characters.
    # Warn only on loss, never for preserved hints or save IDs alone.
    if hint_end is not None and (changed or hint_end > a + len(value)):
        changed.add("sprmCIdctHint")
    return changed


def _replacements(old, new, offsets, group, value, warnings):
    properties = set()
    count = 0
    anchor = None
    for selection in group:
        changed = _replacement_properties(old, new, offsets, selection, value)
        if changed:
            count += 1
            properties.update(changed)
            if anchor is None:
                anchor = {**selection.block, "offset": selection.start}
    if count and warnings is not None:
        warnings.append({
            "code": "x-docloop-doc.replacement_format",
            "message": "Replacement text inherits the first selected character's formatting. "
                       "Restoring the original text alone may not restore its mixed formatting.",
            "count": count, "first_anchor": anchor, "details": {"properties": sorted(properties)},
        })


def _formatting(p, saved, selected, value, char, para):
    if para and "style_id" in para:
        # Only the newly inserted paragraph can receive an explicit style.
        # Inheritance can legitimately change all of its effective properties.
        _require(saved[0].style_id == para["style_id"], "inserted style", p)
        return
    for part in saved:
        expected = p.para
        if para:
            expected = {**p.para, **para}
            for key, alternate in _ALTERNATIVES.items():
                if key in para:
                    expected.pop(alternate, None)
                    if alternate in part.para:
                        expected[alternate] = 0
            for name, code in (("before", 0x245B), ("after", 0x245C)):
                if f"space_{name}_pt" in para:
                    expected.pop(f"{name}_auto", None)
                    _require(not dict(part.props).get(code, b"\0")[0], "automatic paragraph spacing", p)
        _require(part.style_id == p.style_id and part.para == expected, "paragraph formatting", p)
    if p.mark:
        _require(saved[-1].mark_char == p.mark_char, "paragraph mark formatting", p)
    if len(saved) == 2:
        point = selected[0]
        at_end = p.mark and point.interval() == (p.end, p.end) and value.startswith("\r")
        expected_mark = p.mark_char if at_end else _inherited(p, point)[1]
        _require(saved[0].mark_char == expected_mark, "inserted paragraph mark", p)
    runs = _expected_runs(p, [] if para else selected, value, char)
    actual = ((s.end - s.start, s.char) for part in saved for s in part.spans)
    _require(_same_runs(runs, actual), "character formatting", p)


def _objects(p, saved, offsets):
    before = [(s.spid, s.flags, s.rect, offsets.at(s.anchor, after=True)) for s in p.shapes]
    actual = [(s.spid, s.flags, s.rect, s.anchor) for part in saved for s in part.shapes]
    _require(before == actual, "shape anchors or geometry", p)
    # Compare image payloads and grouped shapes independently of their
    # descriptors in the drawing table.
    if p.objects or any(part.objects for part in saved):
        pictures = Counter(o.get("sha256") for o in p.objects)
        _require(pictures == Counter(o.get("sha256") for part in saved for o in part.objects),
                 "drawing content", p)
    before = [(offsets.at(f.start, after=True), offsets.at(f.end), f.code, f.form, f.payload)
              for f in p.fields]
    actual = [(f.start, f.end, f.code, f.form, f.payload) for part in saved for f in part.fields]
    _require(before == actual, "fields", p)
    _require(p.revision_details == [d for part in saved for d in part.revision_details],
             "revision metadata", p)


def reopen(doc, image, group, changes, *, value=None, char=None, para=None, warnings=None):
    """Require every change and its surrounding document to survive a new read."""
    try:
        saved = Document(image, editing=True)
    except Failure as exc:
        raise Failure("unsupported_feature", f"Cannot reopen edited Word document: {exc}") from exc
    offsets = _Offsets(changes)
    _boundaries(doc, saved, changes, offsets)
    _field_tables(doc.binary, saved.binary, offsets)
    _preserved_runs(doc, saved, offsets, group, changes, char, para)
    targets = defaultdict(list)
    for s in group:
        targets[s.paragraph.start].append(s)
    structural = value is not None and "\r" in value
    # Use raw order here. A split can move a text box to a new host path
    # without changing that box's location within its own subdocument.
    paragraphs = iter(sorted(saved.paragraphs(), key=lambda p: p.start))
    for p in sorted(doc.paragraphs(), key=lambda p: p.start):
        selected = targets.get(p.start, ())
        split = bool(selected and structural)
        parts = [next(paragraphs, None) for _ in range(1 + split)]
        _require(all(part and part.story == p.story for part in parts), "paragraph structure", p)
        if not structural or split:
            _require(parts[0].path == p.path, "paragraph path", p)
        if split:
            parent, index = p.path.rsplit("/p[", 1)
            _require(parts[0].mark == "\r" and parts[1].path == f"{parent}/p[{int(index[:-1]) + 1}]",
                     "new paragraph boundary", p)
        _require(parts[0].start == offsets.at(p.start) and parts[-1].end == offsets.at(p.end, after=True)
                 and parts[-1].mark == p.mark, "paragraph boundaries", p)
        expected = p.text
        if selected and value is not None:
            expected = _patched(p.text, ((s.start, s.end, value) for s in selected))
        _require("\r".join(part.text for part in parts) == expected, "DocText", p)
        _formatting(p, parts, selected, value, char if selected else None, para if selected else None)
        _objects(p, parts, offsets)
    _require(next(paragraphs, None) is None, "paragraph count")
    if value:
        _replacements(doc, saved, offsets, group, value, warnings)
    return saved
