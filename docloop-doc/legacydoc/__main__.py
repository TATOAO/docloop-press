"""Command-line entry points. Run python -m legacydoc --help."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .errors import Failure
from .protocol import DEFAULT_DEADLINE, JSON_LIMIT, MANIFEST, batch, dispatch, publish


def _parse():
    parser = argparse.ArgumentParser(prog="legacydoc", description="Word 97-2003 binary documents")
    parser.add_argument("--version", action="version", version=f"{MANIFEST['id']} {MANIFEST['version']}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("describe", help="print the implementation manifest")
    run = sub.add_parser("run", help="execute a DocLoop request")
    run.add_argument("--request", type=Path, required=True)
    run.add_argument("--out", required=True, type=Path)

    fontset = sub.add_parser("fontset", help="print the font inventory and its content ID")
    fontset.add_argument("directory", type=Path)

    def command(name, help_text, *, pair=False):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("left" if pair else "document", type=Path)
        if pair:
            p.add_argument("right", type=Path)
        renders = name in {"render", "edit", "compare"}
        p.add_argument("--fonts", type=Path,
                       help="font directory for rendering" if renders else argparse.SUPPRESS)
        p.add_argument("--out", type=Path, required=True, help="new or empty output directory")
        # A full comparison lays out and rasterizes both documents.
        p.add_argument("--deadline-ms", type=int,
                       default=300_000 if name in {"edit", "compare"} else DEFAULT_DEADLINE,
                       help="total time limit in milliseconds (default %(default)s)")
        if name != "inspect":
            p.add_argument("--dpi", type=int, default=96 if name == "render" else 144,
                           help="raster resolution (default %(default)s)" if renders else argparse.SUPPRESS)
        return p

    render = command("render", "render a .doc to PDF and optional PNG images")
    render.add_argument("--png", action="store_true")
    render.add_argument("--pages", nargs="+", type=int, metavar="INDEX", help="zero-based page indexes")
    render.add_argument("--view", choices=["final", "original"], default="final")
    inspect = command("inspect", "inspect stories, paragraphs, tables and runs")
    inspect.add_argument("--detail", choices=["outline", "text", "format"], default="text")
    inspect.add_argument("--view", choices=["canonical", "final", "original"], default="canonical")
    for name, help_text in [("apply", "apply edits and write a verified binary .doc"),
                            ("edit", "apply edits, then compare the saved .doc to the original")]:
        edit = command(name, help_text)
        source = edit.add_mutually_exclusive_group(required=True)
        source.add_argument("--ops", type=Path, help="JSON array of catalog operations")
        source.add_argument("--find", help="exact text to replace in one paragraph")
        edit.add_argument("--replace", help="replacement text, may be empty")
        edit.add_argument("--occurrence", type=int, help="one-based match number")
        edit.add_argument("--output", default="edited.doc", help="filename under --out")
        edit.add_argument("--non-atomic", action="store_true", help="skip operations that fail")
        if name == "apply":
            edit.add_argument("--dry-run", action="store_true", help="apply in memory only")
    compare = command("compare", "compare two .doc files or two fixed PDFs", pair=True)
    compare.add_argument("--no-html", action="store_true")
    compare.add_argument("--content-only", action="store_true", help="inspect .doc files without rendering")
    return parser.parse_args()


def _ops(args):
    from .files import parse_json, read_file

    if args.ops is not None:
        if args.occurrence is not None or args.replace is not None:
            raise Failure("invalid_request", "Use --occurrence and --replace only with --find")
        return parse_json(read_file(args.ops, JSON_LIMIT, "operation list"))
    if args.replace is None:
        raise Failure("invalid_request", "--find requires --replace")
    target = {"find": args.find}
    if args.occurrence is not None:
        target["occurrence"] = args.occurrence
    return [{"op": "text.replace", "target": target, "expect": {"text": args.find},
             "args": {"text": args.replace}}]


def _command(args):
    from .files import DOC_LIMIT, read_file

    method = "apply" if args.command == "edit" else args.command
    interface = {"compare": "comparator", "render": "renderer"}.get(method, "editor")

    def run(flow, response, started):
        response["id"] = args.command
        flow.font_directory = args.fonts
        if method == "compare":
            sides = (args.left, args.right)
            if any(p.suffix.lower() == ".pdf" for p in sides):
                if not all(p.suffix.lower() == ".pdf" for p in sides) or args.content_only or args.fonts:
                    raise Failure("invalid_request", "Use two PDFs without --fonts or --content-only")
                params = {"mode": "render", "dpi": args.dpi, "outputs": ["report.json"]}
                if not args.no_html:
                    params["outputs"].append("index.html")
                for name, path in zip(("left", "right"), sides, strict=True):
                    params[name] = {"kind": "render_bundle", "pdf": {"path": str(path)}}
            else:
                pair = tuple(read_file(p, DOC_LIMIT, "document") for p in sides)
                return flow.documents(pair, [p.name for p in sides], flow.out,
                                      dpi=args.dpi, content_only=args.content_only, html=not args.no_html)
        else:
            params = {"document": {"path": str(args.document)}}
            if method == "render":
                params.update(outputs=["pdf", "png"] if args.png else ["pdf"], dpi=args.dpi,
                              pages=args.pages, view={"revisions": args.view})
            elif method == "inspect":
                params.update(detail=args.detail, view=args.view)
            else:
                params.update(ops=_ops(args), atomic=not args.non_atomic, output=args.output,
                              dry_run=getattr(args, "dry_run", False))
        request = {"schema": "docloop.request/1", "id": args.command,
                   "interface": interface, "method": method, "params": params}
        return dispatch(flow, request, Path.cwd(), compare=args.command == "edit",
                        dpi=getattr(args, "dpi", 144), automatic_fonts=True)

    return publish(args.out, interface, run, args.deadline_ms)


def _report(out, reply):
    print(f"{reply['status']}  {out / 'response.json'}")
    result = reply["result"]
    provenance = reply["provenance"]
    if "results" in result:
        items = result["results"]
        count = sum(item["status"] == "ok" for item in items)
        verb = "applied" if result.get("output") else "validated for dry run"
        noun = "operation" if len(items) == 1 else "operations"
        print(f"{count} of {len(items)} {noun} {verb}")
    if result.get("output"):
        method = provenance["x-docloop-doc.save_method"]
        print(f"{method}  {out / result['output']['path']}")
    if "pdf" in result:
        print(f"{result['page_count']} page(s)  {out / result['pdf']['path']}")
    if "report" in result:
        print(f"Report  {out / result['report']['path']}")
    summary = provenance.get("x-docloop-doc.comparison")
    if summary:
        folder = out / summary["directory"]
        pages = ", ".join(str(i + 1) for i in summary["changed_pages"]) or "none"
        print(f"{summary['content_changes']} content difference(s), "
              f"{summary['visual_changes']} visual difference(s). Changed pages: {pages}")
        if (folder / "index.html").is_file():
            print(f"Review  {folder / 'index.html'}")
    elif "html" in result:
        print(f"Review  {out / result['html']['path']}")
    for warning in dict.fromkeys(w.get("message", w["code"]) for w in reply["warnings"]):
        print(warning, file=sys.stderr)


def main():
    # Redirected streams on Windows may default to a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = _parse()
    try:
        if args.command == "describe":
            print(json.dumps(MANIFEST, ensure_ascii=False, indent=2))
            return 0
        if args.command == "fontset":
            from .fonts import FontSet

            with TemporaryDirectory() as root:
                fonts = FontSet.create(Path(root) / "fonts", args.directory)
                print(json.dumps(fonts.manifest, ensure_ascii=False, indent=2))
            return 0
        if args.command == "run":
            code, response = batch(args.request, args.out)
        else:
            code, response = _command(args)
            if not code:
                _report(args.out, response)
        if code:
            print(json.dumps(response["error"], ensure_ascii=False), file=sys.stderr)
        return code
    except Failure as exc:
        print(json.dumps(exc.as_dict(), ensure_ascii=False), file=sys.stderr)
        return exc.exit_code
    except ImportError as exc:
        error = Failure("environment", f"Cannot load a required component: {exc}")
        print(json.dumps(error.as_dict(), ensure_ascii=False), file=sys.stderr)
        return error.exit_code
    except OSError as exc:
        print(f"Cannot use the output directory: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
