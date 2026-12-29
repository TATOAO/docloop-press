# Desktop Word measurements

**Word for Microsoft 365 on Windows ARM64 exported the generated DOCX controls. Binary DOC import remains unverified.** On 27 December 2026 the installed [word-win 0.1.0 input check](https://github.com/TATOAO/docloop-spec/blob/a3a3868cdf5d7da03ac16324f70209e757807707/impls/word-win/word_win/cli.py#L67) rejected a self-authored Word 97–2003 binary before Word opened it. The request returned `invalid_input` and exit 2. The worker's completed count stayed at 1001, then advanced on a one-page DOCX. No binary import or save compatibility claim follows from these controls.

Build `16.0.20625.20174` exported 36 distinct inputs (158 pages) and three repeats for 170 pages in total. Each run used `word-win run --request request.json --out out` to export a PDF of the final revision view without comments. The three repeats matched in normalized PDF bytes and page pixels at 144 dpi. No official evaluation was run.

## Color and line height

In a right-aligned cell, changing the color of just the trailing spaces used to move two lines up by 3.8 pt. The renderer grouped the label and spaces together for drawing when their colors matched. A full-width space could then bring a taller substitute face into the line height. Giving the spaces their own color separated the runs and removed that height.

The renderer now excludes five kinds of padding from line metrics, both inside a run and when a color or underline splits it. Their advances and underlines remain. The full font box still paints the background.

| Change to `K095` followed by U+3000 and U+0020 | Native DOC at `54bfcde` | Revised native DOC | Word DOCX |
| --- | ---: | ---: | ---: |
| Explicit black on label | 9,088 | 0 | 0 |
| Blue on spaces only | 9,088 | 0 | 0 |
| Blue on label only | 9,115 | 602 | 416 |
| Blue on both | 602 | 602 | 416 |
| Bold label | 9,187 | 664 | 582 |

Each value counts changed RGB pixels **against the same renderer's unedited output** at 144 dpi. All five edits now preserve the 3,420 visible character origins in this example. The self-authored DOC requests Liberation Mono and Noto Serif CJK JP. The corresponding DOCX requests Courier New and MS Mincho. The native page count changed from six to five. Of 135 labeled lines, 98 previously shared a page number with their Word counterparts. Now all 135 do, with a maximum vertical discrepancy of 0.53 pt. The horizontal origins did not change.

To isolate height, place a single-spaced `AB` paragraph between two 12 pt Courier New marker paragraphs in one cell. Disable grid snapping and paragraph spacing. Insert a space before, between or after the letters in a separate run. Request MS Mincho or Microsoft YaHei for East Asian text. In 26 empty or space controls the marker baselines were 27.12–27.24 pt apart, including 24 pt spaces and an underlined interior space. Six controls with a visible 日 measured 29.28–54.84 pt. The normalized four-page PDF has SHA-256 `a311e5049a2395721f2720ea3193d55d443e0e74ae0647a6d02ed32a22bd55a8`.

## Which spaces set the height

In the same setup, compare all 17 Unicode space separators in four contexts. Put a 24 pt character between the two letters or alone in a paragraph with a 12 pt paragraph mark. Repeat both cases outside the table. Use one unbroken run for the separator and preserve XML whitespace. There were 68 measurements and 12 controls with no separator, X or 日. The normalized eight-page PDF has SHA-256 `b8f12df580a58ecd53ea2abadeae9487811105198d9f428f64fb978145515650`.

| Character | Gap between marker baselines across the four contexts |
| --- | ---: |
| No separator | 27.26 pt |
| U+0020, U+2002, U+2003, U+2005 and U+3000 | 27.12–27.24 pt |
| Other 12 separators, including U+00A0, U+2009 and U+202F | 40.80–45.60 pt |
| X and 日 | 40.80 and 44.76 pt |

**Paragraph marks and form fields.** A 48-case follow-up compared body paragraphs and both earlier and final paragraphs in cells. With the mark at 12 pt, five 24 pt en spaces gave a 27.27 pt gap. The same cached characters in a `FORMTEXT` field gave 40.80 pt. Exchanging the mark and text sizes gave 40.80 and 27.24 pt, respectively. A separate 48-case check varied the field start, instruction, separator, result and end. Only increasing the cached result to 24 pt increased the gap, whether the field stood alone, between letters or at the end. These measurements motivate the exception for form placeholders.

The offline regressions exercise generated binary paragraphs, substitute fonts, color boundaries, blank lines, separator classes, field results and underlines.

```sh
uv run --locked python -B -m unittest -v tests.test_fonts tests.test_lines tests.test_canvas
```

## What remains unresolved

- **Horizontal placement.** In reduced copies of the [Japanese cell layouts](REVIEW.md#right-aligned-table-cells), Word placed 番 after FAX, 性 and 電 at 545.14, 536.14 and 461.62 pt. The historical PDFs place them at 374.11, 491.14 and 340.63 pt. Across seven configurations and 336 nonempty tails the largest displacement from an empty suffix was 0.12 pt. Inserting a visible 日 after the original spaces gave shifts of 171.03, 45.00 and 120.99 pt against the same labels plus 日. In a separate matrix, 80 of 135 labels shifted by more than 0.05 pt in the native DOC, zero in Word's DOCX. The rule for binary cell endings still relies on publisher evidence.
- **Grid spacing.** With an exact 25 pt line height, 144 measured intervals in three generated documents ranged from 24.96 to 25.11 pt, including under an 18 pt grid. Automatic spacing responded to the grid. Word used Microsoft YaHei for the requested 標楷體. The [Qianzhen original](REVIEW.md#interpreting-the-original-18-comparisons) still needs a direct check.

## Public replay

Against `54bfcde` with the same [42 fonts](README.md#reproduce-the-development-font-set), 87 of 101 public inputs gave byte-identical PDFs and four retained their previous refusals. Across the ten changed PDFs, all 22,122 measured nonblank characters kept their order, page and horizontal position. Of these, 5,100 moved vertically by at most 2.60 pt. The [comparison](README.md) uses the same publisher attachments throughout. All four groups now serve as regression data.

| Input | Nonblank origins moved | 95th percentile of matched alphanumeric center distance in pt, before → after |
| --- | ---: | ---: |
| `cn-pollutants` | 20 | 4.552 → 4.552 |
| `tw-coast` | 44 | 4.219 → 4.219 |
| `fr-tally` | 1,844 | 5.596 → 7.895 |
| `wa-15` | 13 | 1.722 → 1.555 |
| `wa-41` | 294 | 0.911 → 0.361 |
| `wa-49` | 23 | 1.319 → 1.220 |
| `tw-agent` | 0 | 8.647 → 8.647 |
| `us-ut-costs` | 0 | 32.131 → 32.131 |
| `us-ok-fees` | 2,857 | 2.339 → 0.571 |
| `tw-hwai-registration` | 5 | 11.794 → 11.794 |

**A trade-off in the measurements.** The `fr-tally` publication from LibreOffice 24.2 is closer to the earlier renderer. The changed row contains two 9 pt Times New Roman spaces before an 11 pt cell mark. In the corresponding Word DOCX control, the 26.28 pt gap matched the empty 11 pt mark. An empty 9 pt mark gave 24.00 pt. The 2.28 pt difference is consistent with the 2.30 pt shift in the revised renderer. Direct binary import remains an open check. In `us-ok-fees` the spacing change moved text closer to the publication from Acrobat PDFMaker for Word.
