"""Advisory checks on a local .doc and its independently published PDF.

The reference is read only by diagnostics, never by the renderer. Optionally
verify one visible replacement or format toggle on known pages. All output
stays in a new directory. This is independent of the official DocLoop gate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory

from pypdf import PdfReader

from legacydoc.errors import Failure
from legacydoc.files import (
    DOC_LIMIT,
    PDF_LIMIT,
    parse_json,
    read_file,
    screen_doc,
    write_json,
)

from .fidelity import measure
from .formatting import check_label, check_toggle
from .ink import coverage


def _read(path):
    return json.loads(path.read_bytes())


def _sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _cli(out, *args, cwd=None, fonts=None, expect_error=None):
    """Start the public CLI from a clean interpreter for every operation."""
    path = Path(__file__).resolve().parents[1] / "doc.py"
    command = [sys.executable, "-B", str(path), *map(str, args),
               "--out", str(out.resolve()), "--deadline-ms", "300000"]
    if fonts:
        command.extend(("--fonts", str(fonts.resolve())))
    env = dict(os.environ, PYTHONUTF8="1")
    if env.get("DOCLOOP_DOC_FONTS"):
        env["DOCLOOP_DOC_FONTS"] = str(Path(env["DOCLOOP_DOC_FONTS"]).resolve())
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                            timeout=330, check=False)
    if result.returncode != (3 if expect_error else 0):
        message = result.stderr.decode("utf-8", "replace")[-500:]
        raise ValueError(f"{args[0]} returned {result.returncode}. {message}")
    response = _read(out / "response.json")
    if expect_error:
        if (response["status"] != "error" or response["error"]["code"] != expect_error
                or any(out.rglob("*.doc"))):
            raise ValueError(f"Expected {expect_error} with no saved document")
    elif response["status"] not in ("ok", "partial") or response.get("error"):
        raise ValueError(f"{args[0]} returned an inconsistent status")
    return response


def literal_text(text):
    """Normalize user-typed hard line breaks and hyphens to DocText controls."""
    return text.replace("\r\n", "\n").translate(str.maketrans("\n\u2011\u00ad", "\v\x1e\x1f"))


def _plain(text):
    return text.translate(str.maketrans("\v\x1e\x1f", "\n\u2011\u00ad"))


def _standalone(source, out, dpi, fonts=None):
    """Reproduce the comparison from two renamed binaries with no edit context."""
    edit = out / "edit"
    result = out / "standalone"
    with TemporaryDirectory(prefix="docloop-pair-") as temporary:
        cwd = Path(temporary)
        left, right = cwd / "alpha.doc", cwd / "beta.doc"
        left.write_bytes(read_file(source, DOC_LIMIT))
        right.write_bytes(read_file(edit / "edited.doc", DOC_LIMIT))
        _cli(result, "compare", left.name, right.name, "--no-html", "--dpi", dpi, cwd=cwd, fonts=fonts)
        if _sha(left) != _sha(source) or _sha(right) != _sha(edit / "edited.doc"):
            raise ValueError("Standalone comparison changed an input")

    checks = {}
    for name in ("report.json", "visual.json", "left/inspect.json", "right/inspect.json",
                 "left/document.pdf", "right/document.pdf"):
        checks[name] = _sha(result / name)
        if checks[name] != _sha(edit / "comparison" / name):
            raise ValueError(f"Standalone comparison differs in {name}")
    return checks


def _blocks(snapshot):
    """Collect all reopened paragraphs including table cells and text boxes."""
    def visit(story, blocks):
        for block in blocks:
            if block["type"] == "p":
                yield (story, block["path"]), block
            yield from visit(story, block.get("children", ()))

    for story in snapshot["stories"]:
        yield from visit(story["story"], story["blocks"])


def _paragraphs(snapshot):
    result = {}
    for key, block in _blocks(snapshot):
        if key in result:
            raise ValueError("Duplicate paragraph address in inspection")
        result[key] = block["text"]
    return result


def _requested_range(original, operation):
    """Resolve the user's literal occurrence from the original inspection, independently of the edit log."""
    target, args = operation["target"], operation["args"]
    old = literal_text(operation["expect"]["text"])
    if operation["op"] == "table.cell_text":
        path = f"{target['path']}/tr[{args['row']}]/tc[{args['col']}]/p[0]"
        if original.get((target["story"], path)) != old:
            raise ValueError("Original table cell does not contain the expected text")
        return {"story": target["story"], "path": path, "start": 0, "end": len(old)}
    if "find" not in target:
        if set(target) == {"story", "path", "start", "end"}:
            return target
        raise ValueError("Supply a literal find selector or an explicit paragraph range")
    scope = target.get("within", {})
    if (not old or literal_text(target["find"]) != old or target.get("whole_word")
            or not target.get("match_case", True) or set(scope) - {"story", "path"}):
        raise ValueError("Verification requires a case-sensitive literal in a story or block")
    seen, match = 0, None
    for (story, path), text in original.items():
        if "story" in scope and scope["story"] != story:
            continue
        if "path" in scope and path != scope["path"] and not path.startswith(scope["path"] + "/"):
            continue
        offset = text.find(old)
        while offset >= 0:
            seen += 1
            if seen == target.get("occurrence", 1):
                match = {"story": story, "path": path, "start": offset, "end": offset + len(old)}
                if "occurrence" in target:
                    return match
            elif "occurrence" not in target:
                raise ValueError("Ambiguous literal in the original inspection")
            offset = text.find(old, offset + len(old))
    if match is None:
        raise ValueError("Requested literal was not found in the original inspection")
    return match


