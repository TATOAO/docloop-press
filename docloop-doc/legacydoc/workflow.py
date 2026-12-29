"""Run binary document jobs and compare the resulting fixed snapshots."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .errors import Failure
from .files import PDF_LIMIT, digest, read_ref, write_json
from .validation import comparison_threshold, remaining, validate_schema

if TYPE_CHECKING:
    from .fonts import FontSet


def _html(out, paths, labels, visual, content=None, warnings=(), operations=()):
    from .review import write_review

    path = out / "index.html"
    write_review(path, *paths, visual, content, *labels, warnings=warnings, operations=operations)
    with path.open("rb") as stream:
        return {"path": path.name, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def _inspect(doc, detail="format", view="canonical", scope=None):
    result = doc.inspect(detail=detail, view=view, scope=scope)
    validate_schema("edit.schema.json#/$defs/InspectResult", result, result=True)
    return result


@dataclass
class Workflow:
    """One request owns its staged artifacts and optional font snapshot."""

    work: Path
    out: Path
    deadline: float
    provenance: dict
    warnings: list = field(default_factory=list)
    fonts: FontSet | None = None
    font_directory: Path | None = None

    def _default_directory(self):
        location = self.font_directory or os.getenv("DOCLOOP_DOC_FONTS")
        return Path(location) if location else None

    def set_fonts(self, directory=None, expected=None, *, documents=(), view="final"):
        from .fonts import FontSet

        directory = directory or self._default_directory()
        if directory is None:
            from .shaping import document_codepoints

            requested = {f for doc in documents for f in doc.formats.fonts}
            self.fonts = FontSet.create(self.work / "fonts", expected=expected, requested=requested,
                                        codepoints=document_codepoints(documents, view))
        else:
            self.fonts = FontSet.create(self.work / "fonts", directory, expected)
        self.provenance["fontset"] = self.fonts.id
        write_json(self.out / "fontset.json", self.fonts.manifest)
        remaining(self.deadline)

    def _warnings(self, name, items):
        for item in items:
            details = {**item.get("details", {}), "source": name}
            self.warnings.append({**item, "details": details})

    def _snapshot(self, name, data, *, editing=False):
        from .model import Document

        remaining(self.deadline)
        self.provenance["inputs"][name] = "sha256:" + digest(data)
        doc = Document(data, editing=editing)
        self.provenance.setdefault("x-docloop-doc.sources", {})[name] = doc.binary.info
        remaining(self.deadline)
        return doc

    def _render(self, name, doc, dest, params):
        from .render import render

        remaining(self.deadline)
        if self.fonts is None:
            self.set_fonts(documents=(doc,), view=params.get("view", {}).get("revisions", "final"))
        publication = {"provenance": {}, "warnings": []}
        result = render(doc, params, self.fonts, dest, publication, deadline=self.deadline)
        remaining(self.deadline)
        validate_schema("render.schema.json#/$defs/RenderResult", result, result=True)
        info = publication["provenance"]
        if name == "document":
            self.provenance.update(info)
        self.provenance.setdefault("x-docloop-doc.fonts", {})[name] = {
            "requested": info["x-docloop-doc.requested_fonts"],
            "embedded": info["x-docloop-doc.pdf_fonts"],
        }
        # Parsing inline pictures during layout can add document warnings.
        self._warnings(name, doc.warnings)
        self._warnings(name, publication["warnings"])
        return result

    def document(self, directory, method, params, *, compare=False, dpi=144):
        data = read_ref(directory, params["document"])
        doc = self._snapshot("document", data, editing=method == "apply")
        if method == "inspect":
            self._warnings("document", doc.warnings)
            return _inspect(doc, params.get("detail", "outline"), params.get("view", "canonical"),
                            params.get("scope"))
        if method == "render":
            if "fontset" in params:
                ref = params["fontset"]
                self.set_fonts(directory / ref["path"].replace("\\", "/"), ref["id"])
            return self._render("document", doc, self.out, params)

        from .edits import apply_ops

        if not compare:
            self._warnings("document", doc.warnings)
        result, edited, save_method = apply_ops(doc, params, deadline=self.deadline,
                                                warnings=self.warnings)
        remaining(self.deadline)
        result["output"] = None
        skipped = [item for item in result["results"] if item["status"] == "skipped"]
        if skipped:
            noun = "edit" if len(result["results"]) == 1 else "edits"
            self.warnings.append({
                "code": "unsupported_op", "count": len(skipped),
                "feature": "x-docloop-doc.skipped",
                "message": f"Skipped {len(skipped)} of {len(result['results'])} {noun}.",
                "details": {"operations": [
                    {"index": item["index"], "message": item["error"]["message"]}
                    for item in skipped[:10]
                ]},
            })
        if not params.get("dry_run"):
            path = self.out / params["output"]
            with path.open("xb") as stream:
                stream.write(edited)
            result["output"] = {"path": path.name, "sha256": digest(edited)}
            self.provenance["x-docloop-doc.save_method"] = save_method
            if compare:
                # Reconstruct both sides from bytes, independent of editor state.
                del doc
                side = self.out / "comparison"
                side.mkdir()
                self.documents((data, edited), ("Original", "Edited"), side, dpi=dpi,
                               operations=result["results"])
        validate_schema("edit.schema.json#/$defs/ApplyResult", result, result=True)
        return result

    def pdfs(self, directory, params):
        from .visual import compare_pdfs

        # Freeze both PDFs before either the comparator or viewer reads them.
        paths, labels = [], []
        for side in ("left", "right"):
            ref = params[side]["pdf"]
            data = read_ref(directory, ref, PDF_LIMIT)
            self.provenance["inputs"][side] = "sha256:" + digest(data)
            path = self.work / (side + ".pdf")
            path.write_bytes(data)
            del data
            paths.append(path)
            labels.append(Path(ref["path"].replace("\\", "/")).name)
        visual = compare_pdfs(*paths, deadline=self.deadline, dpi=params.get("dpi", 144),
                              threshold=comparison_threshold(params),
                              metrics=params.get("metrics"), view=params["left"]["view"])
        result = {"report": write_json(self.out / "report.json", visual)}
        if "index.html" in params.get("outputs", []):
            result["html"] = _html(self.out, paths, labels, visual)
        validate_schema("diff.schema.json#/$defs/CompareResult", result, result=True)
        return result

    def documents(self, pair, labels, dest, *, dpi=144, html=True, content_only=False, operations=()):
        """Prepare independent canonical inspections and optional final-view PDFs."""
        from .content import compare_content

        if type(dpi) is not int or not 18 <= dpi <= 1200:
            raise Failure("invalid_request", "DPI must be an integer in 18..1200")
        sources = dict(zip(("left", "right"), pair, strict=True))
        prepared = {}
        if not content_only and self.fonts is None and self._default_directory() is None:
            # Match families and coverage from both sides before either render.
            prepared = {name: self._snapshot(name, data) for name, data in sources.items()}
            self.set_fonts(documents=prepared.values())
        snapshots, paths = [], []
        for name, data in sources.items():
            doc = prepared.pop(name) if prepared else self._snapshot(name, data)
            folder = dest / name
            folder.mkdir()
            snapshot = _inspect(doc)
            write_json(folder / "inspect.json", snapshot)
            snapshots.append(snapshot)
            if content_only:
                self._warnings(name, doc.warnings)
            else:
                params = {"outputs": ["pdf"], "view": {"revisions": "final", "comments": False}}
                result = self._render(name, doc, folder, params)
                paths.append(folder / result["pdf"]["path"])
                write_json(folder / "result.json", result)
            del doc

        remaining(self.deadline)
        inputs = self.provenance["inputs"]
        hashes = [inputs[name].removeprefix("sha256:") for name in ("left", "right")]
        content = compare_content(*snapshots, *hashes)
        del snapshots, snapshot
        validate_schema("diff.schema.json#/$defs/Report", content, result=True)
        if not content["diffs"] and hashes[0] != hashes[1]:
            self.warnings.append({
                "code": "x-docloop-doc.unmodeled_difference",
                "message": "No differences in modeled content. Binary files differ and may contain "
                           "settings or records outside this comparison.",
            })
        result = {"report": write_json(dest / "report.json", content)}
        if content_only:
            return result

        from .visual import compare_pdfs

        visual = compare_pdfs(*paths, deadline=self.deadline, dpi=dpi)
        write_json(dest / "visual.json", visual)
        # A single page-count event can represent several inserted or deleted
        # pages, including blank pages with no pixel-level differences.
        low, high = sorted(visual[name]["page_count"] for name in ("left", "right"))
        changed_pages = set(range(low, high))
        changed_pages.update((d.get("left") or d["right"])["page"] for d in visual["diffs"])
        self.provenance["x-docloop-doc.comparison"] = {
            "directory": dest.relative_to(self.out).as_posix(),
            "content_changes": len(content["diffs"]),
            "visual_changes": len(visual["diffs"]),
            "changed_pages": sorted(changed_pages),
        }
        if content["diffs"] and not visual["diffs"]:
            self.warnings.append({"code": "x-docloop-doc.no_visible_change",
                                  "message": "Content changed. No pixel changes measured in this view. "
                                             "Check fonts, revisions and hidden text."})
        if html:
            result["html"] = _html(dest, paths, labels, visual, content, self.warnings, operations)
        return result
