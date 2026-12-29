"""Replay a pinned set of public DOC/PDF pairs. Advisory development evidence only."""

from __future__ import annotations

import argparse
import json
import platform
import re
import sys
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from pypdf.errors import DependencyError

from legacydoc.errors import Failure
from legacydoc.files import digest, parse_json, read_file, write_json
from legacydoc.pdf import check_pdf

from .inputs import _https, source
from .suite import _stage, runtime_sha256, totals
from .verify import _cli, _paragraphs, _render_info, _sha, publisher

MANIFEST = Path(__file__).with_name("additional.json")
POST_FREEZE = Path(__file__).with_name("post-freeze.json")
AFTER_REVIEW = Path(__file__).with_name("after-review.json")


def load_manifest(path=MANIFEST):
    manifest = parse_json(path.read_bytes())
    if not manifest["cases"] or not all(re.fullmatch(r"[0-9a-f]{64}", manifest[key])
                                        for key in ("registration_sha256", "selection_sha256")):
        raise ValueError("Missing selections or invalid selection digest")
    seen, previous = set(), 0
    for name, case in manifest["cases"].items():
        if (not re.fullmatch(r"[a-z0-9-]+", name) or name == "controls"
                or type(case["position"]) is not int or case["position"] <= previous
                or type(case["pdf"]["pages"]) is not int or case["pdf"]["pages"] < 1):
            raise ValueError("Invalid case name, selection order or page count")
        previous = case["position"]
        _https(case["index"])
        for item in (case["doc"], case["pdf"]):
            _https(item["url"])
            if (type(item["bytes"]) is not int or not 0 < item["bytes"] <= 1_000_000
                    or item["sha256"] in seen
                    or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])):
                raise ValueError(f"Invalid or duplicate attachment for {name}")
            seen.add(item["sha256"])
    return manifest


@contextmanager
def _observe(row, name):
    """Keep the suite's checks and preserve PDF failure codes and malformed responses."""
    with _stage(row, name):
        try:
            yield
        # An unavailable PDF backend can fail before the library exposes the
        # encryption flag. Preserve that input failure and finish the other cases.
        except (Failure, DependencyError, AttributeError, IndexError, OverflowError,
                RuntimeError, TypeError) as exc:
            code = exc.code if isinstance(exc, Failure) else type(exc).__name__
            row["failures"][name] = f"{code}: {exc}"


def _job(folder, operation, data, fonts):
    """Give each process a fresh DOC copy, with no adjacent publisher PDF."""
    folder.mkdir()
    doc = folder / "source.doc"
    doc.write_bytes(data)
    out = folder / "out"
    options = ("--detail", "text") if operation == "inspect" else ()
    reply = _cli(out, operation, doc.name, *options, cwd=folder,
                 fonts=fonts if operation == "render" else None)
    expected = digest(data)
    if _sha(doc) != expected or reply["provenance"]["inputs"]["document"] != "sha256:" + expected:
        raise ValueError(f"{operation} changed the input or reported the wrong hash")
    if operation == "render":
        return _render_info(reply, doc, out / "document.pdf")
    return {
        "status": reply["status"], "paragraphs": len(_paragraphs(reply["result"])),
        "warnings": sorted({w.get("feature", w["code"]) for w in reply["warnings"]}),
    }


def _pair(name, case, folder, args, row):
    blobs = {}
    for ext in ("doc", "pdf"):
        with _observe(row, ext + "_input"):
            item = case[ext]
            path = source(args.cache, name, ext, item, fetch=args.fetch)
            data = read_file(path, item["bytes"])
            if digest(data) != item["sha256"]:
                raise ValueError("Cached source changed after verification")
            blobs[ext] = data
            row[ext + "_sha256"] = item["sha256"]
    if "doc" in blobs:
        for operation in ("inspect", "render"):
            with _observe(row, operation):
                row[operation] = _job(folder / operation, operation, blobs["doc"], args.fonts)

    if "pdf" in blobs:
        with _observe(row, "publisher"):
            # Respect the ordinary PDF restrictions, even when DOC rendering failed.
            pages = case["pdf"]["pages"]
            check_pdf(blobs["pdf"], pages)
            if "render" in row:
                reference = folder / "publisher.pdf"
                reference.write_bytes(blobs["pdf"])
                candidate = folder / "render/out/document.pdf"
                result = publisher(reference, candidate, folder, dpi=144)
                if (result["reference_pages"] != pages
                        or result["candidate_pages"] != row["render"]["page_count"]):
                    raise ValueError("Page counts disagree with the manifest or CLI")
                row["publisher"] = result


