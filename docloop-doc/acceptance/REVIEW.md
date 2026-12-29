# Review fixes and a fresh public check

The review of `f634506` identified two reproducible errors. The revised renderer places the three reported labels within **0.15 pt horizontally** of the publisher and finds the installed fallback for **111 more characters** in the two-font example. The [18 forms used to diagnose these errors](POST-FREEZE.md) are now development inputs.

On [20 new pairs](#new-public-pairs), 17 documents rendered, 16 matched the published page count and **2 met the full 3 pt criterion**. None were pixel-identical. These are observations on selected public files with substitute fonts. That comparison used publisher exports. The later [desktop Word checks](WORD.md) cover generated DOCX controls and the follow-up line-height fix. No official corpus, registered judge or gate was used.

## Right-aligned table cells

Revision `6514212` counts through the last U+3000 ideographic space when right-aligning a cell's final paragraph. A suffix of ordinary spaces still hangs past the alignment edge. Automatic line wrapping and the option to suppress trailing underlines are independent.

Both native runs used the [42-file font set](README.md#reproduce-the-development-font-set). To repeat a measurement, render the [pinned DOC](post-freeze.json) with `--fonts` and read the named glyph's horizontal origin in both PDFs with PDFium's `FPDFText_GetCharOrigin`. The numbers below are points from the left page edge. The two publisher PDFs identify Word 2013 and 2010 respectively. The last column is a separate local reading in Writer 26.2.7.3.

| DOC and measured character | U+3000 count | Publisher | `f634506` | `9806e82` | Writer |
| --- | ---: | ---: | ---: | ---: | ---: |
| `jp-tamura-incident`, 番 after 電話, preceding paragraph in the same cell | 19 | 374.11 | 374.00 | 374.00 | 545.15 |
| Same cell, 番 after FAX | 19 | 374.11 | 545.00 | 374.00 | 545.15 |
| Same file, 性 in the age and sex row | 5 | 491.14 | 536.00 | 491.00 | 536.11 |
| `jp-shirataka-license`, 電 in the row for the office address | 11 | 340.63 | 461.50 | 340.50 | 461.65 |

Of 1,014 nonblank characters on those two forms, 17 moved horizontally by the respective padding widths of 171, 45 and 121 pt. The other 997 stayed in place. No vertical position, font or size changed. The other 78 readable development DOCs produced byte-identical PDFs with the fixed font directory. One additional DOC was refused by both versions.

**Mixed spaces.** A separate check used 135 generated paragraphs covering body text, earlier and final cell paragraphs, paragraph ends, manual breaks and automatic wraps. In the last cell paragraph at 12 pt, `U+3000 U+0020` moved the label left by 12 pt. Reversing the order moved it 19.20 pt. The published `jp-shirataka-change` has an interior ASCII space between full-width blanks in a body paragraph. The relative shift is 5.52 pt in the publication and 5.50 pt here. That example supports counting interior spaces. Word has been tested on [generated DOCX equivalents](WORD.md#what-remains-unresolved). The mixed binary cell endings remain unverified. Writer trimmed both orders and also trimmed the pure U+3000 examples above.

## Automatic font discovery

Revision `9806e82` checks usable font collections against the text of the requested view. It keeps preferred and requested families and includes additional files covering characters those families lack. Alternate styles can contribute. Coverage includes list labels, case conversions, legacy symbols and generated counters. A comparison takes one snapshot for both documents, including newly inserted characters. Explicit font directories remain isolated.

The review example used an empty `PATH`, an isolated Linux home and XDG font roots containing only DejaVu Sans and a private copy of `gbsn00lp.ttf` with the family renamed to `Source Han Serif X`. All 7,574 character map entries were unchanged. The DOC `tw-qianzhen-authorization` has 191 distinct printable nonblank characters. DejaVu covered 14, the second face supplied 111 more and neither covered 66.

| Mode | Missing characters at `f634506` | Missing at `9806e82` |
| --- | ---: | ---: |
| Automatic | 177 | 66 |
| Same directory via `--fonts` | 66 | 66 |

At `9806e82` the two runs produced identical warnings, font set IDs and PDF bytes. The extracted Linux executable reproduced that result. Both modes correctly report `partial`. With this same two-font installation, 29 of 80 readable development documents previously differed between modes, four even in page count. After the fix all 80 agreed on PDF bytes and complete warnings. Only those 29 needed the second font. The unreadable DOC still failed in both modes.

A separate set of 59 local automatic/explicit comparisons agreed on uncovered code points, embedded font names, PDF bytes and PDFium rasters. The repository regressions use generated fonts and binary DOCs and need no installed fonts.

```sh
uv run --offline --locked python -B -m unittest -v tests.test_lines tests.test_fonts tests.test_workflow
```

## Interpreting the original 18 comparisons

The [same full test](README.md#read-the-visual-evidence) still gives 0/18. Diagnoses below do not change scores or exclude files. Writer was used only for independent developer checks.

| Observation | Evidence and limits |
| --- | --- |
| Different published text | In `us-ut-costs` the DOC and both native outputs show `Rev. 06/09` on two pages. The published PDF shows `Rev. 12/09` on both. In `us-hi-area` the DOC contains both ordinary and first-page footers. The publisher omits the second page's identifier, accounting for 17 extra alphanumerics in the native output. |
| Different font outlines | In `tw-qianzhen-authorization` the first slash and digits 1–7 in cell A3 have size 16 pt and advance 8 pt. The published PDF embeds DFKaiShu. The substitute in both native outputs and Writer matches the pinned ZenKai face. All eight outlines differ from the publisher's. At equal advance the slash area is 8.51 versus 16.92 pt². |
| Unresolved line spacing | The same DOC specifies an exact 25 pt line height (`sprmPDyaLine` of −500 twips) and an 18 pt section grid. Across 17 intervals of the same text, the publisher PDF from LibreOffice 7.6 spans 306 pt, both native versions and Writer 26.2.7.3 span 425 pt. The median in separate notes with the grid disabled is 14 pt in all three. [Word DOCX controls](WORD.md#what-remains-unresolved) retained the 25 pt spacing. The cause of the original discrepancy is still unknown. |
| Missing drawings | In `us-de-service` all 846 character centers match within tolerance. The renderer warns and omits seven WMF placements. All 3,775 uncovered publisher foreground pixels at 144 dpi lie inside their DOC rectangles. The figure loss is real even though the text aligns. |
| Cell alignment | The [three displacements above](#right-aligned-table-cells) changed by exactly the widths of the ignored spaces. Residual vertical differences remain. |

## New public pairs

The [fixed manifest](after-review.json) includes 20 DOC/PDF pairs, 20 issuers, 19 publisher index hosts, 5,126,663 bytes and 40 published pages. The listing languages were Japanese (6), Traditional Chinese (5), English (4), French (2), Portuguese (2) and Polish (1). Bilingual forms have one tag. Ten references are single-page forms. The screen favors short, searchable documents with similar text. It cannot establish matching editions or typical error and refusal rates.

| Check at `9806e82` | All 20 pairs |
| --- | ---: |
| Inspected and rendered | 17 |
| Compared against the published PDF | 17 |
| Same page count | 16 |
| Same normalized alphanumeric counts | 17 |
| Same normalized text in extraction order on every page | 10 |
| Full 3 pt criterion | 2 |
| Identical pixels at 144 dpi | 0 |

All 17 renders were `partial` with font substitutions. The comparable files had 32 publisher pages and 33 native pages. There were 16,499 character centers within 3 pt out of 25,042 possible matches. Two-way foreground coverage was 81.29% of publisher ink and 80.73% of candidate ink. The median per-document center match rate was 59.52%. The median fraction of pixels with different luminance was 8.74%, including the background.

- `fr-aisne-sole` and `au-children-application` met the full criterion. `jp-akita-safety` gained a page. `au-local-general` had missing glyphs. `fr-gard-approval` and `jp-kani-river` had drawing warnings.
- `hk-hkbu-teaching` had a nested Word object under `ObjectPool`. `hk-llcst-membership` had a VBA project directory. Both triggered `unsupported_feature` before reading or editing. Directory entries establish the type of container. They do not establish what any code does. The audit did not open embedded streams.
- `tw-stust-allowance` passed that screen and then failed parsing with `invalid_input` for a nonempty table row delimiter. All three failures remain in the totals. `br-ufg-course` could be read and had an editing restriction.
- Across the earlier 81 development DOCs the same directory check found no VBA project or active embedded object. Eleven empty `ObjectPool` storages were accepted, as were three in the new group. Separate editing checks on the 81 refused 11 protected files and one read-only recommendation. The three later public selections excluded encrypted DOCs before replay.

### Reproduce the new comparison

Use the [development fonts](README.md#reproduce-the-development-font-set), a new output directory and cached `<id>.doc` and `<id>.pdf` files. For missing public files, omit `--offline` and append `--fetch`. The runner checks size and SHA-256, stages each DOC separately and supplies the PDF only to the diagnostics. Documents and fonts are not distributed here.

```sh
uv sync --locked
uv run --offline --locked python -B -m acceptance.additional --after-review --cache test-output/after-review-pairs --fonts test-output/fonts --out test-output/after-review
```

A second run with `--fetch` in an empty cache reproduced all 40 file digests and the entire offline `summary.json` byte for byte. The observed **exit 1** records three failed pairs. Check `complete`, `failures`, `totals` and the individual `cases` in `summary.json`. The earlier [20](ADDITIONAL.md) and [18](POST-FREEZE.md) each have a separate replay command.

### Selection history

All times below are local records in UTC on 27 December 2026. The records have no external timestamp authority.

1. At 11:22:05 a separate collector fixed a list of 60 public pairs from 30 issuers. Only HTML listings had been requested. It excluded 108 previously encountered hosts and 202 earlier attachment response hashes. The first 20 eligible pairs in order qualified, with a cap of four per issuer and per index host.
2. The runtime was frozen at 11:25:37. The first attachment request was at 11:26:05. The collector had no candidate output. It required successful HTTPS responses up to 1,000,000 bytes each, a readable unencrypted binary Word file and a PDF with a readable page tree.
3. The [previous text screen](ADDITIONAL.md#how-the-sample-was-fixed) required at least 100 normalized alphanumerics per side and multiset Dice scores of at least 0.985 for characters and 0.935 for overlapping trigrams. Among 27 attempted pairs one request timed out, one pair returned HTML, one DOC returned HTTP 404 and four pairs failed the text thresholds. The other 33 proposals remained unfetched.
4. The selection closed at 11:29:14 before the first candidate run. The runtime stayed fixed. Future work informed by these results should use fresh files for an independent check.

| Record | SHA-256 |
| --- | --- |
| Registration | `e3a61ea68eaca635406e63063c5606c6e6dbd284d29f310239f62ec7875d86bd` |
| Runtime | `8a6c347f9f1b63eb19bf8b133097d4921a53853d9c7cd2d0dbd08d6855a2b052` |
| Full local selection record | `a803a0999705ce4905704aa580c271fb566a7e52d06d4ce885c24016d16e0534` |
| Committed manifest | `c6edc892e098c2f0acfdafe9a54f5a2f177d5ee272c2c4ca98c3ab12cf7068f6` |
