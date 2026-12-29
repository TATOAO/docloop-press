"""Compare full-text editor/1 inspections without inventing page coordinates.

Evidence holds DocText locations. Character properties are compared on aligned
text, independently of the way a writer split that text into formatting runs.
"""

import json
from bisect import bisect_right
from collections import Counter
from itertools import zip_longest
from operator import itemgetter

from rapidfuzz.distance import LCSseq, Levenshtein, Postfix, Prefix

from .errors import Failure

_WINDOW = 4096
_MAX_CHANGES = 50_000
_CONTEXT = 32
_INDENTS = "x-docloop-doc.indents"
_SECTION_FIELDS = (
    "page_width_pt", "page_height_pt", "orientation", "headers", "footers", "margin_left_pt",
    "margin_right_pt", "margin_top_pt", "margin_bottom_pt", "header_distance_pt",
    "footer_distance_pt", "gutter_pt", "grid_pitch_pt", "grid", "char_space_pt", "break",
    "different_first_page", "vertical_alignment", "columns", "column_gap_pt", "column_gaps_pt",
    "column_widths_pt", "page_number_start", "number_format", "x-docloop-doc.section_revision",
)
_PROPERTY_LABELS = {
    "format.style": ("paragraph", "Paragraph style"),
    "format.para": ("paragraph", "Paragraph formatting"),
    "format.char": ("character", "Character formatting"),
    "structure.section": ("section", "Section settings"),
}


def _matches(a, b, metric):
    """Exact common ends and bounded alignment of the remaining interior.

    A large replacement must not allocate an edit matrix for the whole file.
    Consume at least half a window on one side at a time, looking ahead up
    to a full window to avoid splitting edits at an arbitrary cutoff.
    """
    i = j = Prefix.similarity(a, b)
    if i:
        yield 0, 0, i
    tail = min(Postfix.similarity(a, b), min(len(a), len(b)) - i)
    n, m = len(a) - tail, len(b) - tail
    while i < n and j < m:
        x, y = min(n, i + _WINDOW), min(m, j + _WINDOW)
        for tag, p, q, r, s in metric.opcodes(a[i:x], b[j:y]):
            if tag == "equal":
                yield i + p, j + r, q - p
            if (x < n or y < m) and max(q, s) >= _WINDOW // 2:
                break
        i += q
        j += s
    if tail:
        yield n, m, tail
    yield len(a), len(b), 0


def _parts(a, b, metric):
    """Yield maximal equal and changed spans in reading order."""
    p = q = i = j = 0
    for x, y, size in _matches(a, b, metric):
        if x != i or y != j:
            if i > p:
                yield True, p, i, q, j
            yield False, i, x, j, y
            p, q = x, y
        i, j = x + size, y + size
    if i > p:
        yield True, p, i, q, j


def _canonical(block, index):
    mapping = block.get("map")
    if not mapping:
        return index
    view, canonical, _ = mapping[bisect_right(mapping, index, key=itemgetter(0)) - 1]
    return canonical + index - view


def _location(story, block, start=0, end=None):
    if block is None:
        return None
    target = {"story": story, "path": block["path"]}
    if block["type"] == "tbl":
        return {"block": target, "rows": block.get("rows"), "cols": block.get("cols")}
    if "pid" in block:
        target["pid"] = block["pid"]
    text = block["text"]
    if end is None:
        end = len(text)
    # At a projection gap each endpoint belongs to the visible character on
    # the inside of the range. A collapsed range must stay collapsed.
    a = _canonical(block, start)
    b = _canonical(block, end - 1) + 1 if end > start else a
    side = {
        "range": {**target, "start": a, "end": b},
        "text": text[start:end],
        "before": text[max(0, start - _CONTEXT):start],
        "after": text[end:end + _CONTEXT],
    }
    if a < b and "runs" in block:
        runs = block["runs"]
        i = bisect_right(runs, a, key=itemgetter("end"))
        while i < len(runs) and runs[i]["start"] < b:
            if runs[i]["char"].get("hidden"):
                side["hidden"] = True
                break
            i += 1
    return side