def _totals(records):
    # Use the same joint glyph, ink and pixel criteria as the main development run.
    counts = totals(records)
    result = {k: counts[k] for k in ("pairs", "failed_pairs", "render", "publisher",
                                    "page_counts_match", "same_character_counts",
                                    "same_page_text", "within_3pt", "pixel_identical")}
    rows = records.values()
    result.update({
        "publisher_pages": sum(row["publisher_pages"] for row in rows),
        "inspect": sum("inspect" in row for row in rows),
        "partial_renders": sum(row.get("render", {}).get("status") == "partial" for row in rows),
        "unmeasured": len(records) - counts["publisher"],
    })
    return result


def _run(args, manifest):
    args.out.mkdir(parents=True, exist_ok=False)
    records = {}
    summary = {
        "advisory": True, "complete": False, "dpi": 144,
        "registration_sha256": manifest["registration_sha256"],
        "selection_sha256": manifest["selection_sha256"],
        "manifest_sha256": _sha(args.manifest), "runtime_sha256": runtime_sha256(),
        "python": platform.python_version(), "system": platform.system(), "machine": platform.machine(),
        "dependencies": {p: version(p) for p in ("fonttools", "jsonschema", "olefile", "pillow",
                                                "pypdf", "pypdfium2", "rapidfuzz", "uharfbuzz")},
        "selected": list(manifest["cases"]), "cases": records, "failures": [],
    }
    path = args.out / "summary.json"
    for name, case in manifest["cases"].items():
        records[name] = row = {
            "issuer": case["issuer"], "language": case["language"],
            "publisher_pages": case["pdf"]["pages"], "failures": {},
        }
        with _observe(row, "workspace"), TemporaryDirectory(dir=args.out) as tmp:
            _pair(name, case, Path(tmp), args, row)
        print(name, json.dumps(row["failures"]) if row["failures"] else "measured", flush=True)
        summary["totals"] = _totals(records)
        write_json(path, summary)
    if runtime_sha256() != summary["runtime_sha256"] or _sha(args.manifest) != summary["manifest_sha256"]:
        summary["failures"].append("Runtime or publisher manifest changed during the run")
    if len({row["render"]["fontset"] for row in records.values() if "render" in row}) > 1:
        summary["failures"].append("Different font sets were used across documents")
    summary["complete"] = True
    write_json(path, summary)
    print(json.dumps(summary["totals"], indent=2))
    for message in summary["failures"]:
        print(message, file=sys.stderr)
    return int(bool(summary["failures"] or summary["totals"]["failed_pairs"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--cache", type=Path, required=True, help="directory of <id>.doc and <id>.pdf")
    parser.add_argument("--out", type=Path, required=True, help="new directory for summary.json")
    parser.add_argument("--fonts", type=Path, help="font directory passed to every rendering process")
    parser.add_argument("--fetch", action="store_true", help="download missing pinned files over HTTPS")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--post-freeze", dest="manifest", action="store_const", const=POST_FREEZE,
                       help="use the 18 public pairs now used for development")
    group.add_argument("--after-review", dest="manifest", action="store_const", const=AFTER_REVIEW,
                       help="use the 20 public pairs collected after the review fixes")
    parser.set_defaults(manifest=MANIFEST)
    args = parser.parse_args(argv)
    try:
        return _run(args, load_manifest(args.manifest))
    except (Failure, OSError, ValueError) as exc:
        parser.exit(1, f"Cannot run additional verification. {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
