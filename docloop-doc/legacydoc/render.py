"""Paginate a parsed document and publish a renderer/1 bundle."""

from __future__ import annotations

from contextlib import closing

from .errors import Failure
from .pdf import font_inventory, page_order, publish_pdf
from .validation import remaining, validate_schema

DEFAULT_VIEW = {"revisions": "final", "comments": False}


def render(doc, params, fonts, dest, response, deadline=None) -> dict:
    """Draw once, then select pages so that page fields retain their original values."""
    from .canvas import Canvas
    from .layout import paginate

    remaining(deadline)
    view = params.get("view", DEFAULT_VIEW)
    validate_schema("common.schema.json#/$defs/RenderView", view)
    if view["revisions"] not in ("final", "original"):
        raise Failure("unsupported_feature", "Only final and original render views are supported")
    outputs = params.get("outputs", ["pdf"])
    if "pdf" not in outputs:
        raise Failure("invalid_request", "Render outputs must include pdf")
    if set(outputs) - {"pdf", "png"} or params.get("layout_level"):
        raise Failure("unsupported_feature", "Only PDF and PNG render outputs are supported")
    if params.get("options"):
        raise Failure("unsupported_feature", "No renderer options are supported")

    # Release page commands and font mappings before allocating PDFium rasters,
    # including on errors that leave a partial canvas.
    with closing(Canvas(fonts)) as canvas:
        count = paginate(doc, canvas, view=view["revisions"], deadline=deadline)
        remaining(deadline)
        if count != len(canvas.pages):
            raise Failure("internal", "Canvas page count differs from pagination")
        # Select before subsetting fonts and images. Besides bounding the output,
        # this keeps unused pages out of the PDF and its font audit.
        pages = page_order(count, params.get("pages"))
        canvas.pages = [canvas.pages[i] for i in pages]
        data = canvas.pdf()
        requested = sorted(canvas.requested_fonts)
        warnings = list(canvas.warnings)
    remaining(deadline)
    embedded, unembedded = font_inventory(data)
    if unembedded:
        raise Failure("environment", "The rendered PDF depends on unembedded fonts",
                      details={"names": unembedded})
    result = publish_pdf(data, dest, pages, png="png" in outputs, dpi=params.get("dpi", 96),
                         deadline=deadline)
    result["view"] = {"revisions": view["revisions"], "comments": False}
    info = response["provenance"]
    info["x-docloop-doc.pdf_fonts"] = embedded
    info["x-docloop-doc.requested_fonts"] = requested
    response["warnings"].extend(warnings)
    remaining(deadline)
    return result
