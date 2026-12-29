"""Validate requests and results against the packaged DocLoop schemas."""
from __future__ import annotations

import json
import math
import re
import time
from functools import lru_cache
from pathlib import Path

from .errors import Failure

SUPPORTED_OPS = frozenset({
    "text.insert", "text.replace", "text.delete", "text.replace_all", "char.set",
    "para.insert", "para.split", "para.set", "break.insert", "table.cell_text",
})
PIXEL_METRICS = ("page_count_delta", "pixel_diff_ratio", "visual_region_count")
_PARAMS = {
    ("renderer", "render"): "render.schema.json#/$defs/RenderParams",
    ("editor", "inspect"): "edit.schema.json#/$defs/InspectParams",
    ("editor", "apply"): "edit.schema.json#/$defs/ApplyParams",
    ("comparator", "compare"): "diff.schema.json#/$defs/CompareParams",
}
_BASE = "https://docloop.invalid/schemas/"
SPEC = Path(__file__).resolve().with_name("spec")
_BAD_TEXT = re.compile(r"[\x00\ud800-\udfff]")


def remaining(deadline: float | None) -> float | None:
    """Check an absolute monotonic deadline between processing steps."""
    if deadline is None:
        return None
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise Failure("timeout", "Request deadline exceeded")
    return seconds


@lru_cache(maxsize=1)
def registry():
    from referencing import Registry, Resource

    # An explicit registry has no remote retrieval callback, even for unknown refs.
    return Registry().with_resources(
        (_BASE + path.name, Resource.from_contents(json.loads(path.read_bytes())))
        for path in (SPEC / "schemas").glob("*.schema.json")
    )


@lru_cache(maxsize=32)
def validator(ref: str):
    from jsonschema import Draft202012Validator

    return Draft202012Validator({"$ref": _BASE + ref}, registry=registry())


def validate_schema(ref: str, data, *, result=False) -> None:
    """Check a local schema reference such as common.schema.json#/$defs/Request."""
    from referencing.exceptions import CannotDetermineSpecification, Unresolvable
    from referencing.jsonschema import UnknownDialect

    try:
        error = next(validator(ref).iter_errors(data), None)
    except (OSError, ValueError, CannotDetermineSpecification, UnknownDialect, Unresolvable) as exc:
        raise Failure("environment", f"Cannot load bundled schema {ref}") from exc
    if error:
        path = list(error.absolute_path)
        index = path[1] if len(path) > 1 and path[0] == "ops" and type(path[1]) is int else None
        where = ".".join(map(str, path)) or ref.rsplit("/", 1)[-1]
        if result:
            raise Failure("internal", f"Invalid implementation output at {where}: {error.message[:512]}")
        raise Failure("invalid_request", f"{where}: {error.message[:512]}", index)


@lru_cache(maxsize=1)
def catalog():
    from jsonschema import Draft202012Validator
    from referencing import Registry

    try:
        catalog = json.loads((SPEC / "ops" / "catalog.json").read_bytes())
        entries = {item["op"]: item for item in catalog["ops"]}
        # The catalog uses #/types/... references within the same JSON document.
        return {
            name: (entries[name]["target"], Draft202012Validator(
                {**entries[name]["args"], "types": catalog["types"]}, registry=Registry()))
            for name in SUPPORTED_OPS
        }
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise Failure("environment", "Cannot load bundled operation catalog") from exc


def _copy(value):
    """Return JSON safe for UTF-8 output and Python indexing."""
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise Failure("invalid_request", "Expected JSON string keys")
        return {_copy(k): _copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_copy(v) for v in value]
    if isinstance(value, str):
        if _BAD_TEXT.search(value):
            raise Failure("invalid_request", "Unexpected NUL or unpaired Unicode surrogate")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise Failure("invalid_request", "Expected a finite JSON number")
        # JSON Schema considers 1.0 an integer. Python offsets must be actual ints.
        return int(value) if value.is_integer() else value
    elif value is not None and not isinstance(value, int):
        raise Failure("invalid_request", "Expected a JSON value")
    return value


def _snapshot(value):
    try:
        return _copy(value)
    except RecursionError as exc:
        raise Failure("invalid_request", "Excessive JSON nesting") from exc


def _operation(op, catalog):
    from referencing.exceptions import Unresolvable

    name = op["op"]
    if name not in catalog:
        raise Failure("unsupported_op", f"Unsupported operation {name[:128]}")
    expected, validator = catalog[name]
    target = op.get("target")
    # Op already validates the shape of each target. The catalog fixes its kind.
    if target is None:
        kind = "document"
    elif "offset" in target:
        kind = "position"
    elif "start" in target or "find" in target:
        kind = "range"
    else:
        kind = "block"
    if expected != kind:
        raise Failure("invalid_request", f"{name} requires a {expected} target")
    args = op.get("args", {})
    try:
        error = next(validator.iter_errors(args), None)
    except Unresolvable as exc:
        raise Failure("environment", f"Unresolved catalog reference for {name}") from exc
    if error:
        raise Failure("invalid_request", f"{name} arguments: {error.message[:512]}")
    if name == "break.insert" and args["kind"] not in ("line", "page", "column"):
        raise Failure("unsupported_op", "Inserting section breaks is unsupported")
    # Python's regex $ can also match immediately before a trailing newline.
    if name == "char.set" and args.get("color", "").endswith("\n"):
        raise Failure("invalid_request", "Invalid color")