def _runs(block):
    """Effective character properties in visible offsets, merging split runs."""
    runs = block["runs"]
    result = []

    def append(end, props):
        if result and result[-1][1] == props:
            result[-1] = end, props
        else:
            result.append((end, props))

    i = 0
    for view, start, length in block.get("map") or [(0, 0, len(block["text"]))]:
        pos, end = start, start + length
        while pos < end:
            while i < len(runs) and runs[i]["end"] <= pos:
                i += 1
            run = runs[i] if i < len(runs) else None
            if not run or run["start"] > pos:
                pos = min(end, run["start"]) if run else end
                append(view + pos - start, {})
            else:
                pos = min(end, run["end"])
                append(view + pos - start, run.get("char", {}))
    return result


def _char_changes(left, right, i, end, j, stop):
    if i == end or j == stop:
        return  # an insertion or deletion has no counterpart
    a = bisect_right(left, i, key=itemgetter(0))
    b = bisect_right(right, j, key=itemgetter(0))
    if end - i != stop - j:
        # Different-length replacements have no character-wise alignment.
        # Compare whole spans only when each side has uniform formatting.
        x, old = left[a]
        y, new = right[b]
        if x >= end and y >= stop and old != new:
            yield i, end, j, stop, old, new
        return
    while i < end:
        x, old = left[a]
        y, new = right[b]
        size = min(end - i, x - i, y - j)
        if old != new:
            yield i, i + size, j, j + size, old, new
        i += size
        j += size
        a += i == x
        b += j == y


def _check_limit(count):
    if count >= _MAX_CHANGES:
        raise Failure("unsupported_feature", f"More than {_MAX_CHANGES} content differences")


def _inline_changes(a, b, formatting):
    """Keep text hunks separate from formatting that spans a replacement."""
    compare_runs = formatting and "runs" in a and "runs" in b
    if compare_runs:
        left, right = _runs(a), _runs(b)
    changes = []
    previous = None
    for equal, i, end, j, stop in _parts(a["text"], b["text"], Levenshtein):
        if not equal:
            _check_limit(len(changes))
            changes.append((i, end, j, stop, None, None))
        if not compare_runs:
            continue
        for p, q, r, s, old, new in _char_changes(left, right, i, end, j, stop):
            if previous is not None:
                x, y, u, v, prior, current = changes[previous]
                if y == p and v == r and prior == old and current == new:
                    changes[previous] = (x, q, u, s, old, new)
                    continue
            _check_limit(len(changes))
            previous = len(changes)
            changes.append((p, q, r, s, old, new))
    return changes


def _block_key(block):
    children = tuple(_block_key(child) for child in block.get("children", []))
    if block["type"] == "tbl":
        return "tbl", block.get("rows"), block.get("cols"), children
    return "p", block["text"], children


def _similarity(a, b):
    if a["type"] != b["type"]:
        return -1
    if a["type"] == "tbl":
        return sum(a.get(k) == b.get(k) for k in ("rows", "cols"))
    # Sample both ends. This is a tie-breaker for pairing blocks, never the
    # reported difference, which always uses the full text.
    x, y = a["text"], b["text"]
    return Levenshtein.normalized_similarity(x[:128] + x[-128:], y[:128] + y[-128:])


def _pairs(left, right):
    """Prefer a neighbouring edited paragraph over an unrelated insertion."""
    if not left or not right or len(left) == len(right):
        yield from zip_longest(left, right)
    elif len(left) > len(right):
        for y, x in _pairs(right, left):
            yield x, y
    else:
        j = 0
        for i, x in enumerate(left):
            # Allow bounded lookahead, reserving a match for every later block.
            limit = min(j + 8, len(right) - len(left) + i + 1)
            k = max(range(j, limit), key=lambda pos: _similarity(x, right[pos]))
            for y in right[j:k]:
                yield None, y
            yield x, right[k]
            j = k + 1
        for y in right[j:]:
            yield None, y


def _containers(parent):
    """Group children by cell or text box relative to a possibly moved block."""
    groups = {}
    for block in (parent or {}).get("children", []):
        key = block["path"][len(parent["path"]):].rsplit("/", 1)[0]
        groups.setdefault(key, []).append(block)
    return groups


def _sections(sections):
    # The index locates the page style in this inspection. It is not a
    # property of the style and may shift after inserting another section.
    result = []
    for i, section in enumerate(sections):
        props = {key: section[key] for key in _SECTION_FIELDS
                 if key in section and section[key] != {}}
        result.append({"section": section.get("index", i), "properties": props})
    return result


