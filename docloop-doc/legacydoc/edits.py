"""Ordered editor/1 operations on immutable, in-memory Word binary snapshots.

Validation checks the catalog before dispatch. Each successful operation
supplies the *reopened* input for the next one, including during dry runs.
Only the workflow publishes the final image.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise

from . import save
from .binary import MAX_UNITS, units
from .errors import Failure
from .model import Document, Paragraph, scoped
from .stories import BODY
from .validation import remaining
from .verify_edits import reopen

_MAX_MATCHES = 5000
_BREAKS = {"line": "\v", "page": "\f", "column": "\x0e"}
_HYPHENS = str.maketrans("\u2011\u00ad", "\x1e\x1f")
_FATAL = frozenset({"invalid_input", "environment", "internal", "timeout"})


def _literal(value):
    return value.replace("\r\n", "\v").replace("\n", "\v")


def _text(value):
    """Encode typed line breaks and hyphens in their DocText forms."""
    value = _literal(value).translate(_HYPHENS)
    if len(value) > MAX_UNITS:
        raise Failure("unsupported_op", "Too much inserted text")
    if re.search(r"[\x00-\x08\x0a\x0c-\x1d\ud800-\udfff\ufffc\ufffe\uffff]", value):
        raise Failure("unsupported_op", "Use plain text, tabs, line breaks or a paragraph operation")
    return value


@dataclass(frozen=True, slots=True)
class _Selection:
    paragraph: Paragraph
    start: int
    end: int
    raw_boundary: int | None = None

    @property
    def text(self):
        return self.paragraph.text[self.start:self.end]

    @property
    def block(self):
        return {"story": self.paragraph.story, "path": self.paragraph.path}

    def address(self):
        return {**self.block, "start": self.start, "end": self.end}

    def interval(self, *, paragraph=False):
        for change in self.paragraph.revisions:
            if (paragraph or change["type"] == "para_format"
                    or self.start < change["end"] and self.end > change["start"]
                    or self.start == self.end and change["start"] <= self.start <= change["end"]):
                raise Failure("unsupported_op", "Selection contains pending formatting changes")
        pair = self.paragraph.interval(self.start, self.end)
        if self.raw_boundary is not None:
            # Paragraph insertion goes outside any zero-width field codes.
            # Text anchors instead address the neighboring literal text.
            return self.raw_boundary, self.raw_boundary
        return pair


def _expect(selections, expect):
    if "pid" in expect or "style" in expect and any(
        s.paragraph.style != expect["style"] for s in selections
    ):
        raise Failure("expectation_failed", "The paragraph identity or style does not match expect")
    if "text" in expect:
        expected = _literal(expect["text"])
        actual = "\r".join(s.text for s in selections)
        if actual != expected and actual != expected.translate(_HYPHENS):
            raise Failure("expectation_failed", "The selected text does not match expect")


def _matches(doc, selector, within):
    # Look for the literal Unicode spelling first. If absent, accept the
    # equivalent Word hard/optional hyphen characters emitted by _text().
    literal = _literal(selector["find"])
    if not literal:
        raise Failure("invalid_request", "Expected nonempty search text")
    if len(literal) > len(doc.binary.text):
        return
    for spelling in dict.fromkeys((literal, literal.translate(_HYPHENS))):
        pattern = None
        if selector.get("whole_word") or not selector.get("match_case", True):
            needle = re.escape(spelling)
            if selector.get("whole_word"):
                needle = r"(?<!\w)" + needle + r"(?!\w)"
            pattern = re.compile(needle, 0 if selector.get("match_case", True) else re.IGNORECASE)
        found = False
        for paragraph, start, end in scoped(doc.paragraphs(), within):
            if pattern is None:
                while (pos := paragraph.text.find(spelling, start, end)) >= 0:
                    found = True
                    start = pos + len(spelling)
                    yield _Selection(paragraph, pos, start)
            else:
                for match in pattern.finditer(paragraph.text, start, end):
                    found = True
                    yield _Selection(paragraph, *match.span())
        if found:
            return


def _find(doc, selector):
    matches = _matches(doc, selector, selector.get("within"))
    for index, match in enumerate(matches, 1):
        if index == selector.get("occurrence", 1):
            if "occurrence" not in selector and next(matches, None) is not None:
                raise Failure("ambiguous_target", "Multiple matches. Specify occurrence or within")
            return match
    raise Failure("target_not_found", "The requested occurrence was not found")


def _resolve(doc, name, target, args):
    if "find" in target:
        return [_find(doc, target)]
    if name == "table.cell_text":
        if not re.search(r"/tbl\[\d+\]\Z", target.get("path", "")):
            raise Failure("target_not_found", "Expected a table path")
        cell = f"{target['path']}/tr[{args['row']}]/tc[{args['col']}]"
        target = dict(target, path=cell)
    group = [_Selection(*item) for item in scoped(doc.paragraphs(), target)]
    first = group[0].paragraph
    if name == "table.cell_text" and first.path != cell + "/p[0]":
        raise Failure("unsupported_op", "Expected a cell with a single paragraph")
    if name == "para.insert" and first.path != target["path"]:
        raise Failure("unsupported_op", "Insert relative to a paragraph")
    if len(group) > 1:
        if name != "para.set":
            raise Failure("unsupported_op", "This edit must be within one paragraph")
        for a, b in pairwise(group):
            if a.paragraph.end + 1 != b.paragraph.start or a.paragraph.mark != "\r":
                raise Failure("unsupported_op", "Select contiguous paragraphs without tables or objects")
    return group


def _distance(value, scale=20):
    # XAS, paragraph spaces and LSPD use a maximum of 31,680 units.
    # Check before multiplication, including for unbounded JSON integers.
    if not -31680 / scale <= value <= 31680 / scale:
        raise Failure("unsupported_op", "Value outside the Word binary spacing range")
    return round(value * scale) / scale


def _character(args):
    props = args.copy()
    for name in ("font", "font_east_asia"):
        if name in props:
            font = props[name]
            if not font.strip() or re.search(r"[\x00-\x1f]", font):
                raise Failure("invalid_request", "Invalid font name")
            if units(font) > 31:
                raise Failure("unsupported_op", "Font names are limited to 31 UTF-16 units")
    for key in ("size_pt", "position_pt"):
        if key in props:
            value = props[key]
            if key == "position_pt" and not -1584 <= value <= 1584:
                raise Failure("unsupported_op", "Position outside the Word binary range")
            if value * 2 != round(value * 2):
                raise Failure("unsupported_op", "Word font sizes and baseline shifts use half points")
    if "spacing_pt" in props:
        props["spacing_pt"] = _distance(props["spacing_pt"])
    if "color" in props and props["color"] != "auto":
        props["color"] = props["color"].upper()
    for a, b in (("strike", "double_strike"), ("all_caps", "small_caps"),
                 ("superscript", "subscript")):
        if props.get(a) and props.get(b):
            raise Failure("invalid_request", f"Cannot combine {a} and {b}")
        if props.get(a):
            props[b] = False
        elif props.get(b):
            props[a] = False
    return props


def _paragraph(group, args):
    props = args.copy()
    for name in ("indent_left_pt", "indent_right_pt", "indent_first_line_pt",
                 "space_before_pt", "space_after_pt"):
        if name in props:
            props[name] = _distance(props[name])
    if "line_spacing" in props:
        line = props["line_spacing"]
        rule = line["rule"]
        if rule == "single":
            props["line_spacing"] = {"rule": "single"}
        else:
            value = _distance(line.get("value", 0), 240 if rule == "multiple" else 20)
            if value <= 0:
                raise Failure("invalid_request", "Line spacing requires a positive value")
            props["line_spacing"] = ({"rule": "single"} if rule == "multiple" and value == 1
                                     else {"rule": rule, "value": value})
    if "outline_level" in props and any(
        1 <= s.paragraph.style_id <= 9 and s.paragraph.style_id != props["outline_level"] for s in group
    ):
        raise Failure("unsupported_op", "Built-in heading styles determine their outline levels")
    return props


def _write(doc, group, value=None, *, char=None, para=None, warnings=None):
    """Prepare a whole operation before accepting any change to the snapshot."""
    if value is None:
        raw = [s.interval(paragraph=bool(para)) for s in group]
        start, end = ((group[0].paragraph.start, group[-1].paragraph.end)
                      if para else (raw[0][0], raw[-1][1]))
        image, method = save.rewrite(doc, start, end, char=char, para=para)
        changes = []
    else:
        structural = "\r" in value
        ranges = [(s, s.interval(paragraph=structural)) for s in group]
        edits = [(s, r) for s, r in ranges if s.text != value]
        if not edits:
            return doc, []
        group = [s for s, _ in edits]
        # Text boxes occur in host paragraph order in DocText, but live in
        # different subdocuments in the binary. All offsets are pre-edit.
        changes = sorted((a, b, value) for _, (a, b) in edits)
        cp = doc.binary.coords.cp
        size = doc.binary.bounds[-1] + len(changes) * units(value)
        size -= sum(cp(b) - cp(a) for a, b, _ in changes)
        if size > MAX_UNITS:
            raise Failure("unsupported_op", "Edited document exceeds the UTF-16 length limit")
        if len(changes) == 1:
            image, method = save.rewrite(doc, *changes[0])
        else:
            image, method = save.rewrite_many(doc, changes)
    saved = reopen(doc, image, group, changes, value=value, char=char, para=para, warnings=warnings)
    return saved, [method] if image != doc.binary.source else []


def _replace_all(doc, args, expect, warnings):
    value = _text(args["replace"])
    matches = []
    for selection in _matches(doc, args, {"story": BODY}):
        _expect([selection], expect)
        matches.append(selection)
        if len(matches) > _MAX_MATCHES or len(matches) * len(value) > MAX_UNITS:
            raise Failure("unsupported_op", "Replace All exceeds the edit limits")
    if not matches:
        raise Failure("target_not_found", "No text to replace")
    return (*_write(doc, matches, value, warnings=warnings), None, None)


def _insert_paragraph(doc, name, selected, args):
    before = args.get("position") == "before"
    split = name == "para.split"
    offset = selected.start if before or split else selected.end
    p = selected.paragraph
    boundary = None if split else (p.start if before else p.end)
    point = _Selection(p, offset, offset, boundary)
    text = _text(args.get("text", ""))
    value = text + "\r" if before else "\r" + text
    block = selected.block
    parent, index = block["path"].rsplit("/p[", 1)
    path = block["path"] if before else f"{parent}/p[{int(index[:-1]) + 1}]"
    after = {**block, "path": path}
    if "style" in args:
        styles = [i for i, style in enumerate(doc.formats.styles)
                  if style and style.kind == 1 and style.name == args["style"]]
        if not styles:
            raise Failure("target_not_found", "Unknown paragraph style")
        if len(styles) > 1:
            raise Failure("ambiguous_target", "Multiple paragraph styles have that name")
    saved, methods = _write(doc, [point], value)
    if "style" in args:
        target = _resolve(saved, "para.insert", after, {})
        if target[0].paragraph.style_id != styles[0]:
            saved, extra = _write(saved, target, para={"style_id": styles[0]})
            methods += extra
    return saved, methods, selected.address() if split else block, after


def _edit(doc, op, warnings):
    if "_error" in op:
        raise Failure(op["_error"]["code"], op["_error"]["message"])
    name, args, expect = op["op"], op.get("args", {}), op.get("expect", {})
    if name == "text.replace_all":
        return _replace_all(doc, args, expect, warnings)
    group = _resolve(doc, name, op["target"], args)
    _expect(group, expect)
    selection = group[0]
    if name in ("para.insert", "para.split"):
        return _insert_paragraph(doc, name, selection, args)
    address = selection.address() if len(group) == 1 else op["target"]
    if name == "char.set":
        if selection.start == selection.end:
            raise Failure("invalid_request", "Select characters to format")
        return (*_write(doc, group, char=_character(args)), address, address)
    if name == "para.set":
        return (*_write(doc, group, para=_paragraph(group, args)), address, address)
    if name == "break.insert":
        if args["kind"] not in _BREAKS:
            raise Failure("unsupported_op", "Section breaks are unsupported")
        value = _BREAKS[args["kind"]]
    elif name in ("text.replace", "text.insert", "table.cell_text", "text.delete"):
        value = _text(args.get("text", ""))
    else:
        raise Failure("unsupported_op", f"Unsupported operation {name}")
    after = {**address, "end": selection.start + len(value)}
    return (*_write(doc, group, value, warnings=warnings), address, after)


def apply_ops(doc: Document, params: dict, *, deadline=None, warnings=None) -> tuple[dict, bytes, str]:
    """Apply validated ops. A failure leaves the previous document untouched."""
    if "track" in params:
        raise Failure("unsupported_op", "Tracked edits are unsupported")
    if doc.has_text_revisions:
        raise Failure("unsupported_feature", "Accept or reject pending text revisions before editing")
    initial = doc
    results, methods, notices = [], [], []
    formatted = False
    for index, op in enumerate(params["ops"]):
        remaining(deadline)
        step_warnings = []
        try:
            saved, labels, resolved, after = _edit(doc, op, step_warnings)
        except Failure as exc:
            exc.op_index = index
            if params.get("atomic", True) or exc.code in _FATAL:
                raise
            results.append({"index": index, "status": "skipped", "error": exc.as_dict()})
        else:
            doc = saved
            methods.extend(labels)
            formatted |= op["op"] in ("char.set", "para.set")
            for item in step_warnings:
                item["details"]["op_index"] = index
                notices.append(item)
            results.append({"index": index, "status": "ok", "resolved": resolved, "after": after})
    # A canceled text change can return the source bytes. Explicit formatting
    # can change script-specific properties absent from the public projection.
    if (not formatted and doc is not initial and doc.binary.text == initial.binary.text
            and doc.inspect(detail="format") == initial.inspect(detail="format")):
        doc = initial
    remaining(deadline)
    method = "+".join(dict.fromkeys(methods))
    if initial.binary.source == doc.binary.source:
        method = "unchanged"
    if warnings is not None:
        warnings.extend(notices)
    return {"results": results}, doc.binary.source, method
