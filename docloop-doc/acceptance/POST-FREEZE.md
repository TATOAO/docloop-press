# Development replay of the 18 public forms used during review

**All 18 are now development files.** Two Japanese forms informed the [right-alignment fix](REVIEW.md#right-aligned-table-cells). The command retains its original `--post-freeze` name for reproducibility. See [new public pairs](REVIEW.md#new-public-pairs) for the independent check of the revised runtime.

**None of the 18 documents met the full 3 pt criterion.** Fifteen had the same page count as the publisher, one gained a page and two could not be compared. The [diagnostic checks](REVIEW.md#interpreting-the-original-18-comparisons) distinguish different editions, font substitution, line spacing and drawing omissions.

This is a separate advisory check on public downloads. It uses no official DocLoop inputs, Microsoft Word or registered judge. The renderer receives a DOC, with no access to its publisher PDF through the job.

## Reproduce

Use the [same 42 fonts](README.md#reproduce-the-development-font-set) and a new output directory. Copy the 36 files listed in [post-freeze.json](post-freeze.json) into the cache as `<id>.doc` and `<id>.pdf`. To download missing copies, omit `--offline` and append `--fetch`. Public URLs can change. Every file must match both size and SHA-256. No document or font is distributed here.

```sh
uv sync --locked
uv run --offline --locked python -B -m acceptance.additional --post-freeze --cache test-output/post-freeze-pairs --fonts test-output/fonts --out test-output/post-freeze
```

**Exit 1** is the observed result. Open `summary.json` and check `complete`, `failures`, `totals` and each entry in `cases`. Both failures are retained. Measured layout differences are advisory. All 17 renders were `partial` with font substitutions.

| Check | Count across all 18 |
| --- | ---: |
| Inspected and rendered | 17 |
| Compared against the publisher | 16 |
| Same page count | 15 |
| Same normalized alphanumeric character counts | 14 |
| Identical normalized text in extraction order on each page | 10 |
| [Full 3 pt criterion](README.md#read-the-visual-evidence) | 0 |
| Identical raster at 144 dpi | 0 |

At `9806e82` the 16 comparable pairs had 24 publisher pages and 25 candidate pages. Within 3 pt, 13,797 of 24,216 character centers matched. Coverage was 85.59% of publisher ink and 85.99% of candidate ink. The median document had 54.50% of centers matched and 10.46% of pixels different. Background pixels count in the pixel denominator.

Before the fix, 13,793 centers matched and coverage was 85.56% and 85.95% respectively. Only `jp-tamura-incident` and `jp-shirataka-license` changed. Correcting a horizontal origin can still leave a character more than 3 pt from its published position vertically.

- `us-in-action` failed inspection and rendering with `invalid_input` because the reader rejects overlapping Word text pieces. The independent reader extracted text during selection. A raw check found that the last body mark and the trailing mark after the text-box story both refer to one carriage-return byte at offset 8,284 of the WordDocument stream.
- `hk-dh-appeal` rendered five pages with missing glyphs. The publisher PDF is encrypted. PDFium could read the page count, but the locked PDF inspector raised `DependencyError` during input validation. No password, alternative PDF or extra backend was used.
- `us-ok-mailing` produced two pages for a one-page reference.
- `us-de-service` had all 846 centers within tolerance and a drawing warning. Only 92.79% of publisher ink was within tolerance. The joint test catches omissions that a glyph-only check misses.
- `tw-qianzhen-authorization` had identical normalized text in extraction order and zero of 438 centers within tolerance.

## Original selection history

All times are UTC on 27 December 2026. The records are local, with no external timestamp authority.

1. Discovery started after the `e1315f2` runtime freeze at 09:51:09. At 10:00:44, `661ef3c` fixed a paragraph-mark save problem observed on the **existing** development documents. Both snapshots predate retrieval of these new documents.
2. At 10:05:23 a separate collector recorded 60 ordered pairs of links for the same named form or template on 16 issuers’ public pages. Earlier publisher index hosts and 160 previously screened attachment digests were excluded. The first 18 eligible pairs qualified, with a cap of four per issuer and per index host.
3. Retrieval began at 10:05:38. Each attachment required a successful HTTPS response of at most 1,000,000 bytes. A DOC needed a Word 97–2003 compound file, an unencrypted text stream and a successful Apache POI HWPF read. A PDF needed a readable page tree using PDFium's default open. Encrypted references that met this condition remained eligible.
4. The collector applied the [same text screen](ADDITIONAL.md#how-the-sample-was-fixed) before running the candidate. The minimum length was 100 normalized alphanumerics per side, with multiset Dice at least 0.985 for characters and 0.935 for overlapping trigrams. One pair was outside the file formats and two failed text thresholds. The 39 remaining reserve links were never retrieved.
5. The selection closed at 10:08:14 with 14 issuers across 13 index hosts, 10 English, five Traditional Chinese and three Japanese documents. The 36 attachments total 4,396,983 bytes and 30 publisher pages. The screen favors searchable, similarly worded editions. It does not guarantee the same formatting, fonts or content.

Both initial runs stopped at the encrypted PDF after 11 completed pairs. The runner now records a missing PDF dependency as a failed comparison and continues. The replay kept both frozen runtimes, every input, all thresholds and all previous observations unchanged. Every one of the 11 earlier results matched on each rerun. The two original reports differed only in the runtime fingerprint. The later [PR review](REVIEW.md) used this collection to diagnose two issues, ending its independence from development.

| Record | SHA-256 |
| --- | --- |
| Preregistered links and criteria | `baea0c88e8e4a98a30ef59590cec195fd16527058bb6f5206a9e42137cd5c2f6` |
| Full selection and exclusions | `d949957cb1ca863ff94e9b5157a924297c0f8fadccb02a37d5fd77a8c134f715` |
| Compact replay manifest | `a238f087325fec2cd5ac9f7cd291891945f2d19de3521869d151cc5cadbd1e70` |
| First runtime, `e1315f2` | `86a3f0e7e9b8056bef984840c9cdfede6b1db1cb604c27e3423c1a84777531ea` |
| Second runtime, `661ef3c` | `6277c9e5571213ae0d34b65f73c531faf137e6403a5953dd8ba3c0c13c08c5fa` |
| Development replay, `9806e82` | `8a6c347f9f1b63eb19bf8b133097d4921a53853d9c7cd2d0dbd08d6855a2b052` |

## Separate edit check

A local developer check used the [earlier editing rules](ADDITIONAL.md#editing-observations) on the same 18 DOCs without the PDFs. It froze two targets per readable file before attempting any writes. Each target received a fixed-size replacement, a longer replacement, a bold toggle and a control with deliberately stale expected text. Each operation started with the original file.

| Outcome | Observed |
| --- | ---: |
| Documents with both targets writable | 13/18 |
| Restricted documents | 4/18 |
| No targets because the DOC could not be inspected | 1/18 |
| Saves, across both targets | 78/102 |
| Expected refusals from restrictions | 24/102 |
| Stale controls refused | 34/34 |
| Dry runs agreeing with the actual request | 136/136 |

Every saved copy showed one localized difference, 52 text replacements and 26 character format changes. These jobs checked raw text and field positions, unrelated compound streams, Apache POI text and the reopened document model. All 78 inverses restored the modeled properties and 26 fixed-size inverses restored the original file bytes. Six saves on `us-de-service` returned `partial` with an unsupported picture warning. These observations make no claim about printed output.

The readback process stopped after 75 of the 102 records. A continuation checked the hashes of all completed work and verified the remaining 27 with the same functions. These measurements are separate from the layout replay above.

Independent POI property checks matched all 78 forward saves and 78 inverses. The physical formatting records outside the selection matched in all 156 files. The 26 inverse bold toggles left explicit bold settings on 98 UTF-16 units inside the selections. The local strict summary returned **1**. It retained the baseline open failure, missing primary and interior selections, and both unavailable target checks on `us-in-action`. All five diagnostics relate to that one input.
