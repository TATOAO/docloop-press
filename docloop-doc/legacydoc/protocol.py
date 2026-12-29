"""Offline DocLoop requests, response provenance and artifact publication."""

from __future__ import annotations

import json
import platform
import shutil
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from . import validation
from .errors import Failure

# The wheel includes the same manifest next to this module. In a source
# checkout there is just the manifest at the repository root.
_manifest = Path(__file__).resolve().with_name("docloop.impl.json")
if not _manifest.is_file():
    _manifest = _manifest.parent.parent / _manifest.name
MANIFEST = json.loads(_manifest.read_bytes())
OPS = MANIFEST["capabilities"]["editor"]["ops"]
INTERFACES = {"render": "renderer", "inspect": "editor", "apply": "editor", "compare": "comparator"}
JSON_LIMIT = 16 * 1024**2
DEFAULT_DEADLINE = 120_000


def _ref(ref):
    schema, name = ref.split(".")
    return f"{schema}.schema.json#/$defs/{name}"


def validator(ref: str):
    return validation.validator(_ref(ref))


def validate(ref, value, *, result=False):
    validation.validate_schema(_ref(ref), value, result=result)


def catalog():
    return {name: rule for name, (_, rule) in validation.catalog().items()}


def check_ops(params):
    from .files import output_name

    if "track" in params:
        raise Failure("unsupported_op", "Tracked edits are unsupported")
    output_name(params["output"])
    return {**params, "ops": validation.validate_ops(params["ops"], params.get("atomic", True))}


def check_request(request, *, automatic_fonts=False):
    return validation.validate_request(request, automatic_fonts=automatic_fonts)["params"]


def envelope(method, params, timeout=DEFAULT_DEADLINE):
    return {"schema": "docloop.request/1", "id": f"doc-{method}", "method": method,
            "interface": INTERFACES[method], "deadline_ms": timeout, "params": params}


def _provenance():
    machine = platform.machine().lower()
    arch = {"aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(machine, machine)
    system = platform.system().lower()
    if system == "darwin":
        system = "macos"
    return {"impl": MANIFEST["id"], "version": MANIFEST["version"],
            "interface": "renderer/1", "inputs": {},
            "started_at": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "host": {"platform": f"{system}-{arch}"}}


def _identity(reply, request):
    """Recover request identity even when the envelope fails validation."""
    if not isinstance(request, dict):
        return
    identifier = request.get("id")
    if isinstance(identifier, str):
        reply["id"] = identifier.encode("utf-8", "replace").decode()
    interface = request.get("interface")
    if interface in ("renderer", "editor", "comparator"):
        reply["provenance"]["interface"] = interface + "/1"
    if type(request.get("seed")) is int:
        reply["provenance"]["seed"] = request["seed"]


def response(request):
    reply = {"schema": "docloop.response/1", "id": "", "status": "error",
             "result": None, "error": None, "warnings": [], "provenance": _provenance()}
    _identity(reply, request)
    return reply


def finish(reply, result, started):
    reply["provenance"]["duration_ms"] = int((time.monotonic() - started) * 1000)
    if result is not None:
        reply.update(status="partial" if reply["warnings"] else "ok", result=result)
    validate("common.Response", reply, result=True)
    return reply


def dispatch(flow, request, directory, *, compare=False, dpi=144, automatic_fonts=False):
    request = validation.validate_request(request, automatic_fonts=automatic_fonts)
    if "seed" in request:
        flow.provenance["seed"] = request["seed"]
    validation.remaining(flow.deadline)
    if request["method"] == "compare":
        return flow.pdfs(directory, request["params"])
    return flow.document(directory, request["method"], request["params"], compare=compare, dpi=dpi)


def batch(path, out):
    from .files import parse_json, read_file

    def run(flow, reply, started):
        request = parse_json(read_file(path, JSON_LIMIT, "request"))
        _identity(reply, request)
        if isinstance(request, dict):
            budget = request.get("deadline_ms", DEFAULT_DEADLINE)
            if type(budget) in (int, float) and 0 < budget <= 2**31 - 1:
                flow.deadline = started + budget / 1000
        return dispatch(flow, request, path.parent)

    return publish(out, "renderer", run)


def _copy_tree(staged, out, rollback, deadline):
    # Publish checked artifacts first, the response last. Exclusive creation
    # prevents overwriting existing files or following dangling links.
    for path in sorted(staged.iterdir(), key=lambda p: p.name == "response.json"):
        validation.remaining(deadline)
        target = out / path.name
        if path.is_dir():
            target.mkdir()
            rollback.callback(target.rmdir)
            _copy_tree(path, target, rollback, deadline)
        else:
            with path.open("rb") as source, target.open("xb") as dest:
                rollback.callback(target.unlink, missing_ok=True)
                shutil.copyfileobj(source, dest)


def _commit_files(staged, out, deadline=None):
    # The system temporary directory can be on another volume. If copying
    # fails, remove only the entries we created, in reverse order.
    with ExitStack() as rollback:
        _copy_tree(staged, out, rollback, deadline)
        rollback.pop_all()


def _prepare(out):
    try:
        out.mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError) as exc:
        raise Failure("invalid_request", "Expected a new or empty output directory") from exc
    if out.is_symlink() or (hasattr(out, "is_junction") and out.is_junction()) or any(out.iterdir()):
        raise Failure("invalid_request", "Use an empty, non-symlink output directory")


def publish(out, interface, operation, deadline_ms=DEFAULT_DEADLINE):
    """Return the protocol exit code and response. Stage job artifacts until success."""
    from .files import write_json
    from .workflow import Workflow

    started = time.monotonic()
    reply = response({"interface": interface})
    info = reply["provenance"]
    _prepare(out)
    code = 0
    with TemporaryDirectory(prefix="legacydoc-") as scratch:
        work = Path(scratch)
        stage = work / "artifacts"
        stage.mkdir()
        try:
            if type(deadline_ms) is not int or not 1 <= deadline_ms <= 2**31 - 1:
                raise Failure("invalid_request", "Invalid deadline in milliseconds")
            flow = Workflow(work, stage, started + deadline_ms / 1000, info, reply["warnings"])
            result = operation(flow, reply, started)
            validation.remaining(flow.deadline)
            write_json(stage / "result.json", result)
            finish(reply, result, started)
            write_json(stage / "response.json", reply)
            _commit_files(stage, out, flow.deadline)
        except Failure as exc:
            code, reply["error"] = exc.exit_code, exc.as_dict()
        except ImportError as exc:
            code = 1
            reply["error"] = Failure("environment", f"Cannot load a required component: {exc}").as_dict()
        except OSError as exc:
            code = 1
            reply["error"] = Failure("environment", f"File operation failed: {exc}").as_dict()
        except Exception as exc:  # noqa: BLE001 - the batch boundary must emit a structured error
            code = 1
            reply["error"] = Failure("internal", f"{type(exc).__name__}: {exc}").as_dict()
        if code:
            stage = work / "failure"
            stage.mkdir()
            reply.update(status="error", result=None)
            info["duration_ms"] = int((time.monotonic() - started) * 1000)
            write_json(stage / "response.json", reply)
            _commit_files(stage, out)
    return code, reply
