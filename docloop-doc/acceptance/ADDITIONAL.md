# Additional public DOC and PDF pairs

This optional development check inspects and renders 20 more public forms and standard documents. The selection was fixed before the first candidate run. Subsequent runs use known development examples. No official DocLoop evaluation or Word oracle was involved.

## Replay the selection

Run from the source checkout after `uv sync --locked`. [additional.json](additional.json) lists each issuer, public listing page, language, DOC and PDF URLs, file sizes, SHA-256 digests and published page count. Put the exact downloads in the cache as `<id>.doc` and `<id>.pdf`. Supply a fresh output directory. The [font instructions](README.md#reproduce-the-development-font-set) explain how to assemble the original 42-file font set locally.

```sh
uv run --offline --locked python -B -m acceptance.additional --cache test-output/additional-pairs --fonts test-output/fonts --out test-output/additional-run
```

Omit `--fonts` to use normal CLI font discovery. To request missing public files, explicitly append `--fetch`. Only this flag enables the runner's HTTPS downloads. The runner verifies sizes and digests even on cache hits. It refuses changed files and symlinked attachments. A missing or changed edition remains a reported failure. Keep the downloads and any document artifacts local. Public access does not confer redistribution rights.

**Expect exit 1 with the original inputs.** One publisher PDF is encrypted. Its comparison fails under the ordinary PDF restrictions. The runner still checks both DOC operations, records the failure and proceeds through the entire selection. A failed input, operation or consistency check also returns 1. Measured layout differences are advisory.

In the output directory, open `summary.json` and check `complete`, `selected`, top-level `failures` and every case's `failures`. The report updates after each case. Temporary files are discarded. A completed report can include failures. `publisher_pages` counts all declared reference pages, and `unmeasured` counts pairs with no successful publisher comparison. Inspection and rendering use separate processes and private DOC copies. The publisher PDF goes only to the verifier. Each render records its status, warnings, font set and PDF hash.

The [same diagnostics](README.md#read-the-visual-evidence) measure character positions in PDF points and compare ink and pixels at 144 dpi across every page. The 3 pt criterion requires matching page counts, page sizes within 0.5 pt, equal normalized alphanumeric character counts, every character center matched on its own page and complete two-way foreground coverage. Raster equality is reported separately. A matching text histogram can hide wrong reading order, missing rules and displaced text.

## How the sample was fixed

1. Before retrieving documents, an independent collector recorded 39 pairs in a fixed order from 10 publishers. Each listing linked both formats for one named item. The collector took no candidate output into account.
2. It required successful HTTPS downloads of at most 1,000,000 bytes each, a Word 97–2003 compound file with a valid WordDocument signature, version family and selected table stream, and a PDF with a readable page tree. It rejected encrypted DOCs and byte duplicates of earlier inclusions or the [43 existing public pairs](pairs.json).
3. For the original screen only, Apache POI HWPF 4.0.1 extracted DOC text with field instructions suppressed. PDFium extracted publisher text. Each string underwent Unicode NFKC normalization and case folding, retaining alphanumerics. Each side needed at least 100 characters. Multiset Dice similarity had to reach 0.985 for single characters and 0.935 for overlapping trigrams. Dice is twice the sum of the smaller count for each item divided by the sum of both totals. Replaying the fixed files requires neither Java nor POI.
4. The first 20 eligible pairs were frozen at 08:23:22 UTC on 2026-12-27. Of 37 attempted pairs, four DOC links supplied RTF and 13 failed the text checks, including one with no searchable PDF text. Two reserve pairs remained unfetched. The `position` field gives the original order.

The inputs total 3,324,892 bytes and 55 PDF pages from eight publishers. Twelve documents are English, six Traditional Chinese, one Simplified Chinese and one Japanese. The [New South Wales forms](https://ucprforms.nsw.gov.au/) account for 10 documents and 41 pages. This convenience sample favors text-rich, similarly worded forms. Other PDF producers, font substitutions and differences between editions can affect the measurements.

The following digests identify the original development records, which are stored outside the checkout. Each replay records the SHA-256 of the compact manifest and fingerprints the current source tree. It runs the checkout’s `doc.py`.

| Record | SHA-256 |
| --- | --- |
| Ordered links and selection criteria | `572f3ed3597ef151aece22af3b30c33680a9e740bc3aad9b9274578b97738f4a` |
| Frozen selection with exclusions | `b90fa6c65d14ee4152122cfdbb754545f37be92ff37aee9fd23e7fef5fa18716` |
| First candidate executable | `d4b0ebccb2a43818dc694c502f5f52228c5a6dbdbbfdf7eae0b6ea7fde3ba63c` |
| First run report | `bd556b8f3a411315f2a26893265b223fa4a223b8248df857559b814eade8f09a` |

## First development run

The first candidate used the [recorded font set](fonts.json). Every successful render reported font substitutions. These historical observations have no role in selection or replay checks. Every row retains the full 20-pair denominator.

| Observation | Pairs |
| --- | ---: |
| Inspection succeeded | 19/20 |
| Rendered a PDF, all with partial status | 19/20 |
| Completed publisher comparison | 18/20 |
| Equal page counts | 17/20 |
| Equal normalized alphanumeric character multisets | 16/20 |
| Equal normalized text in extraction order on every page | 6/20 |
| Full 3 pt criterion | 1/20 |
| Identical rendered pixels | 0/20 |

Both DOC operations rejected `au-150` with an invalid list bullet. The [Ontario form](https://ontariocourtforms.on.ca/en/rules-of-civil-procedure-forms/) `ca-51b-en` rendered but the encrypted reference prevented comparison. The candidate rendered three pages for the two-page `hk-dcs` reference. Only `au-67` met the full 3 pt criterion.

Across the 18 measured pairs, 14,907 character centers matched within 3 pt out of 29,820 possible matches, using each page's larger character count. Within 3 pt, 75.66% of publisher ink had a nearby candidate mark and 75.46% of candidate ink had a nearby publisher mark. These pooled measures cover 44 publisher pages and 45 candidate pages. Dense text can put unrelated marks near each other.

## Development replay after review

The [same engine as the main run](RESULTS.md#reproduce) read and rendered all 20 DOCs. All 20 renders were `partial` with substitutions. `tw-ntbna` also reported missing glyphs. The runner returned **1** because `ca-51b-en` still has an encrypted publisher PDF. Its DOC rendered. All other pairs completed.

| Observation | Pairs |
| --- | ---: |
| Inspection and rendering succeeded | 20/20 |
| Completed publisher comparison | 19/20 |
| Equal page counts | 19/20 |
| Equal normalized alphanumeric character multisets | 18/20 |
| Same normalized text in extraction order on every page | 9/20 |
| Full 3 pt criterion | 5/20 |
| Identical rendered pixels | 0/20 |

The five 3 pt results were `au-78`, `au-67`, `au-1`, `au-43` and `au-138`. The 19 measured pairs contained 54 pages on each side. There were 31,558 character center matches out of 35,758 possible matches within 3 pt. Coverage at this radius was 93.54% of publisher ink and 93.41% of candidate ink. In `tw-gueiren`, the alphanumeric counts matched exactly, the page dimensions differed by up to 50 pt and **0 of 683** character centers matched within 3 pt.

Replaying this group at `9806e82` reproduced the `f634506` summary apart from the runtime digest. The [18 forms used during review](POST-FREEZE.md) and [20 newly selected forms](REVIEW.md#new-public-pairs) have separate denominators.

### Editing observations

A separate local audit used the DOCs alone. It selected a leading and an interior range independently on each original and tried three edits per range. Each writable source received two fixed-size replacements, two growing replacements and two bold toggles, starting from the original each time. Nineteen sources allowed all six operations. The editor declined the six requests on `jp-progress` because the file recommends read-only access. This policy also applies when no write password is set. At the original `661ef3c` runtime freeze, replaying the 114 accepted operations and their 114 inverse requests reproduced the previous DOC outputs byte for byte. These developer measurements are separate from the publisher replay command.

- Outside each selection, the checked character formatting, piece modifiers and paragraph marks matched the source. Reversing the 76 text edits restored the selected formatting records as well. All 38 bold inverses left explicit bold settings, covering 146 UTF-16 units. A later style change can therefore behave differently.
- Apache POI HWPF's default read agreed on the checked properties throughout 110 of 114 forward saves and 110 of 114 inverses. In the other four jobs a nonprinting footer guard in `hk-dcs` read as 10 pt before and 12 pt afterwards. Its stored records matched exactly. Preserving the original bin tables in POI gave 12 pt in both files. Word was not tested.
- All 28 Chinese-to-ASCII text trials showed exactly one localized change in each direction. Comparing originals against reversals yielded 28 empty change lists. The strict local driver exited **1** because 14 growing edits left different binary bytes after reversal. Each of those comparisons returned `partial` with `x-docloop-doc.unmodeled_difference`. The fixed-size reversals restored the original bytes.
