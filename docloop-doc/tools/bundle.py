"""Build a local, relocatable folder with the CLI and its native dependencies.

Run on the target OS and architecture. The folder requires no Python install.
Fonts are supplied separately by the person running the program.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import sysconfig
from importlib import metadata
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
NAME = "docloop-doc"
EXECUTABLE = NAME + ".exe" if os.name == "nt" else NAME


def _license(supplied=None):
    paths = [supplied] if supplied else [
        Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
        Path(sys.base_prefix) / "LICENSE.txt",
    ]
    for path in paths:
        if path.is_file():
            return path
    raise FileNotFoundError("Supply the license of the build interpreter with --python-license")


def _notices(folder, python_license):
    shutil.copy2(ROOT / "LICENSE", folder)
    shutil.copy2(ROOT / "NOTICE", folder)
    target = folder / "notices"
    target.mkdir()
    shutil.copy2(python_license, target / "Python.txt")
    for name in ("attrs", "fonttools", "jsonschema", "jsonschema-specifications", "olefile",
                 "pillow", "pyinstaller", "pypdf", "pypdfium2", "rapidfuzz", "referencing",
                 "rpds-py", "typing-extensions", "uharfbuzz"):
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            if name == "typing-extensions":
                continue
            raise
        for file in dist.files or ():
            if (file.parts[0].endswith(".dist-info") and len(file.parts) >= 2
                    and file.parts[1].lower().startswith(("license", "copying", "notice"))):
                dest = target / f"{name}-{dist.version}" / Path(*file.parts[1:])
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dist.locate_file(file), dest)
    if any((folder / "_internal" / name).is_file() for name in ("libgcc_s.so.1", "libstdc++.so.6")):
        license_file = next(target.glob("pypdfium2-*/licenses/BUILD_LICENSES/*/libgcc_and_libstdc++.txt"))
        shutil.copy2(license_file, target / "libgcc_s-and-libstdc++.txt")


def _manifest(path):
    data = json.loads((ROOT / "docloop.impl.json").read_bytes())
    data["entry"]["run"] = ["./" + EXECUTABLE]
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def _guide(folder):
    command = (".\\" if EXECUTABLE.endswith(".exe") else "./") + EXECUTABLE
    (folder / "START-HERE.txt").write_text(f"""DocLoop | Word 97-2003 binary documents

Keep this folder intact, including _internal. Open a terminal here
(PowerShell on Windows). No Python installation or office suite is needed.

    {command} --help
    {command} describe

Use a copy of your own .doc file. Substitute its path for "source.doc".
Choose a new output folder each time. The original file stays untouched.

    {command} inspect "source.doc" --detail format --out inspection
    {command} render "source.doc" --out preview

For an edit, replace the example strings with text from your document.

    {command} edit "source.doc" --find "2020" --occurrence 1 --replace "2026" --out change

Open change/comparison/index.html locally. Check both the text and
the highlighted pages. Check change/response.json for warnings.
A partial result needs review. The edited copy is change/edited.doc.

Rendering uses local fonts. To choose a fixed set, add --fonts "folder"
with the font files directly inside that folder. Substitution, missing
glyphs and complex layouts can change the result.

Keep originals and review files private. Old text, hidden fields and
metadata may survive in an edited file. Do not use this for redaction.
""", encoding="utf-8")


def _freeze(out, work, manifest):
    from PyInstaller.__main__ import run

    run([
        "--onedir", "--noupx", "--name", NAME, "--log-level", "WARN",
        "--workpath", str(work), "--specpath", str(work), "--distpath", str(out),
        "--add-data", f"{manifest}:legacydoc",
        "--add-data", f"{ROOT / 'legacydoc' / 'review.html'}:legacydoc",
        "--add-data", f"{ROOT / 'legacydoc' / 'spec'}:legacydoc/spec",
        # Release Linux builds do not need CPython debug information.
        *(["--strip"] if sys.platform.startswith("linux") and shutil.which("strip") else []),
        # RapidFuzz and jsonschema use runtime imports or resources.
        "--collect-submodules", "rapidfuzz.distance",
        "--collect-data", "jsonschema_specifications",
        "--exclude-module", "tkinter", "--exclude-module", "pytest",
        "--exclude-module", "PIL.AvifImagePlugin", "--exclude-module", "PIL._avif",
        str(ROOT / "doc.py"),
    ])


def _archive(folder, archive):
    # POSIX one-folder builds (especially Python.framework) need relative
    # symbolic links. Preserve both file and directory links as links.
    with ZipFile(archive, "x", compression=ZIP_DEFLATED) as z:
        for path in sorted(folder.rglob("*")):
            name = path.relative_to(folder.parent).as_posix()
            if path.is_symlink():
                link = os.readlink(path)
                if os.path.isabs(link) or not path.resolve(strict=True).is_relative_to(folder.resolve()):
                    raise ValueError(f"Unexpected external build link: {name}")
                info = ZipInfo(name)
                info.create_system = 3
                info.external_attr = path.lstat().st_mode << 16
                z.writestr(info, os.fsencode(link))
            elif path.is_file():
                z.write(path, name)


def _check(exe, manifest, tmp):
    env = {**os.environ, "PATH": ""}
    result = subprocess.run([exe, "describe"], cwd=tmp, env=env, check=True, capture_output=True)
    if json.loads(result.stdout) != manifest:
        raise RuntimeError("Frozen executable and external manifest disagree")
    # Version and describe alone don't load HarfBuzz, PDFium or the schemas.
    subprocess.run([sys.executable, "-B", "-m", "unittest", "-v", "tests.test_workflow"],
                   cwd=ROOT, env={**os.environ, "DOCLOOP_TEST_EXE": str(exe)}, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--zip", action="store_true", help="also archive the entire folder")
    parser.add_argument("--python-license", type=Path, help="LICENSE.txt for the build interpreter")
    args = parser.parse_args()
    out = args.out.resolve()
    folder, archive = out / NAME, out / (NAME + ".zip")
    if os.path.lexists(folder) or (args.zip and os.path.lexists(archive)):
        parser.error("choose a new output directory or move the existing build aside")
    python_license = _license(args.python_license)
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as tmp:
        work = Path(tmp)
        manifest = work / "docloop.impl.json"
        data = _manifest(manifest)
        staging = work / "dist"
        _freeze(staging, work, manifest)
        built = staging / NAME
        _guide(built)
        _notices(built, python_license)
        shutil.copy2(manifest, built)
        _check(built / EXECUTABLE, data, tmp)
        if args.zip:
            _archive(built, work / archive.name)
            (work / archive.name).rename(archive)
        built.rename(folder)
    if args.zip:
        print(archive)
    print(folder)


if __name__ == "__main__":
    main()
