# Public DOC checks · 27 December 2026

Each of the [43 DOCs](pairs.json) rendered twice with identical PDF bytes and pixels. Against the publishers’ PDFs, **20 of 43** met the [3 pt check](README.md#read-the-visual-evidence). **None matched pixel for pixel.** This development run used no Word oracle or official DocLoop evaluation.

The [18 public forms used during review](POST-FREEZE.md) yielded no full 3 pt matches. Results on these development files do not establish general accuracy. The [additional 20 development forms](ADDITIONAL.md), [new public check](REVIEW.md#new-public-pairs) and [packaged measurements](PORTABILITY.md) are reported separately.

## Published editions

| Agreement with publisher | Documents |
| --- | ---: |
| Same page count (149 pages in each set) | 43/43 |
| Same count of each normalized alphanumeric character | 36/43 |
| Same normalized alphanumeric text in extraction order on every page | 27/43 |
| All measured character centers and foreground marks within 3 pt, with equal page counts and sizes within 0.5 pt | 20/43 |
| Identical raster at 144 dpi | 0/43 |

The 3 pt tolerance allows small shifts and differences in glyph shape. The median match rate for character centers within 3 pt was 99.35%. The median fraction of pixels with different luminance was 7.09%, including blank backgrounds. Each document counted once.

Text can agree closely while positions differ. In `mssd-12`, text similarity was 98.05% and only 2.38% of centers matched within 3 pt. The 41-page `mssd-14` publisher PDF consists of images and yielded no text.

**All 43 original renders returned `partial` with font substitutions.** The pinned set fixes the fonts available to this renderer. Publisher fonts, export tools and editions can differ. Four DOCs also triggered revision warnings.

The renderer flagged 21 lines for possible clipping on page 1. Fixed-height cells accounted for 1 line in `fr-cm` and 19 in `fr-tally`. A text box in `wa-41` accounted for the other line. The French edits left those counts unchanged. Only 56.39% of centers in `fr-tally` matched within 3 pt of its published Writer export.

## Editing and reopening

- **37/37** fixed-width replacements changed the intended text and printed pages. Comparing renamed binaries reproduced both inspections, both reports and both PDFs byte for byte. Every inverse restored the original DOC bytes.
- **6/6** restricted forms refused both dry-run and write attempts without saving a document.
- **10/10** additional edits passed the [story and field audit](streams.py) and showed the expected changes after reopening. The longer `moeb31` edit preserved a hidden SEQ field. Reversing the seven length-changing edits restored the original inspections and PDF bytes. The rewritten DOCs differed at the byte level. In `tw-coast`, restoring the text left 0.75 pt of extra spacing on the last character. A separate `char.set` restored 0 pt.
- The five generated DOCs passed their controls. Comparison detected a pending insertion despite identical final pages. A changed drawing label appeared in both the text and pixel reports.

### Two formatting fixes

- In `hkedu-12`, an earlier reversal restored the exact bytes but failed a formatting check. Inspection treated a redundant script hint on one ASCII digit as formatting. It now reports the [effective formatting](../tests/test_properties.py), and the unchanged check passed.
- In `moeb22`, the request was to insert one paragraph after a bold heading. An earlier save also made the heading’s paragraph mark bold. [Tests now reject that unrequested change](../tests/test_edits.py). Reopening and comparing found only the insertion. A separate check found unchanged stored character properties and effective formatting on all 1,248 original paragraph endings across the ten additional edits.

## Reproduce

These measurements cover runtime `9806e82` on Linux x86-64 with Python 3.12.16. See [packaged checks](PORTABILITY.md) for the separate executable replay. Windows and macOS execution remain untested. Put the [42 listed fonts](fonts.json) or unpacked packages under `font-sources`. Other fonts can change pagination.

```sh
uv sync --locked
uv run --locked python -B -m acceptance.suite --fetch --inputs-only
uv run --offline --locked python -B -m acceptance.fontset font-sources --out test-output/fonts
uv run --offline --locked python -B -m acceptance.suite --cache test-output/pairs --fonts test-output/fonts --out test-output/full
```

The review replay at `9806e82` reproduced all 43 native PDF hashes, all 37 standalone comparisons, edits and reversals, and all 10 extra jobs. All 86 cached files passed size and hash checks. In the original run fresh downloads matched 84 of them. Requests for `cn-land.pdf` and `cn-tax.pdf` timed out on this host. A later retry encountered a TLS timeout and a dropped connection respectively. When an issuer is unreachable, [supply the pinned copies](README.md#replay-the-public-pairs) before running offline.

See `test-output/full/summary.json` for each measurement. The [additional rewrites](README.md#additional-rewrites) run separately. See [reopened files](REOPEN.md) for all 148 independent writes and external reader observations.

| Input | SHA-256 |
| --- | --- |
| Runtime | `8a6c347f9f1b63eb19bf8b133097d4921a53853d9c7cd2d0dbd08d6855a2b052` |
| Pair manifest | `d1375052daa8e43df2fa0ff2c34eab3b2cb5b983f561d20e13d574fd952b4300` |
| Font set | `f5e39e4a5f3033a5ba4a28ee1f0f9e9c4120f832cccccdb186ec6f1823937514` |