def _section_pairs(left, right):
    if len(left) == len(right):
        yield from zip(left, right)
        return
    # Anchor unchanged sections so one insertion does not appear as a
    # sequence of unrelated paper-size or header changes.
    tokens = {}

    def token(side):
        key = json.dumps(side["properties"], sort_keys=True)
        return tokens.setdefault(key, len(tokens))

    a, b = ([token(item) for item in side] for side in (left, right))
    for equal, i, end, j, stop in _parts(a, b, LCSseq):
        if not equal:
            yield from zip_longest(left[i:end], right[j:stop])


def _revisions(block):
    stamps = block.get("x-docloop-doc.revision_data", [])
    result = []
    for i, mark in enumerate(block.get("revisions", [])):
        # Local IDs also change when a preceding paragraph becomes longer.
        item = {key: value for key, value in mark.items() if key != "id"}
        if i < len(stamps):
            stamp = stamps[i]
            if isinstance(stamp, dict):
                item.update({k: stamp[k] for k in ("data", "row", "paragraph_mark", "hidden_range", "history_sha256")
                             if k in stamp})
            else:
                item["data"] = stamp
        result.append(item)
    return result


def _whole(story, block):
    """Include nonprinting evidence on one-sided paragraph and table changes."""
    if not block:
        return None
    side = _location(story, block)
    if block.get("revisions"):
        side["revisions"] = _revisions(block)
    for name in ("objects", "fields", "grid", "section_break", "comment", "references", "anchors"):
        if value := block.get("x-docloop-doc." + name):
            side[name] = value
    return side


def _objects_equal(a, b, old, new):
    if old == new:
        return True
    if a["text"] == b["text"] or len(old) != len(new):
        return False
    # A preceding insertion can move an otherwise unchanged field or
    # picture. Compare offsets in aligned text, not raw source coordinates.
    spans = list(_parts(a["text"], b["text"], Levenshtein))
    ends = [part[2] for part in spans]
    for x, y in zip(old, new, strict=True):
        if {**x, "offset": 0} != {**y, "offset": 0}:
            return False
        pos = x["offset"]
        i = bisect_right(ends, pos)
        possible = set()
        for equal, start, end, left, right in spans[max(0, i - 2):i + 1]:
            if start <= pos <= end:
                if equal or end - start == right - left:
                    possible.add(left + pos - start)
                if pos == start:
                    possible.add(left)
                if pos == end:
                    possible.add(right)
        if y["offset"] not in possible:
            return False
    return True


def _same_marks(a, b, old, new):
    if old == new:
        return True
    if a["type"] != "p" or "map" in a or "map" in b or len(old) != len(new):
        return False

    if any((x["end"] - x["start"] != y["end"] - y["start"] or
            a["text"][x["start"]:x["end"]] != b["text"][y["start"]:y["end"]])
           for x, y in zip(old, new, strict=True)):
        return False

    def endpoints(marks):
        for mark in marks:
            yield {"offset": mark["start"], **{k: v for k, v in mark.items() if k not in ("start", "end")}}
            yield {"offset": mark["end"]}

    # The same marked span can move when plain text is inserted before it.
    # Compare both endpoints against the independent text alignment.
    return _objects_equal(a, b, list(endpoints(old)), list(endpoints(new)))


