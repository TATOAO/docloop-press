"""Reopen the larger edits and check the files that previously lost fields."""

from __future__ import annotations

from legacydoc.files import write_json

from .streams import audit, raw
from .verify import (
    _blocks,
    _check_content,
    _cli,
    _one_edit,
    _paragraphs,
    _read,
    _requested_range,
    _sha,
)


def _format_inverse(snapshot, where):
    """A typed replacement inherits its first character's formatting."""
    block = dict(_blocks(snapshot))[where["story"], where["path"]]
    start, end = where["start"], where["end"]
    runs = [r for r in block["runs"] if r["start"] < end and r["end"] > start]
    inherited = runs[0]["char"]
    ops = []
    for run in runs[1:]:
        props = {key: value for key, value in run["char"].items() if inherited.get(key) != value}
        if props:
            selection = {**where, "start": run["start"], "end": min(end, run["end"])}
            ops.append({"op": "char.set", "target": selection, "args": props})
    return ops


def reverse(doc, saved, comparison, operation, out, *, fixed, fonts, dpi):
    """Resolve the inverse independently in the original canonical inspection."""
    before = _read(comparison / "left/inspect.json")
    where = _requested_range(_paragraphs(before), operation)
    format_ops = _format_inverse(before, where)
    new, old = operation["args"]["text"], operation["expect"]["text"]
    where["end"] = where["start"] + len(new)
    inverse = {"op": "text.replace", "target": where,
               "expect": {"text": new}, "args": {"text": old}}
    path = out / "inverse.json"
    write_json(path, [inverse])
    reply = _cli(out / "undo", "apply", saved, "--ops", path)
    restored = out / "undo/edited.doc"
    if reply["result"]["output"]["sha256"] != _sha(restored):
        raise ValueError("The inverse edit returned a different file")
    if raw(doc) != raw(restored):
        raise ValueError("The inverse failed to restore all DOC stories and field descriptors")

    result = {"text_only_sha256": _sha(restored), "format_inverse": format_ops,
              "raw_stories_and_fields_restored": True}
    if fixed and doc.read_bytes() != restored.read_bytes():
        raise ValueError("A fixed-width edit failed to restore the original bytes")
    if format_ops:
        # A text-only inverse cannot reintroduce the original mixed runs.
        # Require the predicted differences before applying format operations.
        check = out / "text-only-undo-comparison"
        _cli(check, "compare", doc, restored, "--content-only")
        diffs = _read(check / "report.json")["diffs"]
        block = dict(_blocks(before))[where["story"], where["path"]]
        first = next(r["char"] for r in block["runs"] if r["start"] <= where["start"] < r["end"])
        for op, diff in zip(format_ops, diffs, strict=True):
            left, right = (diff["evidence"][side] for side in ("left", "right"))
            if (diff["kind"] != "format.char" or left["range"] != op["target"]
                    or right["range"] != op["target"] or left["properties"] != op["args"]
                    or right["properties"] != {key: first[key] for key in op["args"]}):
                raise ValueError("The text-only inverse changed unexpected formatting")
        write_json(out / "restore-format.json", format_ops)
        _cli(out / "restore-format", "apply", restored, "--ops", out / "restore-format.json")
        restored = out / "restore-format/edited.doc"
        if raw(doc) != raw(restored):
            raise ValueError("Restoring formatting altered text or field descriptors")
    if not fixed:
        folder = out / "undo-comparison"
        _cli(folder, "compare", doc, restored, "--no-html", "--dpi", dpi, fonts=fonts)
        if (_read(folder / "report.json")["diffs"] or _read(folder / "visual.json")["diffs"]
                or _read(folder / "left/inspect.json") != _read(folder / "right/inspect.json")
                or _sha(folder / "left/document.pdf") != _sha(folder / "right/document.pdf")):
            raise ValueError("The inverse changed the inspection or the rendered PDF")
    return {**result, "identical_bytes": doc.read_bytes() == restored.read_bytes(),
            "restored_sha256": _sha(restored)}