def _one_edit(original, edited, where, old, new):
    key = where["story"], where["path"]
    text = original.get(key, "")
    start, end = where["start"], where["end"]
    if not 0 <= start < end <= len(text) or text[start:end] != old:
        raise ValueError("The reported edit range did not contain the expected text")
    expected = {**original, key: text[:start] + new + text[end:]}
    if expected != edited or list(expected) != list(edited):
        raise ValueError("The reopened paragraphs do not match the requested change")


def _check_content(report, before, after):
    """Require monotone, exact text hunks in both inspection coordinate systems."""
    hunks = {}
    for diff in report["diffs"]:
        if diff["kind"] not in ("content.insert", "content.delete", "content.replace"):
            raise ValueError("Unexpected formatting or structure change")
        a, b = (diff["evidence"][side] for side in ("left", "right"))
        if not a or not b:
            raise ValueError("Expected ranges on both sides of a paragraph edit")
        left, right = a["range"], b["range"]
        key = left["story"], left["path"]
        if key != (right["story"], right["path"]):
            raise ValueError("Text change points to different paragraphs")
        kind = "insert" if not a["text"] else "delete" if not b["text"] else "replace"
        if (diff["kind"] != "content." + kind or before[key][left["start"]:left["end"]] != a["text"]
                or after[key][right["start"]:right["end"]] != b["text"]
                or a["text"] == b["text"]):
            raise ValueError("Diff evidence does not match the saved files")
        hunks.setdefault(key, []).append((left["start"], left["end"], right["start"], right["end"]))
    if not hunks:
        raise ValueError("No content change")
    if list(before) != list(after):
        raise ValueError("The paragraph structure changed")
    for key, original in before.items():
        edited = after[key]
        i = j = 0
        for start, end, a, b in sorted(hunks.get(key, [])):
            if not (i <= start <= end <= len(original) and j <= a <= b <= len(edited)):
                raise ValueError("Overlapping or invalid change offsets")
            if original[i:start] != edited[j:a]:
                raise ValueError("Unreported content change before a hunk")
            i, j = end, b
        if original[i:] != edited[j:]:
            raise ValueError("Content report does not reconstruct the edited document")


def _compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def _printed_pages(left, right, old, new):
    """Verify the intended literal replacement in the actual printed output."""
    old, new = _compact(old), _compact(new)
    if not old or not new or old == new:
        raise ValueError("Choose two distinct printable strings")
    a, b = PdfReader(left, strict=True), PdfReader(right, strict=True)
    changed = []
    for page, (x, y) in enumerate(zip(a.pages, b.pages, strict=True), 1):
        s, t = _compact(x.extract_text()), _compact(y.extract_text())
        if s == t:
            continue
        # Test all occurrences, including overlapping ones. A repeated header
        # can account for one replacement on each of several printed pages.
        pos = s.find(old)
        while pos >= 0 and s[:pos] + new + s[pos + len(old):] != t:
            pos = s.find(old, pos + 1)
        if pos < 0:
            raise ValueError(f"Unexpected printed text change on page {page}")
        changed.append(page)
    if not changed:
        raise ValueError("Requested text change is absent from the printed PDF")
    return changed


def _check_visual(visual, expected):
    pages = set()
    for diff in visual["diffs"]:
        if (diff["kind"] != "visual.region" or diff["evidence"]["changed_pixels"] <= 0
                or not diff["left"] or not diff["right"]
                or diff["left"]["page"] != diff["right"]["page"]):
            raise ValueError("Expected a localized pixel change on the same page")
        pages.add(diff["left"]["page"] + 1)
    pixel_pages = {i for i, ratio in enumerate(visual["metrics"]["pixel_diff_ratio"]["per_page"], 1)
                   if ratio}
    if not pages or pages != set(expected) or pages != pixel_pages:
        raise ValueError("Changed pages disagree with the expected pages or pixel counts")


