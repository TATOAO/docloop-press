# press-py

A first [`renderer/1`](https://github.com/TATOAO/docloop-spec/blob/main/03-renderer.md) candidate for measuring DOCX paragraph layout against Word. It emits a full-document PDF in the final revision view (layout level 0).

## Setup and checks

Install uv and put a checkout of docloop-spec alongside docloop-press. Set `DOCLOOP_SPEC` to its absolute path if using another location. The CLI uses the JSON schemas from that checkout. From this directory run

```sh
uv sync --locked
uv run --frozen python -B -m unittest -v
```

The checks generate local documents and use the Bitstream Vera Sans TTF distributed with ReportLab. They inspect the embedded font, PDF text, geometry, metadata, repeatability, input checks and error responses. Additional tests build mixed collections locally and exercise face selection, embedding restrictions and file changes. To validate the manifest and sample outputs, run these commands from the docloop-press root with a sibling spec checkout.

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

For a new request, supply `params.document.path`, `params.fontset.path`, `params.fontset.id` and `params.outputs = ["pdf"]`.

## Fontsets

Pass an explicit directory containing regular font files. The renderer hashes every top-level `.ttf`, `.ttc`, `.otf` and `.otc` file, including unused faces and collections. Extensions are case-insensitive. Compute the ID by sorting the files' lowercase SHA-256 hex digests, joining them with a newline and hashing that ASCII string. Prefix the resulting hex digest with `sha256:`. A collection contributes one digest. An ID mismatch stops the render.

The renderer reads metadata lazily, then verifies each selected file again before loading it into ReportLab. It searches only the requested directory. Family, full and PostScript names are matched case-insensitively. Regular faces (upright, normal width, weight 400) take priority, followed by the nearest weight and width. File digest and collection index break ties. The same ordering supplies a default if the document omits a family. The response lists loaded faces, their file hashes and zero-based collection indexes under `provenance.x-press-py.fonts`.

The PDF backend embeds static TrueType outlines, including faces in collections. It skips CFF, variable fonts and faces with missing OS/2 metadata or restrictions on outline embedding or subsetting. An unavailable requested family produces an `environment` warning naming the substitute from the verified fontset. A fontset with no usable face fails. Supply fonts you have permission to use and embed.

## Direct paragraph spacing

Single spacing uses each face's vertical metrics. Press combines the largest ascent and descent on a line, applies automatic spacing in 240ths of a line and treats fixed and minimum spacing as twips. Consecutive paragraphs share the larger of the two adjacent spaces. Faces without cap height information retain an em-box baseline. The baseline within a fixed-height line is approximate.

For documents without styles the fallback uses 278/240 line spacing and 8 pt after a paragraph. These estimates come from direct-formatting probes on Word 16.0.20625.20174. With 12 pt Arial, for example, repeated baselines were about 15.98 pt apart with the line setting omitted and 13.80 pt apart with an explicit single line. A document's styles and compatibility settings can change these values.

A leading or consecutive manual break takes its empty line height from the break's run. The empty line at the end of a paragraph uses the paragraph mark's run properties. With no explicit mark formatting, the measured single-line advance is about 14.64 pt on the same Word build.

## Limits

- The renderer lays out main-story paragraphs in one section. It reads page size and margins, direct run sizes and font names, left/center/right alignment, basic paragraph spacing, explicit line and page breaks. It includes inserted text and skips deleted and hidden runs. It wraps at spaces and uses approximate line heights.
- Missing glyphs become question marks with a warning. Complex script shaping, theme font resolution and mixed scripts in a single run are outside this baseline.
- Skipped elements such as tables, drawings and style definitions produce structured warnings. Any warning makes the response `partial`. Requests for revision views other than final or individual pages are unsupported.
- The renderer reads only the main XML part of a DOCX, without extracting files or following relationships. It rejects DTDs and limits inputs to 32 MiB packages, 2 MiB main XML parts and 1,000 pages. The deadline is checked during layout and before writing the PDF.
- Local comparisons are advisory. Scoring for admission requires the official evaluation process and matching fontsets.
