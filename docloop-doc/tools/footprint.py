"""Measure a local one-folder build with an empty PATH on Linux.

Needs psutil only in the observer process. Each sample starts the executable
afresh in a temporary directory, with a new HOME and no inherited font path.
The observer reads proportional memory from its own child via psutil.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
CASES = ("moeb31", "cn-land", "cn-statistics")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def tree_size(root):
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink())


def jobs(cache, fonts, folder):
    pairs = json.loads((ROOT / "acceptance/pairs.json").read_bytes())
    for name in CASES:
        doc = cache / f"{name}.doc"
        if digest(doc) != pairs[name]["doc"]["sha256"]:
            raise ValueError(f"Unexpected input: {doc.name}")
        yield f"render {name}", ["render", doc, "--fonts", fonts], pairs[name]["pdf"]["pages"]

    doc = cache / "cn-land.doc"
    ops = folder / "ops.json"
    ops.write_text(json.dumps([pairs["cn-land"]["op"], {
        "op": "char.set", "target": {"find": "第一条", "occurrence": 1},
        "args": {"bold": False}, "expect": {"text": "第一条"},
    }]), encoding="utf-8")
    yield "inspect cn-land", ["inspect", doc, "--detail", "format"], None
    yield "apply cn-land", ["apply", doc, "--ops", ops], None
    yield "edit cn-land", ["edit", doc, "--ops", ops, "--fonts", fonts, "--dpi", "144"], [1, 4]


def verify(dest, method, expected):
    record = json.loads((dest / "response.json").read_bytes())
    if record["status"] not in ("ok", "partial"):
        raise ValueError(record["error"])
    result = record["result"]
    info = record["provenance"]
    audit = {"status": record["status"], "fontset": info.get("fontset")}
    if method == "render":
        if result["page_count"] != expected or not audit["fontset"]:
            raise ValueError("Unexpected page count or missing fontset")
        audit["page_count"] = expected
        ref = result["pdf"]
    elif method == "inspect":
        if not result or audit["fontset"]:
            raise ValueError("Empty inspection or unexpected font dependency")
        return audit
    else:
        if [op["status"] for op in result["results"]] != ["ok", "ok"]:
            raise ValueError("Expected both operations to succeed")
        if method == "edit":
            comparison = dest / "comparison"
            visual = json.loads((comparison / "visual.json").read_bytes())
            content = json.loads((comparison / "report.json").read_bytes())
            changed = [i for i, v in enumerate(visual["metrics"]["pixel_diff_ratio"]["per_page"], 1) if v]
            kinds = sorted(d["kind"] for d in content["diffs"])
            if (changed != expected or kinds != ["content.replace", "format.char"]
                    or not (comparison / "index.html").is_file() or not audit["fontset"]):
                raise ValueError(f"Unexpected edit result: {changed} {kinds}")
            audit.update(changed_pages=changed, differences=kinds)
        elif audit["fontset"]:
            raise ValueError("Unexpected font dependency for apply")
        ref = result["output"]
        audit["method"] = info["x-docloop-doc.save_method"]
    if digest(dest / ref["path"]) != ref["sha256"]:
        raise ValueError("Output digest mismatch")
    return {**audit, "sha256": ref["sha256"]}


def sample(exe, args, expected):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dest = root / "out"
        env = {"PATH": "", "HOME": tmp, "TMPDIR": tmp, "LANG": "C.UTF-8"}
        count = pss = rss = 0
        start = time.perf_counter()
        with subprocess.Popen([exe, *args, "--out", dest], cwd=tmp, env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL) as proc:
            child = psutil.Process(proc.pid)
            while proc.poll() is None:
                try:
                    mem = child.memory_full_info()
                except psutil.NoSuchProcess:
                    break
                count += 1
                pss = max(pss, mem.pss)
                rss = max(rss, mem.rss)
                time.sleep(0.01)
        seconds = round(time.perf_counter() - start, 3)
        if proc.returncode or not count or not pss:
            raise RuntimeError(f"Failed to measure {args[0]} (exit {proc.returncode})")
        audit = verify(dest, args[0], expected)
        return {"seconds": seconds, "peak_pss_bytes": pss, "peak_rss_bytes": rss,
                "samples": count, "output_bytes": tree_size(dest), "audit": audit}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--fonts", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="new JSON report")
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("PSS sampling in this development tool requires Linux")
    if args.repeat < 1 or args.out.exists():
        parser.error("choose at least one sample and a new report path")
    exe = args.exe.resolve(strict=True)
    fonts = args.fonts.resolve(strict=True)
    archive = exe.parent.with_suffix(".zip")
    results = {}
    report = {
        "platform": platform.platform(), "cpus": os.cpu_count(), "observer": psutil.__version__,
        "bundle_bytes": tree_size(exe.parent), "exe_sha256": digest(exe),
        "font_directory_bytes": tree_size(fonts), "repeat": args.repeat, "runs": results,
        "method": "Fresh CLI processes. PATH empty. 10 ms sleep between PSS samples. No cache flush.",
    }
    if archive.is_file():
        report.update(zip_bytes=archive.stat().st_size, zip_sha256=digest(archive))
    with tempfile.TemporaryDirectory() as folder:
        for name, command, expected in jobs(args.cache.resolve(), fonts, Path(folder)):
            rows = results[name] = [sample(exe, command, expected) for _ in range(args.repeat)]
            if any(row["audit"] != rows[0]["audit"] for row in rows):
                raise ValueError(f"Non-reproducible artifacts for {name}")
            median = statistics.median(r["seconds"] for r in rows)
            max_pss = max(r["peak_pss_bytes"] for r in rows) / 1024**2
            print(f"{name:<20} median {median:.3f} s, max sampled PSS {max_pss:.1f} MiB", flush=True)
    if results["apply cn-land"][0]["audit"]["sha256"] != results["edit cn-land"][0]["audit"]["sha256"]:
        raise ValueError("apply and edit produced different documents")
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