def _extra_report(folder, ops):
    """Match the reported deltas to the requested paragraph, text and format edits."""
    before, after = [_read(folder / side / "inspect.json") for side in ("left", "right")]
    a, b = _paragraphs(before), _paragraphs(after)
    diffs = _read(folder / "report.json")["diffs"]
    changes = [d for d in diffs if d["kind"].startswith("content.")]
    op = ops[0]
    if op["op"] == "para.insert":
        item, = changes
        evidence = item["evidence"]
        expected = list(a.values())
        anchor = op["target"]["story"], op["target"]["path"]
        index = list(a).index(anchor) + (op["args"]["position"] == "after")
        text = op["args"]["text"]
        expected.insert(index, text)
        if list(b.values()) != expected:
            raise ValueError("Unexpected text after paragraph insertion")
        story, path = list(b)[index]
        where = {"story": story, "path": path, "start": 0, "end": len(text)}
        if (item["kind"] != "content.insert" or evidence["left"] is not None
                or evidence["right"]["text"] != text or evidence["right"]["range"] != where):
            raise ValueError("Misreported paragraph insertion")
    elif op["op"] == "char.set":
        if a != b or changes:
            raise ValueError("Formatting changed the document text")
    else:
        where = _requested_range(a, op)
        _one_edit(a, b, where, op["expect"]["text"], op["args"]["text"])
        _check_content({"diffs": changes}, a, b)

    kinds = {"char.set": "format.char", "para.set": "format.para"}
    required = [op for op in ops if op["op"] in kinds]
    if len(diffs) != len(changes) + len(required):
        raise ValueError("Unexpected additional differences")
    for op in required:
        diff, = (d for d in diffs if d["kind"] == kinds[op["op"]])
        right = diff["evidence"]["right"]
        destination = _requested_range(b, op)
        paragraph = dict(_blocks(after))[destination["story"], destination["path"]]
        if op["op"] == "para.set":
            destination = {**destination, "start": 0, "end": len(paragraph["text"])}
            styles = [paragraph["para"]]
        else:
            styles = [run["char"] for run in paragraph["runs"]
                      if run["start"] < destination["end"] and run["end"] > destination["start"]]
        if right["range"] != destination or right["properties"] != op["args"]:
            raise ValueError("Misreported format destination or properties")
        if not styles or any(style[key] != value for style in styles for key, value in op["args"].items()):
            raise ValueError("Requested formatting is absent from the reopened document")
    return [d["kind"] for d in diffs]


def extra_edit(doc, ops, out, *, fonts, dpi):
    """Apply independently of the fixed edit, then compare from fresh processes."""
    out.mkdir()
    path = out / "ops.json"
    write_json(path, ops)
    reply = _cli(out / "apply", "apply", doc, "--ops", path)
    saved = out / "apply/edited.doc"
    result = reply["result"]
    if ([op["status"] for op in result["results"]] != ["ok"] * len(ops)
            or result["output"]["sha256"] != _sha(saved) or _sha(doc) == _sha(saved)):
        raise ValueError("The extra edit was missing or incomplete")
    summary = {"save_method": reply["provenance"]["x-docloop-doc.save_method"],
               "saved_sha256": _sha(saved), "raw": audit(doc, saved, ops)}
    comparison = out / "comparison"
    response = _cli(comparison, "compare", doc, saved, "--dpi", dpi, "--no-html", fonts=fonts)
    summary["warnings"] = sorted({w.get("feature", w["code"]) for job in (reply, response)
                                  for w in job["warnings"]})
    report, visual = (_read(comparison / name) for name in ("report.json", "visual.json"))
    for side, source in (("left", doc), ("right", saved)):
        if (report[side]["sha256"] != _sha(source)
                or visual[side]["sha256"] != _sha(comparison / side / "document.pdf")):
            raise ValueError("Comparison reported different inputs")
    summary["changes"] = _extra_report(comparison, ops)
    regions = visual["diffs"]
    if not any(d["kind"] == "visual.region" and d["evidence"]["changed_pixels"] > 0 for d in regions):
        raise ValueError("A visible extra edit produced no pixel change")
    summary["visual_diffs"] = len(regions)
    if len(ops) == 1 and ops[0]["op"] in ("text.replace", "table.cell_text"):
        summary["reverse"] = reverse(doc, saved, comparison, ops[0], out, fixed=False,
                                     fonts=fonts, dpi=dpi)
    return summary
