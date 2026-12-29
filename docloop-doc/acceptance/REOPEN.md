# How the saved documents were checked

The 37 editable public documents in [pairs.json](pairs.json) exercise two different questions. Does reopening preserve the parts outside the edit? Does a second application display the change at the intended location? All measurements below are advisory. None use the Word reference host.

## Replay from source

Run the [main checks](README.md#replay-the-public-pairs) and [additional rewrites](README.md#additional-rewrites) at the [recorded runtime and font set](RESULTS.md#reproduce). Each operation starts with the original file. The edit path has no office export fallback.

| Request | Successful writes | Evidence |
| --- | ---: | --- |
| Same-width replacement | 37 | All 37 inverses recovered the original file bytes. A fresh comparison from just the two renamed binaries reproduced all six comparison artifacts. |
| Append ` (v2)` to the replacement | 37 | All 37 used `native_rewrite`. The changed pages matched the fixed-width expectations on these inputs, 39 pages total. All reversals restored the raw stories, fields, full format inspection and PDF bytes. None recovered the original DOC bytes. |
| Underline and color | 37 | Each `native_format` write matched the predicted character runs across the entire reopened inspection. |
| Right alignment and 7.5 pt space after | 37 | Each `native_format` write matched the predicted paragraph properties across the entire reopened inspection. |

The same six restricted documents refused each of the four requests during both preflight and actual application. The growth renders reported 37 font substitutions by document, three revision warnings and two clipping warnings. A single replacement can produce multiple diff hunks when some characters are retained.

These runs check raw field descriptors and story contents through a separate [OLE reader](streams.py). That reader shares the binary format assumptions described in its code. A second CLI process exercises the same engine. Neither check, by itself, establishes how a different application imports the document.

## Independent reader observations

A separate local exercise used an isolated installation of LibreOffice Writer 26.2.7.3 solely as an external reader. The application, automated tests and public replay commands run without it. The reader imported copies of the originals and native saves, with macros and external updates disabled. It exported its own ODT and PDF views of each side. No publisher PDF was used in this comparison.

The record covers **37 originals and 239 saved files**. The latter comprise the 148 writes above, 74 text inverses, ten [extra jobs](RESULTS.md#editing-and-reopening) and seven further text reversals. All 276 opened. Regeneration at `661ef3c` and again at `9806e82` matched all 239 recorded file hashes, warnings and save methods. The paragraph-mark fix changed one of the earlier outputs. The original and all seven outputs for that document were reopened again. The other 36 documents retained their matching earlier observations.

| Observation | Result and interpretation |
| --- | --- |
| Paragraphs and fields | The reader exported 5,050 paragraphs from the originals. Edited paragraphs matched the requested changes. All 43 raw field starts and descriptors survived, including 14 SEQ fields in ten documents. The reader exposed 39 field objects on import. The difference involved header and footer PAGE fields. Its original field lists survived the edits. |
| Same-width replacements | All 39 affected pages had changed pixels intersecting both word locations. In 28 of 37 files the entire RGB difference lay inside both sets of character boxes padded by 1.5 pt. The other nine had changes beyond those bounds. The reader placed the edit in `cn-land` on page 3. The native comparison placed it on page 4. |
| Longer replacements | Printed text and pixel comparisons identified the same changed pages for all 37. Literal extraction matched 33. Four displayed uppercase text, confirmed from the imported formatting and glyph positions. |
| Character formatting | All 37 exposed the requested color and underline, with a visible change. |
| Paragraph formatting | All 37 exposed the requested alignment and spacing. Only 36 changed visible pixels. Seven changed text pagination and two increased the page count. |
| Reversals | All 81 primary text reversals restored the reader's 144 dpi pixels. In `tw-coast` those pixels hid a spacing difference. Two supplemental inverses with explicit regular formatting moved a justified line slightly in `moeb21` and `moeb30`. |

Additional generated checks found that splitting a paragraph exactly at a section boundary can preserve the raw paragraph and section marks while this reader imports no visible blank paragraph. Inserting nonempty paragraph text there was visible. The implementation has no paragraph deletion operation.

The independent desktop and local trace files are outside the source distribution. To investigate a particular result, keep a case with `--case moeb31 --keep` on both replay commands. Open the original and saved DOC in the same reader. Compare field formulas, the selected text and its neighboring paragraphs before checking each reader's own page images. A visually identical reversal can still lose a hidden sequence field or leave explicit formatting.
