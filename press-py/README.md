# press-py

A first [`renderer/1`](https://github.com/TATOAO/docloop-spec/blob/main/03-renderer.md) candidate for measuring DOCX paragraph layout against Word. It emits a full-document PDF in the final revision view (layout level 0).

## Setup and checks

Install uv and put a checkout of docloop-spec alongside docloop-press. Set `DOCLOOP_SPEC` to its absolute path if using another location. The CLI uses the JSON schemas from that checkout. From this directory run

```sh
uv sync --locked
uv run --frozen python -B -m unittest -v
```

The checks generate local documents and use the Bitstream Vera Sans TTF distributed with ReportLab. They inspect the embedded font, PDF text, geometry, metadata, repeatability, input checks and error responses. To validate the manifest and sample outputs, run these commands from the docloop-press root with a sibling spec checkout.

```sh
uv run --project ../docloop-spec python ../docloop-spec/tools/validate.py impl.schema.json press-py/docloop.impl.json
uv run --project ../docloop-spec python ../docloop-spec/tools/validate.py 'common.schema.json#/$defs/Response' press-py/test-output/*/out/response.json
uv run --project ../docloop-spec python ../docloop-spec/tools/validate.py 'render.schema.json#/$defs/RenderResult' press-py/test-output/*/out/result.json
```

## Render

After setup and checks, from this directory run

```sh
uv run --offline --no-sync python -B press.py describe
uv run --offline --no-sync python -B press.py run --request test-output/sample/request.json --out test-output/demo
```

Use a fresh output directory. Read `response.json` for the PDF path, hashes, page count, revision view, provenance and warnings. The sample request points to its document and font directory relative to the request file.

For a new request, supply `params.document.path`, `params.fontset.path`, `params.fontset.id` and `params.outputs = ["pdf"]`. The font directory must contain standalone, embeddable TTF files. Compute its ID by sorting the files' lowercase SHA-256 hex digests, joining them with a newline and hashing that ASCII string. Prefix the resulting hex digest with `sha256:`.

## Limits

- The renderer lays out main-story paragraphs in one section. It reads page size and margins, direct run sizes and font names, left/center/right alignment, basic paragraph spacing, explicit line and page breaks. It includes inserted text and skips deleted and hidden runs. It wraps at spaces and uses approximate line heights.
- The default face is the first by file digest. One face per family is selected in this order. A missing requested family produces an `environment` warning naming the substitute from the verified fontset. Missing glyphs become question marks with a warning. Complex script shaping, theme font resolution and mixed scripts in a single run are outside this baseline.
- Skipped elements such as tables, drawings and style definitions produce structured warnings. Any warning makes the response `partial`. Requests for revision views other than final or individual pages are unsupported.
- The renderer reads only the main XML part of a DOCX, without extracting files or following relationships. It rejects DTDs and limits inputs to 32 MiB packages, 2 MiB main XML parts and 1,000 pages. The deadline is checked during layout and before writing the PDF.
- Local comparisons are advisory. Scoring for admission requires the official evaluation process and matching fontsets.
