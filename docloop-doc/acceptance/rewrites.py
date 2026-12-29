"""Exercise growing replacements and both kinds of formatting on every pinned DOC."""

from __future__ import annotations

import argparse
import json
import platform
import sys
from contextlib import nullcontext
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from legacydoc.files import write_json

from .extra_edits import extra_edit
from .inputs import MANIFEST, pairs, source
from .streams import audit
from .suite import _stage, runtime_sha256
from .verify import _blocks, _cli, _paragraphs, _read, _requested_range, _sha


def _jobs(op, where):
    """Same independent trials for each source, including the restricted forms."""
    yield "growth", {**op, "args": {**op["args"], "text": op["args"]["text"] + " (v2)"}}
    for kind, settings in (("char", {"color": "A34787", "underline": "single"}),
                           ("para", {"alignment": "right", "space_after_pt": 7.5})):
        yield kind, {"op": f"{kind}.set", "target": where, "expect": op["expect"], "args": settings}


def _restyle(runs, start, end, props):
    """Predict all run boundaries independently, retaining every other property."""
    result = []
    for run in runs:
        lo, hi = run["start"], run["end"]
        edges = [lo, *(i for i in (start, end) if lo < i < hi), hi]
        for left, right in pairwise(edges):
            char = run["char"]
            if start <= left and right <= end:
                char = {**char, **props}
            if result and result[-1]["char"] == char and result[-1]["end"] == left:
                result[-1]["end"] = right
            else:
                result.append({"start": left, "end": right, "char": char})
    return result


def _format_check(before, after, op, report):
    """Check a complete inspection and the localized report, including unchanged text."""
    where, props = op["target"], op["args"]
    block = dict(_blocks(before))[where["story"], where["path"]]
    if block["text"][where["start"]:where["end"]] != op["expect"]["text"]:
        raise ValueError("Unexpected formatting target")
    kind = op["op"].split(".")[0]
    if kind == "para":
        key, value = "para", {**block["para"], **props}
        where = {**where, "start": 0, "end": len(block["text"])}
    else:
        key, value = "runs", _restyle(block["runs"], where["start"], where["end"], props)
    previous = block[key]
    block[key] = value
    try:
        if before != after or previous == value:
            raise ValueError("Reopened inspection differs from the requested formatting")
    finally:
        block[key] = previous
    change, = report["diffs"]
    a, b = (change["evidence"][k] for k in ("left", "right"))
    if (change["kind"] != f"format.{kind}" or a["range"] != where or b["range"] != where
            or not b["properties"] or not b["properties"].items() <= props.items()):
        raise ValueError("Format report differs from requested location or properties")
    # A requested value can already be in effect, e.g. right alignment.
    old = previous if kind == "para" else next(
        r["char"] for r in previous if r["start"] <= where["start"] < r["end"])
    changed = {k: v for k, v in props.items() if v != old.get(k)}
    if b["properties"] != changed or a["properties"] != {k: old.get(k) for k in changed}:
        raise ValueError("Format report does not account for all changed properties")


def _format(doc, op, original, out):
    out.mkdir()
    path = out / "ops.json"
    write_json(path, [op])
    reply = _cli(out / "apply", "apply", doc, "--ops", path)
    saved = out / "apply/edited.doc"
    result = reply["result"]
    step, = result["results"]
    if (step["status"] != "ok" or step["resolved"] != op["target"] or _sha(saved) == _sha(doc)
            or result["output"]["sha256"] != _sha(saved)):
        raise ValueError("Missing or misdirected format operation")
    info = audit(doc, saved, [op])
    compare = out / "comparison"
    _cli(compare, "compare", doc, saved, "--content-only")
    report = _read(compare / "report.json")
    if (report["left"]["sha256"] != _sha(doc) or report["right"]["sha256"] != _sha(saved)
            or _read(compare / "left/inspect.json") != original):
        raise ValueError("Comparison inputs do not match the files")
    _format_check(original, _read(compare / "right/inspect.json"), op, report)
    return {"save_method": reply["provenance"]["x-docloop-doc.save_method"],
            "saved_sha256": _sha(saved), "raw": info, "warnings": reply["warnings"]}


def _case(args, name, case, out, row):
    with _stage(row, "source"):
        doc = source(args.cache, name, "doc", case["doc"], fetch=False)
        original = _cli(out / "original", "inspect", doc, "--detail", "format")["result"]
        row["target"] = _requested_range(_paragraphs(original), case["op"])
    if "target" not in row:
        return
    for kind, op in _jobs(case["op"], row["target"]):
        folder = out / kind
        with _stage(row, kind):
            if "expect_error" in case:
                folder.mkdir()
                path = folder / "ops.json"
                write_json(path, [op])
                for label, extra in (("dry", ("--dry-run",)), ("actual", ())):
                    _cli(folder / label, "apply", doc, "--ops", path, *extra, expect_error=case["expect_error"])
                row[kind] = {"refused": True}
            elif kind == "growth":
                trial = extra_edit(doc, [op], folder, fonts=args.fonts, dpi=144)
                response = _read(folder / "comparison/response.json")
                info = response["provenance"]
                row[kind] = {**trial, "fontset": info["fontset"], "changed_pages": [
                    i + 1 for i in info["x-docloop-doc.comparison"]["changed_pages"]
                ]}
            else:
                row[kind] = _format(doc, op, original, folder)
    with _stage(row, "unchanged"):
        if _sha(doc) != case["doc"]["sha256"]:
            raise ValueError("Source file changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("test-output/pairs"))
    parser.add_argument("--fonts", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--case", dest="cases", action="append")
    args = parser.parse_args()
    manifest = pairs()
    names = list(dict.fromkeys(args.cases or manifest))
    if not set(names) <= manifest.keys():
        parser.error("Use case names from pairs.json")
    args.out.mkdir(parents=True, exist_ok=False)
    records = {}
    summary = {"advisory": True, "python": platform.python_version(), "manifest_sha256": _sha(MANIFEST),
               "runtime_sha256": runtime_sha256(), "selected": names, "cases": records,
               "failures": [], "complete": False}
    for name in names:
        row = records[name] = {"failures": {}}
        if args.keep:
            (args.out / name).mkdir()
        with nullcontext(args.out / name) if args.keep else TemporaryDirectory(dir=args.out) as folder:
            _case(args, name, manifest[name], Path(folder), row)
        print(name, row["failures"] or "ok", flush=True)
        write_json(args.out / "summary.json", summary)
    if runtime_sha256() != summary["runtime_sha256"]:
        summary["failures"].append("Runtime changed during checks")
    if len({r["growth"]["fontset"] for r in records.values() if "fontset" in r.get("growth", {})}) > 1:
        summary["failures"].append("Different font sets used across documents")
    summary["complete"] = True
    summary["totals"] = {
        "documents": len(names),
        "failed": sum(bool(r["failures"]) for r in records.values()),
        "refused_jobs": sum("refused" in r.get(k, {}) for r in records.values() for k in ("growth", "char", "para")),
        **{k: sum("saved_sha256" in r.get(k, {}) for r in records.values()) for k in ("growth", "char", "para")},
    }
    write_json(args.out / "summary.json", summary)
    print(json.dumps(summary["totals"], indent=2))
    for error in summary["failures"]:
        print(error, file=sys.stderr)
    return int(bool(summary["totals"]["failed"] or summary["failures"]))


if __name__ == "__main__":
    sys.exit(main())
