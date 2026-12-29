# docloop-press

Open-source Word document editors and renderers for people and agents.

## Choose an implementation

Press is pre-alpha. Each directory has its own command, dependencies, tests and implementation manifest. Start in the directory for your input format.

| Input | Implementation | What you can do |
|---|---|---|
| Word 97–2003 binary `.doc` | [docloop-doc](docloop-doc/README.md) | Inspect and edit a copy, render PDF or PNG pages and compare the changes offline. |
| WordprocessingML `.docx` | [press-py](press-py/README.md) | Render paragraphs to PDF with an explicit font set. |

To try the binary editor and renderer on generated documents and fonts, run these commands from the repository root with [uv](https://docs.astral.sh/uv/). On [Windows ARM64](docloop-doc/acceptance/PORTABILITY.md#windows-arm64), select x64 Python 3.12 during setup.

```sh
cd docloop-doc
uv sync --locked
uv run --offline --locked python -B -m unittest -v tests.test_workflow
```

For a real file, follow [Review a change](docloop-doc/README.md#review-a-change). Keep your original and check the resulting pages. The [binary DOC measurements](docloop-doc/acceptance/README.md) use publisher PDFs and are advisory. The shared renderer and editor specifications describe DOCX.

## How Press fits into DocLoop

[DocLoop](https://github.com/TATOAO/docloop-spec) develops document processing tools and measures layout against Microsoft Word.

| Repository | Role |
|---|---|
| [docloop-spec](https://github.com/TATOAO/docloop-spec) | Interface specification, Word reference implementation, conformance suite |
| [docloop-press](https://github.com/TATOAO/docloop-press) | Document editors and renderers |
| [docloop-loupe](https://github.com/TATOAO/docloop-loupe) | Comparator: page-by-page and content differences, down to the character |
| [docloop-ratchet](https://github.com/TATOAO/docloop-ratchet) | Iteration loop: improves implementations against Word, one gated change at a time |

Every implementation talks to the others only through the interfaces defined in [docloop-spec](https://github.com/TATOAO/docloop-spec). Several competing approaches may live here side by side, each with its own implementation ID.

## License

Apache License 2.0. See [LICENSE](LICENSE).

If you redistribute this software or a work derived from it, including in a commercial product, Apache-2.0 section 4(d) requires you to include the attribution in [NOTICE](NOTICE) in your documentation or wherever your third-party notices appear. If you use it in research or a publication, please cite it using [CITATION.cff](CITATION.cff).
