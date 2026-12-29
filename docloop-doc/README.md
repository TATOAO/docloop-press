# DocLoop for binary Word documents

Inspect, edit, render and compare Word 97–2003 `.doc` files. The application reads the compound file, lays out its contents and saves binary Word streams directly. **After installation it runs offline without an office suite, background service, Java, WSL or container.** Keep the original document. This is an advisory implementation with [known limits](#limits).

**Check the rendered pages before relying on placement.** On [20 new public forms](acceptance/REVIEW.md#new-public-pairs), 17 rendered, 16 matched the publisher's page count and two met the complete 3 pt criterion. The [main development set](acceptance/RESULTS.md) matched 43 of 43 page counts and met that criterion on 20. Published editions and fonts can differ.

## Get started

For an existing **standalone build**, extract the entire folder for your operating system and architecture. Keep `_internal` alongside the executable. Run `./docloop-doc` from the folder on Linux or macOS, or `.\docloop-doc.exe` in PowerShell. Python and the runtime libraries are included. See `START-HERE.txt` inside the extracted folder for commands you can paste into a terminal. On POSIX use an extractor that preserves executable modes and symbolic links, such as `unzip`. Fonts come from your machine.

For a **source checkout**, run the commands below from `docloop-doc/` in Press, or from the extracted source package. Use Python 3.11+ and the dependencies in [pyproject.toml](pyproject.toml). [uv](https://docs.astral.sh/uv/) can install the locked versions. No sibling checkout is required.

On **Windows ARM64**, use [x64 Python 3.12](acceptance/PORTABILITY.md#windows-arm64) for the locked binary dependencies. Select it with `uv sync --locked --python cpython-3.12-windows-x86_64-none` in place of the first command below.

```sh
uv sync --locked
uv run --locked docloop-doc describe
uv run --offline --locked python -B -m unittest -v tests.test_workflow
```

The workflow tests generate a binary document and a font locally. To inspect your own document, run `uv run --locked docloop-doc inspect original.doc --detail format --out inspection`.

To install a **wheel** in a virtual environment, use `python -m pip install dist/docloop_doc-0.2.0-py3-none-any.whl`. Both pip and uv normally download dependencies. For offline installation, put the wheel and its dependencies for the target platform and Python version in one directory and use `python -m pip install --no-index --find-links ./wheelhouse docloop-doc==0.2.0`.

After installation, `python -m legacydoc` and `docloop-doc` run the same CLI. From a checkout, prefix the examples below with `uv run --locked`. Use a **new or empty directory** for every job.

## Review a change

```sh
docloop-doc edit original.doc --find "2020" --occurrence 1 --replace "2026 (draft)" --out change
docloop-doc compare original.doc change/edited.doc --out independent
```

Open `change/comparison/index.html` locally. Check the applied operations, review notes, changed text and highlighted page areas. For a number in a table, also check that the full replacement fits in the cell. The independent comparison rereads both files without an edit log.

| Under `change/` | What to verify |
| --- | --- |
| `edited.doc` | New binary document, reopened and checked before publication |
| `response.json` | Status, warnings, operation targets, save method, hashes and changed pages |
| `comparison/report.json` | Canonical changes, including differences that may be invisible on final pages |
| `comparison/visual.json` | Page count, raster differences and their locations |
| `comparison/{left,right}/` | Each side's own `inspect.json`, `document.pdf` and render result |
| `fontset.json` | Files and faces used for the shared font snapshot |

A successful job exits 0. Read `status` in `response.json`. **`partial` means there are warnings** such as font substitution, clipping, skipped operations or a content change with no visible difference. A nonzero exit means the job failed. Correct the error and use a fresh output directory. A failed combined `edit` publishes no edited document. Use `apply` to save independently of rendering.

### Other commands

```sh
docloop-doc inspect original.doc --view canonical --detail format --out details
docloop-doc apply original.doc --ops ops.json --dry-run --out check
docloop-doc apply original.doc --ops ops.json --output revised.doc --out saved
docloop-doc compare original.doc saved/revised.doc --content-only --out text-diff
docloop-doc fontset ./fonts
docloop-doc render original.doc --fonts ./fonts --view final --png --pages 0 --dpi 144 --out first-page
docloop-doc compare first.pdf second.pdf --dpi 144 --out page-diff
```

- Inspection, `apply` and DOC `compare --content-only` need no fonts. For rendering, the convenience CLI uses `--fonts DIR`, then `DOCLOOP_DOC_FONTS`, then system discovery. [Automatic discovery](acceptance/REVIEW.md#automatic-font-discovery) checks character coverage and shares one font snapshot across both sides of a comparison. For reproducible layout, put regular TTF, OTF, TTC or OTC files directly in a dedicated directory. Avoid symlinks. Use fonts you may embed and subset. Missing faces or glyphs can affect pagination.
- DOC comparison checks both canonical content and final-view pixels. Pending revisions, hidden text and field data can differ while the pages look the same. Different files with no detected content changes also produce a warning. Pixel equality alone cannot establish that fields or other hidden records survived.
- PDF comparison checks two fixed exports. No DOC text comparison is inferred from PDF pixels. Use `--no-html` for machine-readable results without a review page.
- `--pages`, paths, columns, rows, offsets and JSON page indices start at zero. Human-facing page numbers and `--occurrence` start at one. A range includes its start and excludes its end.

## Editing

For a single replacement, `--find` must match exactly once unless you provide `--occurrence`. For several changes, save a UTF-8 array as `ops.json`. This example assumes the strings occur once.

```json
[
  {
    "op": "text.replace",
    "target": {"find": "Draft 2020"},
    "expect": {"text": "Draft 2020"},
    "args": {"text": "Draft 2026"}
  },
  {
    "op": "char.set",
    "target": {"find": "Draft 2026"},
    "args": {"bold": true}
  }
]
```

The second operation sees the first saved and reopened document. A dry run performs the same validation in memory. The default is atomic. `--non-atomic` can skip individual operation errors and records the reasons. Inspect the operation results even if the command exits 0.

| Operations | Scope |
| --- | --- |
| `text.insert`, `text.replace`, `text.delete` | Literal text inside one paragraph. Replacement inherits the first character's formatting. Mixing formats can lose styling and produces a warning. |
| `text.replace_all` | Non-overlapping matches in body paragraphs |
| `char.set`, `para.set` | Character and paragraph properties representable in the file |
| `para.insert`, `para.split` | Insert relative to a paragraph or split at a text position |
| `table.cell_text` | A single-paragraph cell addressed by table path, row and column |
| `break.insert` | Line, page or column break |

Copy story and path values from a canonical inspection. For example, a range can be `{"story":"word/document.xml","path":"/body/p[0]","start":0,"end":5}`. The story name is a protocol identifier. Offsets count Unicode scalar values in the inspected paragraph. A document may store those characters in compressed pieces or UTF-16. A repeated substring can yield several equally valid alignments in a text diff. Use the operation's resolved range to identify the actual target.

Text inserted at either edge of a nonempty bookmark or comment selection stays outside that range. A replacement starting at its first character remains selected. Insertion fails if preserving the boundaries would put paired limits out of order. For comment text, insert after the leading comment marker. The save checks include this marker and each bookmark pairing. Inserting a paragraph after the current one starts just before its paragraph mark. If a bookmark includes that mark, the inserted paragraph falls inside the bookmark.

`native_patch` changes compatible text in place in a copy. `native_rewrite` rebuilds changed pieces, format pages and position tables for changes such as growth. `native_format` writes formatting records. A job can use more than one method. `unchanged` means the output bytes equal the input. Save verification checks the reopened text, unaffected formatting, fields, anchors and other records. Replacing the text back is **not a general undo**. It cannot reconstruct discarded mixed styles or distinguish an inherited setting from a new explicit one.

## Limits

- Input must be a real Word binary file. DOCX, RTF, templates, password protection, macros, embedded OLE objects and detected signatures are unsupported. The reader rejects overlapping text pieces. Restricted forms and files that recommend read-only access can be readable while edits and dry runs are refused. Pending text revisions block editing. Creating tracked changes, editing inside fields, crossing paragraph boundaries, deleting paragraphs and adding section breaks are unsupported.
- Layout can differ from Word, especially with substitute fonts, complex tables, floating shapes, text wrapping and page breaks. Full bidirectional and vertical writing, dictionary hyphenation and printer metrics are incomplete. Drawings include textboxes, common geometry and embedded raster images. WMF, EMF and PICT cannot be painted. Some geometry and fills are approximate.
- Final and original views project text revisions. The engine records changes in preserved formatting and revision metadata. It does not reconstruct earlier formatting, join deleted paragraphs or draw comment balloons. Many fields use cached results. Local page counters respect locks. Private results are omitted from printed text and retained for inspection. There is no general field recalculation.
- The content comparison covers the modeled stories and properties. Other records can differ. Clipping diagnostics cover detected overflow and cannot prove every glyph is visible. Review the output in the intended reader before relying on exact print layout.
- Use a trusted workspace. No macros or external links are evaluated. The process has no special sandbox. An edited file can retain old bytes, hidden text or metadata. A review can include document text, comments and page images. Keep these artifacts private. Do not use this tool for redaction.
- Input limits include 64 MiB per DOC, four million UTF-16 units, 128 MiB per PDF and 500 operations per job. Encrypted PDFs are rejected. Deadlines are checked between processing steps. Large jobs may need `--deadline-ms` or a separate process supervisor.

## Build and check

```sh
uv lock --check
uv run --locked python -B -m unittest discover -v
uvx ruff check doc.py legacydoc tests acceptance tools
uv build
uv sync --locked --group bundle --no-editable
uv run --locked --group bundle --no-editable python -B tools/bundle.py --out dist/standalone --zip
```

Build the standalone folder on each target platform with [PyInstaller](https://pyinstaller.org/en/stable/usage.html). The build checks its own manifest and runs the workflow tests against the executable before publishing. Use a fresh destination. The [tested Linux x86-64 build](acceptance/PORTABILITY.md) takes 61.5 MiB extracted, excludes fonts and links against glibc 2.38 symbols. Build on your target baseline if you need compatibility with an older system. Native Windows and macOS builds remain unverified. The locked dependencies lack a native Windows ARM64 wheel for HarfBuzz's Python binding.

Start with [one downloadable form](acceptance/README.md#start-with-one-form). The [reopen checks](acceptance/REOPEN.md) cover growth, formatting, hidden fields and an independent desktop reader. The [additional 20 forms](acceptance/ADDITIONAL.md) and [18 forms used during review](acceptance/POST-FREEZE.md) are development samples. The [review report](acceptance/REVIEW.md) separates reference differences, font substitution and layout defects. These advisory checks do not certify agreement with Microsoft Word or a DocLoop gate.

## Using the Press manifest

The [manifest](docloop.impl.json) declares `application/msword` in `x-docloop-doc.formats`. Route binary DOC files here. The shared DocLoop schemas validate the envelopes, while the editor reads and writes binary Word streams. For DOCX rendering see [press-py](https://github.com/TATOAO/docloop-press/tree/main/press-py).

Run the manifest command from this directory with the project's Python environment active. With uv, use `uv run --offline --locked python -B -m legacydoc run --request job.json --out result`. A batch render requires an explicit font directory and its ID from `docloop-doc fontset`. It never searches system fonts. Local reports do not establish admission to the DocLoop registry or agreement with the Word reference.

## Implementation map

- [File reader](legacydoc/binary.py), [document model](legacydoc/model.py) and [drawing records](legacydoc/officeart.py) interpret [MS-DOC](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-doc/) and [MS-ODRAW](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-odraw/).
- [Editor](legacydoc/edits.py), [save](legacydoc/save.py) and [reopen checks](legacydoc/verify_edits.py) work directly on binary streams.
- [Pagination](legacydoc/layout.py), [lines](legacydoc/lines.py), [tables](legacydoc/tables.py), [font shaping](legacydoc/shaping.py) and [PDF generation](legacydoc/pdfwriter.py) produce fixed pages.
- [Content](legacydoc/content.py) and [visual](legacydoc/visual.py) comparisons feed the [offline viewer](legacydoc/review.html).
- [Protocol](legacydoc/protocol.py) and [local schemas and catalog](legacydoc/spec/README.md) validate batch requests and results. Relative input paths resolve from the request file's directory.

[Apache-2.0 license](LICENSE) and [Press notice](NOTICE). The copied protocol files carry their [upstream notice](legacydoc/spec/NOTICE).