def _check_edit(source, edit, response, operation, pages):
    folder = edit / "comparison"
    saved = edit / "edited.doc"
    before, after = source.read_bytes(), read_file(saved, DOC_LIMIT)
    screen_doc(after)
    result = response["result"]
    left, right = _sha(source), _sha(saved)
    content, visual = (_read(folder / name) for name in ("report.json", "visual.json"))
    if (left == right or result["output"]["sha256"] != right or
            content["left"]["sha256"] != left or content["right"]["sha256"] != right):
        raise ValueError("Content report does not identify the two different .doc files")
    item, = result["results"]
    if item["status"] != "ok":
        raise ValueError("The requested edit was skipped")
    formatting = operation["op"] == "char.set"
    old = literal_text(operation["expect"]["text"])
    new = old if formatting else literal_text(operation["args"]["text"])
    snapshots = [_read(folder / side / "inspect.json") for side in ("left", "right")]
    a, b = map(_paragraphs, snapshots)
    requested = _requested_range(a, operation)
    if requested != item["resolved"]:
        raise ValueError("The edit resolved to a different occurrence or cell")
    _one_edit(a, b, requested, old, new)
    if formatting:
        paragraph = dict(_blocks(snapshots[0]))[requested["story"], requested["path"]]
        check_toggle(*snapshots, paragraph, content, requested, old, operation["args"])
    else:
        _check_content(content, a, b)
    original, modified = (folder / name / "document.pdf" for name in ("left", "right"))
    if visual["left"]["sha256"] != _sha(original) or visual["right"]["sha256"] != _sha(modified):
        raise ValueError("Visual report does not identify the two rendered PDFs")
    if formatting:
        printed = sorted(set(pages))
    else:
        printed = _printed_pages(original, modified, _plain(old), _plain(new))
        if pages and printed != sorted(set(pages)):
            raise ValueError(f"Expected the printed replacement on {pages}, found it on {printed}")
    _check_visual(visual, printed)
    if formatting:
        check_label(original, modified, _plain(old), visual, printed)
    return {
        "saved_sha256": right, "save_method": response["provenance"]["x-docloop-doc.save_method"],
        "warnings": sorted({w.get("feature", w["code"]) for w in response["warnings"]}),
        "requested_range": requested,
        "differing_bytes": sum(x != y for x, y in zip(before, after)) + abs(len(before) - len(after)),
        "content_hunks": len(content["diffs"]), "visual_regions": len(visual["diffs"]),
        "printed_and_changed_pages_1based": printed,
        "changed_pixels": sum(d["evidence"]["changed_pixels"] for d in visual["diffs"]),
    }


def _compare(left, right, dpi):
    from legacydoc.visual import compare_pdfs

    report = compare_pdfs(left, right, dpi=dpi, deadline=time.monotonic() + 300)
    if report["left"]["sha256"] != _sha(left) or report["right"]["sha256"] != _sha(right):
        raise ValueError("Pixel report refers to different inputs")
    return report


def publisher(reference, candidate, out, *, dpi=144, keep=False):
    """Measure every publisher page independently of any edit."""
    locations = measure(reference, candidate)
    ink = coverage(reference, candidate)
    visual = _compare(reference, candidate, dpi)
    if keep:
        from legacydoc.review import write_review

        write_json(out / "positions.json", locations)
        write_json(out / "ink.json", ink)
        write_json(out / "publisher-visual.json", visual)
        write_review(out / "publisher.html", reference, candidate, visual, None,
                     "Publisher PDF", "Rendered DOC")

    result = {
        **{key: value for key, value in locations.items() if key not in ("method", "pages")},
        "max_size_delta_pt": max((abs(d) for page in locations["pages"]
                                 for d in page["size_delta_pt"] or []), default=None),
        "reference_ink": ink["reference"], "candidate_ink": ink["candidate"],
        "pixel_diff_ratio": visual["metrics"]["pixel_diff_ratio"]["value"],
        "no_visual_diffs": not visual["diffs"] and visual["metrics"]["pixel_diff_ratio"]["value"] == 0,
    }
    result["within_3pt"] = (
        result["reference_pages"] == result["candidate_pages"]
        and result["max_size_delta_pt"] is not None and result["max_size_delta_pt"] <= 0.5
        and result["spatial_3pt_ratio"] == 1 and result["alnum_overlap"] == 1
        and ink["reference"]["within_3pt"] == ink["candidate"]["within_3pt"] == 1
    )
    return result


def _render_info(reply, doc, candidate):
    provenance = reply["provenance"]
    if provenance["inputs"]["document"] != "sha256:" + _sha(doc):
        raise ValueError("Render refers to a different document")
    if reply["result"]["pdf"]["sha256"] != _sha(candidate):
        raise ValueError("Render refers to a different PDF")
    return {
        "render_sha256": _sha(candidate), "fontset": provenance["fontset"],
        "status": reply["status"],
        "warnings": sorted({w.get("feature", w["code"]) for w in reply["warnings"]}),
        "page_count": reply["result"]["page_count"],
    }


