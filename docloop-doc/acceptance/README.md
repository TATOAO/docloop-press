# Reproduce the DOC checks

These are advisory checks on public downloads and five generated binary documents. The publisher PDF goes only to the diagnostics. The renderer and editor each receive the DOC independently. The publishers used several export tools and may have published different revisions. Only a run against the pinned Word reference on the oracle host can establish an official DocLoop result.

Run these commands from the source checkout after `uv sync --locked`. Use a fresh output directory for every run. The only step that downloads public documents is an explicit `--fetch`. Inspection, editing, rendering, review and comparison run locally without an office suite, Java, a service or another checkout.

See the [main results](RESULTS.md), [rewrite and independent reader checks](REOPEN.md) and [packaged measurements](PORTABILITY.md). The [20 additional pairs](ADDITIONAL.md) and [18 pairs used during review](POST-FREEZE.md) are development data. The [review fixes and fresh 20-pair check](REVIEW.md) have a separate record. Each [replay](REVIEW.md#reproduce-the-new-comparison) retains all its input failures.

The short revision IDs in these reports identify builds measured before the implementation moved to Press. To compare your build, use the local replay commands and record the source fingerprint and font set from the new summary.

## Start with one form

The [Eastern District of Missouri bankruptcy court](https://www.moeb.uscourts.gov/node/65) publishes Local Form 31 as a [DOC](https://www.moeb.uscourts.gov/sites/moeb/files/Notice_of_Withdrawal_of_Counsel_and_Entry.doc) and a [PDF](https://www.moeb.uscourts.gov/sites/moeb/files/Notice_of_Withdrawal_of_Counsel_and_Entry.pdf). The first run fetches both files, verifies both SHA-256 values and edits private test copies. Keep all downloads and outputs local. They include third-party content.

```sh
uv run --locked python -B -m acceptance.suite --fetch --case moeb31 --keep --out test-output/form
```

Open these files locally.

| File under `test-output/form/` | What to check |
| --- | --- |
| `moeb31/publisher.html` | The published PDF alongside the unedited DOC render. Press H to hide the overlay. |
| `moeb31/edit/comparison/index.html` | The first 2020 becomes 2026 on page 2. Inspect the text range and changed pixels. |
| `moeb31/standalone/report.json` | A fresh comparison of the two renamed binaries, with no operations supplied. |
| `moeb31/extra/ops.json` | A longer replacement of 2020 with 2026 (draft) in a separate copy. |
| `moeb31/extra/undo-comparison/report.json` | The result after replacing the longer value with the original text. |
| `summary.json` | The raw field checks, edit and reversal hashes, layout measurements and any failures. |

The longer edit tests a previous loss of an unrelated SEQ field. A report with zero visual changes after reversal cannot prove that field survived. The suite independently reads the active binary text pieces and field descriptors before and after both saves.

## Replay the public pairs

[pairs.json](pairs.json) contains the publisher listing, direct DOC and PDF links, sizes, SHA-256 values, published page counts and requested operations. The 43 pairs contain 149 publisher pages and total 17,044,718 bytes. Use copies you are entitled to inspect. Public access does not establish redistribution rights. No publisher documents, edited binaries, fonts or page images are included in this checkout.

```sh
uv run --locked python -B -m acceptance.suite --fetch --inputs-only
uv run --offline --locked python -B -m acceptance.suite --out test-output/full
```

- `--cache DIR` changes the default `test-output/pairs`. Each file is named `<id>.doc` or `<id>.pdf`. The suite checks cached files again, refuses mismatches and never replaces an existing file. An interrupted fetch can be rerun. Completed files stay in the cache.
- If a site closes the connection, try the direct links in the manifest and save the exact files under the same names. Use `--inputs-only` to check them offline. A changed edition or an unavailable file remains an explicit failure. Do not replace hashes to make a new edition pass.
- Repeat `--case` to select a subset, for example `--case cn-land --case bweco`. Use `--case controls` for the five generated documents with no public downloads. `--render-only` measures just one render per selected pair.
- Supply `--fonts DIR` for reproducible layout. Otherwise the CLI uses its normal font discovery. Different fonts can change pagination and measured edit pages.
- The default keeps a compact `summary.json` and discards each case's working files after verification. Add `--keep` for the full PDFs, comparison reports, inspections, binaries and previews. Start with one case when disk space is limited.
- `summary.json` is updated after each case. Check `complete`, the selected IDs, the top-level failures and each case's failures before interpreting totals. A render may have status `partial` and carry warnings even when the document passes the edit checks.
- The suite returns a nonzero exit status on a failed check. Publisher agreement is reported separately. Use `--require-publisher 3pt` or `--require-publisher pixels` to require it as well.

The source fingerprint covers `doc.py`, `docloop.impl.json` and the Python, JSON and HTML files under `legacydoc/`. The summary also records the manifest digest, platform, Python, dependency versions, per-case font set IDs and warning codes.

### Reproduce the development font set

[fonts.json](fonts.json) identifies all 42 files by filename, SHA-256 and Ubuntu font package version. If you have those fonts, supply their root directories or unpacked package directories to the local collector. It takes only matching files and needs no system installation. The following example assumes your files are under `font-sources`.

```sh
uv run --offline --locked python -B -m acceptance.fontset font-sources --out test-output/fonts
uv run --offline --locked python -B doc.py fontset test-output/fonts
uv run --offline --locked python -B -m acceptance.suite --fonts test-output/fonts --out test-output/pinned
```

### Coverage

| Input group | Pairs | Exercises |
| --- | ---: | --- |
| `cn-*`, `hk-health`, `hk-treasury`, `tw-*` | 9 | Simplified and Traditional Chinese, bilingual tables, headers, footers, drawings, a cross-page numeric table and a flowchart |
| `bw*`, `fr-*` | 6 | German worksheets and French forms, pictures, a repeated footer and dense table grids |
| `moeb*`, `ch7-extra-*`, `mssd-*` | 14 | Court documents, hidden fields, tabs, underlines, a 41-page collection and four additional Chapter 7 forms |
| `wipo*` | 5 | Meeting documents, numbering, header fields and logos |
| `hkciif-12`, `hkedu-12`, `hkedu-13` | 3 | English forms with table cells and mixed text pieces |
| `wa-*` | 6 | Restricted forms that must render and refuse both dry-run and real edits |

The editions of `cn-pollutants` and `moebch11-14` contain wording differences. All 41 pages of the `mssd-14` PDF are images, so text extraction returns zero characters. The published PDFs for `tw-consent` and `tw-flow` have 295 of 303 and 342 of 349 implausibly wide character boxes, respectively. Every pair stays in the totals. The diagnostics flag these boxes and include them in the position measurements.

## What a full run checks

1. **Rendering.** The unedited DOC is rendered in a fresh CLI process. A second process renders the original independently during `edit`, or via another `render` on a restricted form. Both the PDF bytes and the painted pages must match.
2. **Saving and reopening.** Each of the 37 editable documents receives one fixed-width replacement. The verifier independently resolves the literal occurrence or table cell in the initial inspection, checks every reopened paragraph and replays the evidence ranges in both directions. Extra structure or formatting changes fail. A separate pypdf extraction checks the expected printed change on exactly the requested one-based pages after NFKC normalization and whitespace removal. The positive pixel regions must identify the same pages. JSON page indexes are zero-based.
3. **Independent invocation.** The two binaries are copied to a fresh directory as `alpha.doc` and `beta.doc`. Another CLI process receives only those two documents for `compare`. The two inspections, two PDFs, content report and visual report must match all six files produced by `edit` byte for byte.
4. **Raw content.** [streams.py](streams.py) reads the seven logical Word stories and trailing guard directly from the OLE streams, independently of the implementation's document model. It checks field marker positions against their field tables and preserves the descriptors. A replacement must explain the entire raw text difference, including hidden content. This narrow check covers the encodings and operation types in these examples.
5. **Reversal.** A separate `apply` at the resolved paragraph address must restore the downloaded bytes after each fixed-width replacement. The six restricted forms must return `unsupported_feature` and exit 3 without publishing an edited DOC.
6. **Larger changes.** Ten additional jobs start from fresh originals. They include seven length-changing replacements, one paragraph insertion, one format change and one combined text, character and paragraph change. Each job reopens the saved binary for comparison, checks the entire raw text and field records, verifies the requested differences and requires a visible change. All seven length-changing replacements also run an inverse. The restored text, fields, comparison and PDF must agree with the original. A rewritten compound file can have different bytes.

A typed replacement inherits its first character's formatting. The label in `tw-coast` originally ends in a character with zero extra spacing. The preceding characters use 0.75 pt. Replacing the mixed run and typing the original text back must leave exactly the predicted spacing difference. The suite then applies a separate `char.set` at the original range and checks the full inverse. A uniform selection needs only the text inverse.

[controls.py](controls.py) uses [generated DOC fixtures](../tests/fixtures.py). A pending insertion and an accepted value look the same in final view. Both comparison modes must expose the pending mark. Original view must exclude the insertion and an attempted edit must be refused. A changed text-box label must appear at its text-box path and on the printed page. A body edit and an unchanged pair provide positive and negative controls.

## Additional rewrites

Exercise the full rewrite paths even when the fixed-width operation can use a direct patch. The [rewrite audit](rewrites.py) uses the same hashed DOCs and a local font directory. It never downloads anything. Run it after populating the cache above.

```sh
uv run --offline --locked python -B -m acceptance.rewrites --cache test-output/pairs --fonts test-output/fonts --out test-output/rewrites
```

Each trial starts from the original DOC. The verifier resolves the target from a fresh inspection. The six restricted forms must reject all three operations in both dry and actual runs. For the editable documents it checks the following.

| Independent trial | Required evidence |
| --- | --- |
| Append ` (v2)` to the requested replacement | Only the intended paragraph changes. A fresh comparison must show a pixel change. An inverse must restore the raw stories, fields, full format inspection and PDF bytes. |
| Set color `A34787` and a single underline | The whole reopened inspection must equal a prediction that splits and rejoins only the targeted character runs. All text and field records must survive. |
| Set right alignment and 7.5 pt space after | Only the targeted paragraph's effective properties may change. The report must describe exactly the properties that changed, including when the paragraph was already right aligned. |

The two formatting checks use `compare --content-only`. They measure the saved properties. They make no claim about the printed result in other applications. The growth run reports one-based changed pages. Longer text can reflow, so these pages can differ from those expected for a fixed-width change. Add `--case moeb31 --keep` to retain the individual requests, binaries, inspections and PDFs for one document. The summary records each failure separately.

## Read the visual evidence

The publisher measurements cover the entire document with no registration or rescaling. In a retained case directory, `positions.json` contains per-page PDFium character counts, alignment and coordinates summarized as distances. `ink.json` counts dark pixels in both directions. `publisher-visual.json` contains the full raster comparison at the chosen DPI, 144 by default, with zero channel tolerance. Its pixel ratio compares luminance. The visual regions also detect RGB changes between colors of equal luminance.

The 3 pt check requires all of the following.

- Equal page counts and page dimensions within 0.5 pt.
- The same normalized alphanumeric character counts, including Han characters. Every character center must pair one to one with the same character on the same page within 3 pt Euclidean distance.
- Every foreground pixel of either PDF must have foreground on the other page within 3 pt along both axes. Foreground means grayscale below 192 at 144 dpi, independently of `--dpi`.

Three points is about 1.06 mm. Reading order affects the pagewise text similarity. Nearby marks in dense content can inflate ink coverage. Scans, nonstandard glyph maps, clipping, unembedded fonts and extraction order can distort the measurements. Review the side-by-side pages as well.

## Check another edition

For a local pair outside the pinned set, use the single-pair command. It keeps the detailed evidence. Add `--ops edit.json --expected-pages 2` to test one visible replacement on page 2. The operation file must contain a JSON array with one literal replacement, one cell replacement or one boolean bold or italic toggle. Include `expect.text`. Format toggles require expected pages.

```sh
uv run --offline --locked python -B -m acceptance.verify original.doc published.pdf --out test-output/other
```