class _Comparison:
    def __init__(self, formatting):
        self.formatting = formatting
        self.diffs = []

    def add(self, kind, unit, left, right, message, size=1):
        _check_limit(len(self.diffs))
        # Severity grows with affected character count, including the mark
        # for an empty paragraph. Structural edits have at least unit weight.
        size = max(size, len((left or {}).get("text", "")), len((right or {}).get("text", "")))
        self.diffs.append({
            "id": f"d{len(self.diffs)}", "kind": kind,
            "level": 3 if unit in ("text", "character") else 1,
            "severity": size / (size + 1), "confidence": 1.0, "root_cause": True,
            "message": message, "evidence": {"unit": unit, "left": left, "right": right},
        })

    def properties(self, kind, left, right, old, new):
        keys = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
        if keys:
            left["properties"] = {k: old.get(k) for k in keys}
            right["properties"] = {k: new.get(k) for k in keys}
            unit, name = _PROPERTY_LABELS[kind]
            if left.get("settings"):
                unit, name = "settings", "Document settings"
            elif left.get("paragraph_mark"):
                name = "Paragraph mark formatting"
            elif keys == ["section_break"]:
                name = "Section break"
            self.add(kind, unit, left, right, name + " changed", len(keys))

    def sections(self, left, right):
        for a, b in _section_pairs(_sections(left), _sections(right)):
            if a is None or b is None:
                self.add("structure.section", "section", a, b,
                         "Section inserted" if b else "Section deleted")
            else:
                self.properties("structure.section", a, b, a["properties"], b["properties"])

    def settings(self, left, right):
        if left.get("track_revisions") != right.get("track_revisions"):
            self.add("revision.change", "settings",
                     {"track_revisions": left.get("track_revisions")},
                     {"track_revisions": right.get("track_revisions")}, "Track changes setting changed")
        keys = (left.keys() & right.keys()) - {"track_revisions"}
        old, new = ({k: v[k] for k in keys} for v in (left, right))
        if self.formatting and old != new:
            self.properties("structure.section", {"settings": True}, {"settings": True}, old, new)

    def revisions(self, story, a, b):
        old, new = _revisions(a), _revisions(b)
        if _same_marks(a, b, old, new):
            return
        kind = "insert" if not old else "delete" if not new else "change"
        verb = {"insert": "added", "delete": "removed", "change": "changed"}[kind]
        mismatch = next(i for i, (x, y) in enumerate(zip_longest(old, new)) if x != y)

        def side(block, marks):
            # If the final text is shared, highlight the same characters on
            # both sides even when one file no longer contains a revision.
            target_marks = (old or new) if a.get("text") == b.get("text") and not marks else marks
            if target_marks and block["type"] == "p" and "map" not in block:
                pos = target_marks[min(mismatch, len(target_marks) - 1)]
                target = _location(story, block, pos["start"], pos["end"])
            else:
                target = _location(story, block)
            return {**target, "revisions": marks}

        self.add("revision." + kind, "revision", side(a, old), side(b, new),
                 "Revision marks " + verb)

    def paragraph(self, story, a, b):
        self.revisions(story, a, b)
        comment = "x-docloop-doc.comment"
        if a.get(comment) != b.get(comment):
            self.add("comment.change", "comment", {**_location(story, a), "comment": a.get(comment, {})},
                     {**_location(story, b), "comment": b.get(comment, {})}, "Comment details changed")
        ref = "x-docloop-doc.references"
        old, new = a.get(ref, []), b.get(ref, [])
        if not _objects_equal(a, b, old, new):
            kind = "insert" if not old else "delete" if not new else "change"
            self.add("comment." + kind, "comment", {**_location(story, a), "references": old},
                     {**_location(story, b), "references": new}, "Comment anchors changed")
        boundary = "x-docloop-doc.section_break"
        if a.get(boundary) != b.get(boundary):
            self.properties("structure.section", _location(story, a), _location(story, b),
                            {"section_break": bool(a.get(boundary))}, {"section_break": bool(b.get(boundary))})
        for name, label in (("fields", "Field instructions, results or state"),
                            ("objects", "Drawing objects"), ("anchors", "Bookmark or note anchors")):
            key = "x-docloop-doc." + name
            old, new = a.get(key, []), b.get(key, [])
            if not _objects_equal(a, b, old, new):
                self.add("structure.object", "object", {**_location(story, a), name: old},
                         {**_location(story, b), name: new}, label + " changed")
        if self.formatting:
            mark = "x-docloop-doc.mark"
            if mark in a and mark in b and a[mark] != b[mark]:
                left, right = ({**_location(story, p, len(p["text"])), "paragraph_mark": True} for p in (a, b))
                self.properties("format.char", left, right, a[mark], b[mark])
            label = "x-docloop-doc.label"
            if a.get(label) != b.get(label):
                self.properties("format.para", _location(story, a), _location(story, b),
                                {label: a.get(label)}, {label: b.get(label)})
            if "style" in a and "style" in b and a["style"] != b["style"]:
                self.properties("format.style", _location(story, a), _location(story, b),
                                {"style": a["style"]}, {"style": b["style"]})
            # Older snapshots stored character-relative indents separately.
            old, new = (a["para"], b["para"]) if "para" in a and "para" in b else ({}, {})
            if a.get(_INDENTS):
                old = {**old, _INDENTS: a[_INDENTS]}
            if b.get(_INDENTS):
                new = {**new, _INDENTS: b[_INDENTS]}
            if old != new:
                self.properties("format.para", _location(story, a), _location(story, b), old, new)
        for i, end, j, stop, old, new in _inline_changes(a, b, self.formatting):
            if old is None:
                action = "insert" if i == end else "delete" if j == stop else "replace"
                verb = {"insert": "inserted", "delete": "deleted", "replace": "replaced"}[action]
                self.add("content." + action, "text", _location(story, a, i, end),
                         _location(story, b, j, stop), f"Text {verb}")
            else:
                self.properties("format.char", _location(story, a, i, end),
                                _location(story, b, j, stop), old, new)

    def table(self, story, a, b):
        left, right = _location(story, a), _location(story, b)
        if a and b:
            self.revisions(story, a, b)
        if not a or not b:
            self.add("structure.table", "table", _whole(story, a), _whole(story, b),
                     "Table inserted" if b else "Table deleted")
        elif any(left[key] != right[key] for key in ("rows", "cols")):
            self.add("structure.table", "table", left, right, "Table dimensions changed")
        else:
            shape = "x-docloop-doc.grid"
            if self.formatting and shape in a and shape in b and a[shape] != b[shape]:
                self.add("structure.table", "table", {**left, "grid": a[shape]},
                         {**right, "grid": b[shape]}, "Table properties changed")
            # Unchanged dimensions. Editing a cell to repeat its neighbour must not
            # move the difference into the neighbouring cell.
            self.groups(story, _containers(a), _containers(b))
            return
        self.blocks(story, (a or {}).get("children", []), (b or {}).get("children", []))

    def blocks(self, story, left, right):
        # Integer tokens compare by equality, even for texts with colliding hashes.
        tokens = {}
        a, b = ([tokens.setdefault(_block_key(x), len(tokens)) for x in side]
                for side in (left, right))
        for _, i, end, j, stop in _parts(a, b, LCSseq):
            for x, y in _pairs(left[i:end], right[j:stop]):
                if x == y:
                    continue
                if x and y and x["type"] != y["type"]:
                    self.blocks(story, [x], [])
                    self.blocks(story, [], [y])
                    continue
                elif (x or y)["type"] == "tbl":
                    self.table(story, x, y)
                    continue
                elif not x or not y:
                    self.add("content.insert" if y else "content.delete", "paragraph",
                             _whole(story, x), _whole(story, y),
                             "Paragraph inserted" if y else "Paragraph deleted")
                else:
                    self.paragraph(story, x, y)
                if (x or {}).get("children") or (y or {}).get("children"):
                    self.groups(story, _containers(x), _containers(y))

    def groups(self, story, left, right):
        for key in dict.fromkeys((*left, *right)):
            self.blocks(story or key, left.get(key, []), right.get(key, []))


def compare_content(left: dict, right: dict, left_sha256: str, right_sha256: str, *,
                    formatting: bool = True) -> dict:
    """Return a content report for two complete text or format inspections."""
    comparison = _Comparison(formatting)
    if "sections" in left and "sections" in right:
        comparison.sections(left["sections"], right["sections"])
    if "settings" in left and "settings" in right and left["settings"] != right["settings"]:
        comparison.settings(left["settings"], right["settings"])
    comparison.groups(None, *({s["story"]: s["blocks"] for s in doc["stories"]}
                              for doc in (left, right)))
    diffs = comparison.diffs
    counts = Counter(d["kind"].removeprefix("structure.").partition(".")[0] for d in diffs)
    metrics = {f"x-docloop-doc.{name}_changes": {"value": counts[group]}
               for name, group in (("text", "content"), ("format", "format"),
                                    ("table", "table"), ("section", "section"),
                                    ("object", "object"), ("revision", "revision"), ("comment", "comment"))}
    return {
        "schema": "docloop.diff/1", "mode": "content",
        "left": {"sha256": left_sha256}, "right": {"sha256": right_sha256},
        "metrics": metrics, "first_divergence": "d0" if diffs else None, "diffs": diffs,
    }
