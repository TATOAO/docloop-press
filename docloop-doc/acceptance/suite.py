"""Replay pinned public DOC/PDF pairs and generated controls. Advisory only."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import struct
import sys
import time
from contextlib import contextmanager
from http.client import HTTPException
from importlib.metadata import version
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from pypdf.errors import PdfReadError
from pypdfium2 import PdfiumError

from legacydoc.errors import Failure
from legacydoc.files import write_json

from .controls import controls
from .extra_edits import extra_edit, reverse
from .inputs import MANIFEST, pairs, source
from .streams import audit
from .verify import (
    _check_edit,
    _cli,
    _paragraphs,
    _render_info,
    _requested_range,
    _sha,
    _standalone,
    publisher,
    repeat_render,
)


def runtime_sha256():
    """Fingerprint the actual runtime, including unpacked trees with no VCS."""
    root = Path(__file__).resolve().parents[1]
    paths = [root / "doc.py", root / "docloop.impl.json"]
    paths += [p for p in (root / "legacydoc").rglob("*") if p.suffix in {".py", ".html", ".json"}]
    relative = sorted(p.relative_to(root).as_posix() for p in paths)
    lines = [f"{_sha(root / name)}  {name}\n" for name in relative]
    return hashlib.sha256("".join(lines).encode()).hexdigest()


@contextmanager
def _stage(record, name):
    """Preserve failures even if later, independent observations succeed."""
    try:
        yield
    except (Failure, HTTPException, KeyError, OSError, PdfiumError, PdfReadError,
            TimeoutExpired, ValueError, struct.error) as exc:
        record["failures"][name] = f"{type(exc).__name__}: {exc}"


def _publisher(doc, pdf, out, row, case, args):
    initial = _cli(out / "render", "render", doc, fonts=args.fonts)
    candidate = out / "render/document.pdf"
    row["render"] = _render_info(initial, doc, candidate)
    with _stage(row, "publisher"):
        data = publisher(pdf, candidate, out, dpi=args.dpi, keep=args.keep)
        row["publisher"] = data
        if (data["reference_pages"] != case["pdf"]["pages"]
                or data["candidate_pages"] != row["render"]["page_count"]):
            raise ValueError("PDF page counts disagree with the manifest or render")
        required = {"3pt": "within_3pt", "pixels": "no_visual_diffs"}.get(args.require_publisher)
        if required and not data[required]:
            raise ValueError(f"Publisher comparison failed the {args.require_publisher} check")
    return initial


def _protected(doc, out, case, path):
    """Check a real target first so a missing selector cannot explain rejection."""
    original = _cli(out / "inspect", "inspect", doc, "--detail", "text")
    selection = _requested_range(_paragraphs(original["result"]), case["op"])
    for label, options in (("dry-run", ("--dry-run",)), ("refused", ())):
        _cli(out / label, "apply", doc, "--ops", path, *options, expect_error=case["expect_error"])
    return {"requested_range": selection, "dry_run_and_apply_refused": True}


def _exercise(doc, out, row, case, args):
    operation = case["op"]
    path = out / "ops.json"
    write_json(path, [operation])
    if "expect_error" in case:
        row["protection"] = _protected(doc, out, case, path)
        return None

    reply = _cli(out / "edit", "edit", doc, "--ops", path, "--dpi", args.dpi, fonts=args.fonts)
    saved = out / "edit/edited.doc"
    with _stage(row, "streams"):
        row["streams"] = audit(doc, saved, [operation])
    with _stage(row, "edit_evidence"):
        row["edit"] = _check_edit(doc, out / "edit", reply, operation, case["expected_pages"])
    with _stage(row, "standalone"):
        row["standalone_sha256"] = _standalone(doc, out, args.dpi, args.fonts)
    with _stage(row, "reverse"):
        row["reverse"] = reverse(doc, saved, out / "edit/comparison", operation, out, fixed=True,
                                 fonts=args.fonts, dpi=args.dpi)
    return reply


def _pair(name, case, out, args, row):
    with _stage(row, "inputs"):
        doc, pdf = [source(args.cache, name, ext, case[ext], fetch=args.fetch)
                    for ext in ("doc", "pdf")]
        row["inputs"] = {"doc_sha256": case["doc"]["sha256"], "pdf_sha256": case["pdf"]["sha256"],
                         "publisher_pages": case["pdf"]["pages"]}
    if "inputs" not in row or args.inputs_only:
        return

    initial = edited = None
    with _stage(row, "render"):
        initial = _publisher(doc, pdf, out, row, case, args)
    if not args.render_only:
        with _stage(row, "protection" if "expect_error" in case else "edit"):
            edited = _exercise(doc, out, row, case, args)
        if initial:
            with _stage(row, "repeat"):
                row["repeat"] = repeat_render(doc, out / "render/document.pdf", out, initial,
                                              dpi=args.dpi, fonts=args.fonts, edit_reply=edited)
        if "extra_ops" in case:
            with _stage(row, "extra"):
                row["extra"] = extra_edit(doc, case["extra_ops"], out / "extra",
                                          fonts=args.fonts, dpi=args.dpi)
    with _stage(row, "unchanged"):
        if _sha(doc) != case["doc"]["sha256"] or _sha(pdf) != case["pdf"]["sha256"]:
            raise ValueError("Cached input changed during verification")


def totals(records):
    """Keep failed and unmeasured pairs visible in the denominator."""
    rows = [v for k, v in records.items() if k != "controls"]
    published = [r["publisher"] for r in rows if "publisher" in r]
    stats = {
        "pairs": len(rows),
        "failed_pairs": sum(bool(r["failures"]) for r in rows),
        "publisher_pages": sum(r.get("inputs", {}).get("publisher_pages", 0) for r in rows),
        **{name: sum(name in r for r in rows) for name in (
            "inputs", "render", "publisher", "repeat", "edit", "standalone_sha256",
            "streams", "reverse", "protection", "extra")},
        "page_counts_match": sum(p["reference_pages"] == p["candidate_pages"] for p in published),
        "same_character_counts": sum(p["alnum_overlap"] == 1 for p in published),
        "same_page_text": sum(p["alnum_similarity"] == 1 for p in published),
        "within_3pt": sum(p["within_3pt"] for p in published),
        "pixel_identical": sum(p["no_visual_diffs"] for p in published),
    }
    if "controls" in records:
        stats["controls_passed"] = not records["controls"]["failures"]
    return stats


def _run(args, manifest, names):
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
    records = {}
    summary = {
        "advisory": True, "manifest_sha256": _sha(MANIFEST), "selected": names,
        "mode": "inputs" if args.inputs_only else "render" if args.render_only else "full",
        "dpi": args.dpi, "require_publisher": args.require_publisher,
        "runtime_sha256": runtime_sha256(), "python": platform.python_version(),
        "system": platform.system(), "machine": platform.machine(),
        "dependencies": {p: version(p) for p in ("fonttools", "jsonschema", "olefile", "pillow",
                                                "pypdf", "pypdfium2", "rapidfuzz", "uharfbuzz")},
        "cases": records, "complete": False, "failures": [],
    }
    for name in names:
        started = time.monotonic()
        records[name] = row = {"failures": {}}
        with TemporaryDirectory(prefix="docloop-case-", dir=args.out) as temp:
            folder = Path(temp)
            if args.keep:
                folder = args.out / name
                folder.mkdir()
            if name == "controls":
                with _stage(row, "controls"):
                    row["result"] = controls(folder, fonts=args.fonts, dpi=args.dpi)
            else:
                _pair(name, manifest[name], folder, args, row)
            row["duration_s"] = round(time.monotonic() - started, 3)
            if args.keep:
                write_json(folder / "summary.json", row)
        summary["totals"] = totals(records)
        if args.out and len(records) < len(names):
            write_json(args.out / "summary.json", summary)
        state = ("FAIL " + json.dumps(row["failures"])) if row["failures"] else "ok"
        print(f"{name} {row['duration_s']}s {state}", flush=True)
    summary["complete"] = True
    if runtime_sha256() != summary["runtime_sha256"] or _sha(MANIFEST) != summary["manifest_sha256"]:
        summary["failures"].append("Runtime or publisher manifest changed during the run")
    if len({r["render"]["fontset"] for r in records.values() if "render" in r}) > 1:
        summary["failures"].append("Different font sets were used across documents")
    if args.out:
        write_json(args.out / "summary.json", summary)
    for error in summary["failures"]:
        print(error, file=sys.stderr)
    print(json.dumps(summary["totals"], indent=2))
    return int(bool(summary["failures"]) or any(r["failures"] for r in records.values()))


def main():
    manifest = pairs()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", dest="cases", metavar="ID",
                        help="a key from pairs.json or controls, repeatable. Default all")
    parser.add_argument("--cache", type=Path, default=Path("test-output/pairs"),
                        help="directory with <id>.doc and <id>.pdf, default %(default)s")
    parser.add_argument("--out", type=Path, help="new directory for the summary and optional artifacts")
    parser.add_argument("--fetch", action="store_true", help="download missing files over HTTPS")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inputs-only", action="store_true", help="only check the source files")
    mode.add_argument("--render-only", action="store_true", help="measure one render per pair")
    parser.add_argument("--fonts", type=Path, help="directory of font files for every rendering process")
    parser.add_argument("--dpi", type=int, default=144, help="pixel comparison DPI, default %(default)s")
    parser.add_argument("--keep", action="store_true", help="keep all case files and offline previews")
    parser.add_argument("--require-publisher", choices=("3pt", "pixels"),
                        help="also fail a pair if publisher proximity or pixel checks fail")
    args = parser.parse_args()
    if not args.out and not args.inputs_only:
        parser.error("--out is required unless --inputs-only is used")
    if args.inputs_only and (args.require_publisher or args.keep):
        parser.error("--inputs-only cannot be combined with --require-publisher or --keep")
    if not 18 <= args.dpi <= 1200:
        parser.error("--dpi must be in 18..1200")
    allowed = list(manifest)
    if not args.inputs_only and not args.render_only:
        allowed.append("controls")
    names = list(dict.fromkeys(args.cases or allowed))
    if invalid := set(names) - set(allowed):
        parser.error(f"Unknown or inapplicable cases {sorted(invalid)}")
    if args.require_publisher and names == ["controls"]:
        parser.error("--require-publisher requires at least one published pair")
    try:
        return _run(args, manifest, names)
    except OSError as exc:
        parser.exit(1, f"Cannot create or write results. {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
