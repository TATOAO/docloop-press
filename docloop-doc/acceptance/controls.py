"""Regressions for a missed pending insertion and a missed drawing label."""

from __future__ import annotations

from pypdf import PdfReader

from .verify import (
    _check_content,
    _check_visual,
    _cli,
    _compact,
    _paragraphs,
    _read,
    _sha,
)


def _printed(path):
    page, = PdfReader(path, strict=True).pages
    return _compact(page.extract_text())


def _case(out, left, right, expected, fonts, dpi):
    """Require agreement between independent full and content-only CLI jobs."""
    _cli(out / "content", "compare", left, right, "--content-only")
    folder = out / "full"
    _cli(folder, "compare", left, right, "--no-html", "--dpi", dpi, fonts=fonts)
    for name in ("report.json", "left/inspect.json", "right/inspect.json"):
        if _sha(out / "content" / name) != _sha(folder / name):
            raise ValueError(f"Comparison modes disagree on {name}")
    report, visual = (_read(folder / name) for name in ("report.json", "visual.json"))
    kinds = [item["kind"] for item in report["diffs"]]
    if kinds != ([expected] if expected else []):
        raise ValueError(f"Expected {expected!r}, got {kinds}")
    printed = [_printed(folder / side / "document.pdf") for side in ("left", "right")]
    if expected and expected.startswith("content."):
        _check_visual(visual, [1])
        _check_content(report, *(_paragraphs(_read(folder / side / "inspect.json"))
                                 for side in ("left", "right")))
    elif visual["diffs"] or visual["metrics"]["pixel_diff_ratio"]["value"]:
        raise ValueError("Unexpected difference between identical final views")
    if expected == "revision.delete":
        evidence = report["diffs"][0]["evidence"]
        mark, = evidence["left"]["revisions"]
        if ((mark["type"], mark["start"], mark["end"]) != ("ins", 9, 10)
                or evidence["right"]["revisions"] or printed != ["Amount100", "Amount100"]):
            raise ValueError("The pending insertion must survive canonical comparison")
    elif expected == "content.replace":
        evidence = report["diffs"][0]["evidence"]
        for side, digit, text in zip(("left", "right"), ("1", "9"), printed, strict=True):
            item = evidence[side]
            label = f"Total{digit}00"
            if ("/txbx[" not in item["range"]["path"] or item["text"] != digit
                    or text not in (label + "Amount10", "Amount10" + label)):
                raise ValueError("The drawing label changed without a matching text-box difference")
    elif expected == "content.insert" and printed != ["Amount10", "Amount100"]:
        raise ValueError("Body insertion missing from the PDFs")
    return {"kinds": kinds, "visual_regions": len(visual["diffs"])}


def controls(out, *, fonts=None, dpi=144):
    from tests.fixtures import controls as fixtures

    files = fixtures()
    paths = {name: out / (name + ".doc") for name in files}
    for name, path in paths.items():
        path.write_bytes(files[name])
    results = {}
    for test, left, right, kind in (
        ("revision", "pending", "accepted", "revision.delete"),
        ("drawing", "shape-100", "shape-900", "content.replace"),
        ("body", "original", "accepted", "content.insert"),
        ("self", "accepted", "accepted", None),
    ):
        results[test] = _case(out / test, paths[left], paths[right], kind, fonts, dpi)
    pending = paths["pending"]
    _cli(out / "original", "render", pending, "--view", "original", fonts=fonts)
    if _printed(out / "original/document.pdf") != "Amount10":
        raise ValueError("Original view must exclude the pending insertion")
    _cli(out / "refused", "apply", pending, "--find", "Amount", "--replace", "Value",
         expect_error="unsupported_feature")
    if any(path.read_bytes() != files[key] for key, path in paths.items()):
        raise ValueError("A generated input changed")
    return {**results, "original_view": True, "pending_edit_refused": True}
