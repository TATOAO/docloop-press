"""Pinned publisher inputs. Only an explicit --fetch may contact a publisher."""

from __future__ import annotations

import hashlib
import re
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from legacydoc.files import parse_json

MANIFEST = Path(__file__).with_name("pairs.json")


def _https(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise ValueError("Expected a public HTTPS link")
    return url


class _SecureRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _https(newurl))


def pairs():
    cases = parse_json(MANIFEST.read_bytes())
    for name, case in cases.items():
        if not re.fullmatch(r"[a-z0-9-]+", name):
            raise ValueError("Invalid case name")
        _https(case["index"])
        for item in (case["doc"], case["pdf"]):
            _https(item["url"])
            if (not 0 < item["bytes"] <= 8 * 1024**2
                    or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])):
                raise ValueError(f"Invalid download size or digest for {name}")
    return cases


def _download(item):
    """Bound every read, including retries after truncated downloads."""
    opener = build_opener(_SecureRedirect())
    size = item["bytes"]
    data = bytearray()
    deadline = time.monotonic() + 120
    for attempt in range(4):
        headers = {"Accept": "*/*", "Accept-Encoding": "identity",
                   "User-Agent": "DocLoop/0.2 (publisher file verification)"}
        if data:
            headers["Range"] = f"bytes={len(data)}-"
        try:
            request = Request(_https(item["url"]), headers=headers)
            with opener.open(request, timeout=30) as response:
                if response.status == 200:
                    data.clear()  # The publisher may ignore a Range request.
                elif response.status == 206:
                    expected = rf"bytes {len(data)}-[0-9]+/{size}"
                    if not re.fullmatch(expected, response.getheader("Content-Range") or ""):
                        raise ValueError("Unexpected Content-Range in publisher response")
                else:
                    raise ValueError(f"Unexpected HTTP status {response.status}")
                while len(data) <= size:
                    # Keep completed chunks if the socket times out.
                    chunk = response.read1(min(65536, size - len(data) + 1))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Download exceeded the time budget")
            if len(data) >= size:
                break
        except HTTPError as exc:
            exc.close()
            raise
        except (OSError, HTTPException):
            if attempt == 3 or time.monotonic() >= deadline:
                raise
        if time.monotonic() >= deadline:
            raise TimeoutError("Download exceeded the time budget")
    return data


def source(cache: Path, name: str, ext: str, item: dict, *, fetch=False):
    """Verify local files too. Never replace a different copy of a document."""
    path = cache / f"{name}.{ext}"
    if path.is_symlink():
        raise ValueError(f"Refusing a symlink at {path}")
    missing = not path.exists()
    if missing:
        if not fetch:
            raise ValueError(f"Missing {path}. Supply the pinned file or use --fetch")
        data = _download(item)
    else:
        if not path.is_file():
            raise ValueError(f"Expected a regular file at {path}")
        with path.open("rb") as file:
            data = file.read(item["bytes"] + 1)
    if len(data) != item["bytes"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise ValueError(f"Size or SHA-256 mismatch for {path.name}")
    if missing:
        cache.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(data)
    return path
