"""Batch renderer/1 interface for press-py."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from errors import Failure
from layout import render

HERE = Path(__file__).resolve().parent
SCHEMAS = Path(os.getenv("DOCLOOP_SPEC", HERE.parents[1] / "docloop-spec")) / "schemas"
MANIFEST = json.loads((HERE / "docloop.impl.json").read_text("utf-8"))


def validate(request):
    base = "https://docloop.invalid/schemas/"
    if not SCHEMAS.is_dir():
        raise Failure("environment", "Set DOCLOOP_SPEC to a checkout of docloop-spec")
    registry = Registry().with_resources(
        (base + name, Resource.from_contents(json.loads((SCHEMAS / name).read_text("utf-8-sig"))))
        for name in ("common.schema.json", "render.schema.json")
    )

    def check(ref, data):
        validator = Draft202012Validator({"$ref": base + ref}, registry=registry)
        error = next(validator.iter_errors(data), None)
        if error:
            raise Failure("invalid_request", error.message)

    check("common.schema.json#/$defs/Request", request)
    if request["interface"] != "renderer" or request["method"] != "render":
        raise Failure("unsupported_op", "Only renderer.render is implemented")
    params = request["params"]
    check("render.schema.json#/$defs/RenderParams", params)
    if not params.get("fontset", {}).get("path"):
        raise Failure("invalid_request", "An explicit fontset directory and ID are required")
    if params.get("view", {}).get("revisions", "final") != "final":
        raise Failure("unsupported_feature", "Only the final view is supported")
    if "pdf" not in params["outputs"] or params.get("pages") is not None:
        raise Failure("unsupported_feature", "Only full-document PDF output is supported")
    return params


def provenance():
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower())
    system = platform.system().lower().replace("darwin", "macos")
    info = {"impl": MANIFEST["id"], "version": MANIFEST["version"], "interface": "renderer/1",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "host": {"platform": f"{system}-{arch}"}}
    try:
        git = ["git", "--no-optional-locks", "-C", str(HERE)]
        info["commit"] = subprocess.check_output(
            git + ["rev-parse", "HEAD"], text=True, timeout=5, stderr=subprocess.DEVNULL).strip()
        if subprocess.check_output(git + ["status", "--porcelain", "--", "."], timeout=5):
            info["x-press-py.dirty"] = True
    except (OSError, subprocess.SubprocessError):
        pass  # A source archive can render, but cannot identify its Git revision.
    return info


def run(path, out):
    start = time.monotonic()
    out.mkdir(parents=True, exist_ok=True)
    info = provenance()
    response = {"schema": "docloop.response/1", "id": "", "status": "error",
                "provenance": info, "warnings": []}
    exit_code = 0
    try:
        try:
            request = json.loads(path.read_text("utf-8-sig"))
            if not isinstance(request, dict):
                raise ValueError("Expected a JSON object")
        except (OSError, ValueError) as exc:
            raise Failure("invalid_request", str(exc)) from exc
        response["id"] = str(request.get("id", ""))
        params = validate(request)
        deadline = start + request.get("deadline_ms", 120000) / 1000
        pdf, count, warnings = render(params, path.resolve().parent, info, deadline)
        (out / "document.pdf").write_bytes(pdf)
        response["warnings"] = warnings
        response["status"] = "partial" if warnings else "ok"
        response["result"] = {
            "pdf": {"path": "document.pdf", "sha256": hashlib.sha256(pdf).hexdigest()},
            "page_count": count, "view": {"revisions": "final", "comments": False},
        }
    except Failure as exc:
        response["error"] = {"code": exc.code, "message": str(exc)}
        exit_code = {"invalid_request": 2, "invalid_input": 2, "unsupported_feature": 3,
                     "unsupported_op": 3, "timeout": 4}.get(exc.code, 1)
    except Exception as exc:
        response["error"] = {"code": "internal", "message": str(exc)}
        exit_code = 1
    info["duration_ms"] = int((time.monotonic() - start) * 1000)
    (out / "response.json").write_text(json.dumps(response, indent=2) + "\n", encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser("describe")
    job = commands.add_parser("run")
    job.add_argument("--request", required=True, type=Path)
    job.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "describe":
        print(json.dumps(MANIFEST))
    else:
        raise SystemExit(run(args.request, args.out))
