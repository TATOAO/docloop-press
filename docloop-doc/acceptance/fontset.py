"""Select the development font set from local files or unpacked font packages."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def collect(roots, out, manifest):
    expected = {name: digest for files in manifest["packages"].values()
                for name, digest in files.items()}
    found = {}
    for root in roots:
        if not root.is_dir():
            raise ValueError(f"Expected a directory at {root}")
        for path in root.rglob("*"):
            if (path.name not in expected or path.name in found
                    or path.is_symlink() or not path.is_file()):
                continue
            with path.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() == expected[path.name]:
                    found[path.name] = path
    if absent := sorted(expected.keys() - found.keys()):
        raise ValueError(f"Missing or different files {', '.join(absent)}")
    out.mkdir(parents=True, exist_ok=False)
    for name, path in found.items():
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected[name]:
            raise ValueError(f"Input changed during copy of {name}")
        with (out / name).open("xb") as file:
            file.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+", type=Path, help="directories to search recursively")
    parser.add_argument("--out", required=True, type=Path, help="new, flat font directory")
    args = parser.parse_args()
    manifest = json.loads(Path(__file__).with_name("fonts.json").read_bytes())
    try:
        collect(args.roots, args.out, manifest)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Cannot assemble the font set. {exc}\n")
    print(manifest["fontset"])


if __name__ == "__main__":
    main()