def repeat_render(doc, candidate, out, initial, *, dpi, fonts, edit_reply=None):
    """Rerender in another process or use the independently rendered edit baseline."""
    if edit_reply is not None:
        second = edit_reply
        repeat = out / "edit/comparison/left/document.pdf"
    else:
        second = _cli(out / "repeat", "render", doc, fonts=fonts)
        repeat = out / "repeat/document.pdf"
        _render_info(second, doc, repeat)
    a, b = initial["provenance"], second["provenance"]
    if a["fontset"] != b["fontset"] or a["inputs"]["document"] != b["inputs"]["document"]:
        raise ValueError("Render input or font set changed between processes")
    visual = _compare(candidate, repeat, dpi)
    write_json(out / "repeat-visual.json", visual)
    if visual["diffs"] or visual["metrics"]["pixel_diff_ratio"]["value"] != 0:
        raise ValueError("Repeat render changed the painted output")
    if _sha(candidate) != _sha(repeat):
        raise ValueError("Repeat render changed the PDF bytes")
    return {"identical_pdf": True, "no_visual_diffs": True}


def verify(doc, reference, out, *, ops=None, pages=None, dpi=144, fonts=None):
    """Single-pair probe for an additional DOC and a published PDF of that edition."""
    if not 18 <= dpi <= 1200:
        raise ValueError("DPI must be in 18..1200")
    if pages and (not ops or any(p <= 0 for p in pages)):
        raise ValueError("Expected changed pages require an edit and one-based page numbers")
    screen_doc(read_file(doc, DOC_LIMIT), editing=bool(ops))
    read_file(reference, PDF_LIMIT, "publisher PDF")
    original, published = _sha(doc), _sha(reference)
    out.mkdir(parents=True, exist_ok=False)
    first = _cli(out / "render", "render", doc, fonts=fonts)
    candidate = out / "render/document.pdf"
    summary = {
        "doc_sha256": original, "reference_sha256": published, "dpi": dpi,
        **_render_info(first, doc, candidate),
        "publisher": publisher(reference, candidate, out, dpi=dpi, keep=True),
        "edit_verified": False if ops else None,
    }
    write_json(out / "summary.json", summary)
    edited = None
    if ops is not None:
        items = parse_json(read_file(ops, 16 * 1024**2, "operation list"))
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise ValueError("Expected a JSON array with one operation")
        operation = items[0]
        expect, args = operation.get("expect"), operation.get("args")
        if not isinstance(expect, dict) or not expect.get("text") or not isinstance(args, dict):
            raise ValueError("Supply a nonempty expect.text and operation args")
        if operation.get("op") == "char.set":
            if (not pages or len(args) != 1 or not set(args) <= {"bold", "italic"}
                    or not isinstance(next(iter(args.values())), bool)):
                raise ValueError("Supply expected pages and a single boolean bold or italic toggle")
        elif operation.get("op") not in {"text.replace", "table.cell_text"} or not args.get("text"):
            raise ValueError("Supply one literal replacement with expect.text and args.text")
        edited = _cli(out / "edit", "edit", doc, "--ops", ops, "--dpi", dpi, fonts=fonts)
        summary["edit"] = _check_edit(doc, out / "edit", edited, operation, pages)
        summary["standalone_sha256"] = _standalone(doc, out, dpi, fonts)
        summary["edit_verified"] = True
    summary["repeat"] = repeat_render(doc, candidate, out, first, dpi=dpi, fonts=fonts, edit_reply=edited)
    if _sha(doc) != original or _sha(reference) != published:
        raise ValueError("Input or reference changed during the run")
    write_json(out / "summary.json", summary)
    return summary


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("doc", type=Path)
    cli.add_argument("reference", type=Path, help="publisher PDF for this edition")
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--fonts", type=Path)
    cli.add_argument("--ops", type=Path, help="JSON array with one visible replacement or format toggle")
    cli.add_argument("--expected-pages", type=int, nargs="+", help="one-based edited page numbers")
    cli.add_argument("--dpi", type=int, default=144)
    cli.add_argument("--require-publisher", choices=("pixels", "3pt"),
                     help="also fail on publisher visual differences or a failed 3 pt proximity check")
    args = cli.parse_args()
    try:
        result = verify(args.doc, args.reference, args.out, ops=args.ops,
                        pages=args.expected_pages, dpi=args.dpi, fonts=args.fonts)
    except (Failure, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        cli.exit(1, f"Verification failed: {exc}\n")
    print(json.dumps(result, indent=2))
    required = {"pixels": "no_visual_diffs", "3pt": "within_3pt"}.get(args.require_publisher)
    if required and not result["publisher"][required]:
        cli.exit(1, f"Publisher comparison failed the {args.require_publisher} check\n")


if __name__ == "__main__":
    main()