def _check_size(ops):
    if isinstance(ops, list) and len(ops) > 500:
        raise Failure("unsupported_feature", "At most 500 operations per edit request")


def _check_ops(ops, atomic):
    entries = catalog()
    for index, op in enumerate(ops):
        try:
            _operation(op, entries)
        except Failure as exc:
            if exc.code == "environment":
                raise
            exc.op_index = index
            if atomic:
                raise
            # Private marker consumed by edits.apply_ops. It is never valid on input.
            ops[index] = {"_error": exc.as_dict()}
    return ops


def validate_ops(ops: list, atomic: bool = True) -> list:
    """Check a standalone operation list using the same rules as editor.apply."""
    if not isinstance(ops, list) or not ops or type(atomic) is not bool:
        raise Failure("invalid_request", "Expected a nonempty operation list and boolean atomic")
    _check_size(ops)
    ops = _snapshot(ops)
    for index, op in enumerate(ops):
        try:
            validate_schema("edit.schema.json#/$defs/Op", op)
        except Failure as exc:
            exc.op_index = index
            raise
    return _check_ops(ops, atomic)


def _view(side):
    view = {"revisions": "final", "comments": False, **side.get("view", {})}
    if view["revisions"] != "markup":
        view["comments"] = False
    side["view"] = view
    return view


def _render(params, automatic_fonts):
    if ("fontset" in params or not automatic_fonts) and not params.get("fontset", {}).get("path"):
        raise Failure("invalid_request", "A candidate render requires a fontset directory and ID")
    if "pdf" not in params["outputs"]:
        raise Failure("invalid_request", "Render outputs must include pdf")
    if "layout" in params["outputs"] or params.get("layout_level"):
        raise Failure("unsupported_feature", "Layout IR is unavailable")
    if _view(params)["revisions"] == "markup":
        raise Failure("unsupported_feature", "Only final and original render views are supported")
    if params.get("options"):
        raise Failure("unsupported_feature", "No renderer options are supported")
    pages = params.get("pages")
    if pages is not None and (not pages or len(pages) != len(set(pages))):
        raise Failure("invalid_request", "Select distinct, nonempty pages")


def comparison_threshold(params):
    options = params.get("options", {})
    return options.get("x-docloop-doc.threshold", options.get("x-loupe-pixel.threshold", 0))


def _compare(params):
    if params["mode"] != "render":
        raise Failure("unsupported_feature", "Batch comparison requires two PDF render bundles")
    if _view(params["left"]) != _view(params["right"]):
        raise Failure("invalid_request", "Render views differ")
    for key, supported in (
        ("outputs", {"report.json", "index.html"}),
        ("metrics", set(PIXEL_METRICS)),
        ("options", {"x-docloop-doc.threshold", "x-loupe-pixel.threshold"}),
    ):
        unknown = set(params.get(key, ())) - supported
        if unknown:
            raise Failure("unsupported_feature", f"Unsupported comparison {key}: {sorted(unknown)}")
    if params.get("tolerance") or "redline" in params:
        raise Failure("unsupported_feature", "Tolerance and redlines are unavailable")
    options = params.get("options", {})
    if len(options) > 1:
        raise Failure("invalid_request", "Specify the comparison threshold only once")
    threshold = comparison_threshold(params)
    if type(threshold) is not int or not 0 <= threshold <= 255:
        raise Failure("invalid_request", "Comparison threshold must be an integer in 0..255")


def validate_request(request: dict, *, automatic_fonts=False) -> dict:
    """Return a detached, validated request ready for dispatch."""
    request = _snapshot(request)
    validate_schema("common.schema.json#/$defs/Request", request)
    key = request["interface"], request["method"]
    if key not in _PARAMS:
        raise Failure("invalid_request", "The method does not belong to the requested interface")
    if request.get("deadline_ms", 0) > 2**31 - 1:
        raise Failure("unsupported_feature", "Deadline exceeds 2147483647 milliseconds")
    params = request["params"]
    if request["method"] == "apply":
        _check_size(params.get("ops"))
    validate_schema(_PARAMS[key], params)
    if request["method"] == "apply":
        from .files import output_name

        if "track" in params:
            raise Failure("unsupported_op", "Tracked edits are unsupported")
        output_name(params["output"])
        _check_ops(params["ops"], params.get("atomic", True))
    elif request["method"] == "render":
        _render(params, automatic_fonts)
    elif request["method"] == "compare":
        _compare(params)
    return request
