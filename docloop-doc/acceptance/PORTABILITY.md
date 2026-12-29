# Installation and resource measurements

The runtime opens the binary streams directly. It requires a local executable and fonts, or Python and the [package dependencies](../pyproject.toml). Inspection, applying operations and content-only DOC comparisons work without fonts. Rendering and visual comparisons need fonts. No operation needs a desktop application, container or network service.

## What was tested

The [build instructions](../README.md#build-and-check) produce a folder for the build machine. The measurements cover one **Linux x86-64** folder built from `9806e82` with Python 3.12.16 and PyInstaller 6.22.3. The archive includes the interpreter, libraries, local schemas, license notices and a command guide. It excludes fonts and sample documents.

| Item | Bytes | MiB |
| --- | ---: | ---: |
| ZIP | 27,462,394 | 26.2 |
| Extracted regular files, excluding symbolic links | 64,460,179 | 61.5 |
| Optional [development font directory](fonts.json) | 159,568,571 | 152.2 |

The ZIP and the extracted folder are two forms of the same build. Extract the whole archive with symbolic links and executable permissions preserved. This build references glibc 2.38 symbols in the bundled C++ runtime. For older systems, build on the target baseline or install a compatible Python wheel set.

- The local archive had 139 regular files and 12 relative symbolic links. Extraction reproduced their contents and targets. All 16 workflow tests passed at build time and after extraction to a path with spaces and Chinese characters. The suite runs CLI jobs against the executable and exercises automatic discovery in process. The extracted executable also reproduced the [isolated two-font example](REVIEW.md#automatic-font-discovery) with an empty `PATH`.
- A Linux system-call trace of 265 CLI jobs from the extracted folder observed only the executable itself, including its own restart, and no `socket` or `connect` calls. The jobs used private temporary folders, an empty `PATH` and explicit local fonts for rendering. This covers the observed commands, with no claim of OS-level isolation.
- Across the four public groups, 97 generated PDFs matched the source run byte for byte. The four rejected DOCs gave the same inspection and render failures as the source runs. All 148 independently requested saves in the [main rewrite checks](REOPEN.md) matched by SHA-256. The 37 combined edits also reproduced both inspections, both PDFs and both reports. All six restricted forms refused dry runs and actual writes.
- The locked dependency wheels were available for CPython 3.12 on Windows x64 and macOS 13 on Intel and Apple silicon. **Native execution and standalone packaging on those systems remain unverified.** The locked HarfBuzz binding lacks a Windows ARM64 wheel.

## Windows ARM64

The Press import was also tested on a Windows ARM64 host with **x64 CPython 3.12.16** and the locked Windows x64 wheels. The host reported `ARM64` and the interpreter reported `win-amd64`. All 472 source tests passed, including the generated binary edit, reopen, render and comparison workflows. The test used an isolated environment and did not invoke Word. Native ARM64 Python and a standalone Windows executable remain unverified.

To repeat the source check with uv, run these commands in `docloop-doc/` using a fresh environment.

```powershell
uv sync --locked --python cpython-3.12-windows-x86_64-none
uv run --offline --locked python -B -m unittest discover -v
```

## Time and memory

Each row used three fresh CLI processes with a new home directory and empty `PATH`. The observer sampled proportional set size (PSS) with a 10 ms sleep between samples. PSS apportions shared pages among processes. The observed maximum can miss short peaks. Times include startup. The operating system cache was not flushed. Runs were local on a four-CPU Linux machine during other development checks. No performance threshold is enforced.

| Command and public input | Median wall time | Highest sampled PSS |
| --- | ---: | ---: |
| Render `moeb31`, 2 pages | 1.146 s | 54.2 MiB |
| Render `cn-land`, 5 pages | 1.455 s | 71.8 MiB |
| Render `cn-statistics`, 13 pages | 1.665 s | 70.2 MiB |
| Inspect `cn-land` with formatting | 0.495 s | 31.3 MiB |
| Apply two operations to `cn-land` | 0.585 s | 30.2 MiB |
| Apply both, render both versions and compare at 144 dpi | 3.008 s | 99.0 MiB |

Both editing commands produced identical DOCs. The comparison reported one text and one weight change. Pages 1 and 4 changed. Renders used the explicit 42-file development font set and reported substitutions. Other hardware, operating systems and font sets can yield different results. The earlier architecture review estimated additional system disk use including fonts and used a different sampling procedure. These measurements do not establish a controlled speed ratio.

## Reproduce on Linux

After [building](../README.md#build-and-check), [populating the public cache and assembling fonts](README.md#replay-the-public-pairs), use a new report filename. `psutil` runs only in the measurement process.

```sh
uvx --from psutil==7.2.2 python -B tools/footprint.py --exe dist/standalone/docloop-doc/docloop-doc --cache test-output/pairs --fonts test-output/fonts --out test-output/footprint.json --repeat 3
```

The observer checks input and output hashes, expected page counts, both edit results and changed pages. It fails if these observations differ across repetitions. The local ZIP used above had SHA-256 `dc1b0fb4508a3b64ce5255c10f6a13463762b9eaae0d3460adb420385eef45d6`. First-time dependency installation can use the network. No release binaries are published by the build script.
