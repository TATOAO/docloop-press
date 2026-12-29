"""Bounded input snapshots and output files for the batch protocol."""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import stat
import struct
from pathlib import Path

import olefile

from .errors import Failure

DOC_LIMIT = 64 * 1024**2
PDF_LIMIT = 128 * 1024**2
_VARIABLES_LIMIT = 1024**2
_FIB_EDIT_BYTES = 154 + 61 * 8  # Through fcStwUser / lcbStwUser
_DEVICE = re.compile(r"^(con(?:in\$|out\$)?|prn|aux|nul|(?:com|lpt)[1-9¹²³]) *\.", re.IGNORECASE)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_file(path: Path, limit: int, label="input") -> bytes:
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise Failure("invalid_input", f"Expected a regular {label} file: {path.name}")
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
                raise Failure("invalid_input", f"Unexpected file at {label} path")
            if opened.st_size > limit:
                raise Failure("unsupported_feature", f"{label} exceeds {limit // 1024**2} MiB")
            # Bound the allocation by the actual file length. A single extra
            # byte detects a growing file without reading it to completion.
            data = stream.read(opened.st_size + 1)
            after = os.fstat(stream.fileno())
            if (len(data) != opened.st_size or after.st_size != opened.st_size
                    or after.st_mtime_ns != opened.st_mtime_ns):
                raise Failure("invalid_input", f"The {label} file changed during the read")
    except (OSError, ValueError) as exc:
        raise Failure("invalid_input", f"Cannot open {label}: {exc}") from exc
    return data


def parse_json(data: bytes):
    def reject(value):
        raise ValueError(f"Invalid JSON number: {value[:80]}")

    def real(token):
        value = float(token)
        if not math.isfinite(value):
            reject(token)
        return value

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON object key")
        return obj

    try:
        return json.loads(data.decode("utf-8-sig"), parse_constant=reject, parse_float=real,
                          object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        raise Failure("invalid_request", f"Invalid UTF-8 JSON: {exc}") from exc


def write_json(path: Path, value: object):
    data = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    path.write_bytes(data)
    return {"path": path.name, "sha256": digest(data)}


def read_ref(directory: Path, ref: dict, limit=DOC_LIMIT) -> bytes:
    path = directory / ref["path"].replace("\\", "/")
    data = read_file(path, limit)
    if "sha256" in ref and digest(data) != ref["sha256"]:
        raise Failure("invalid_input", "Input SHA-256 does not match the request")
    return data


def output_name(value: str) -> str:
    # Accept a single portable filename, including CJK. No device paths or ADS.
    if (not isinstance(value, str) or not 4 < len(value) <= 200 or not value.lower().endswith(".doc")
            or re.search(r'[<>:"/\\|?*\x00-\x1f\ud800-\udfff]', value) or _DEVICE.match(value)
            or len(value.encode("utf-8")) > 255):
        raise Failure("invalid_request", "Output must be a single .doc filename under --out")
    return value


def plain_variables(data):
    """Accept only complete non-signature StwUser records ([MS-DOC] §2.9.298)."""
    if not 6 <= len(data) <= _VARIABLES_LIMIT:
        return False
    extended, count, extra = struct.unpack_from("<HHH", data)
    if extended != 0xFFFF or count > 1024 or extra != 4:
        return False
    cursor = 6
    names = set()
    # The extended STTB has a 4-byte extra after each name, then
    # one parallel Xst (16-bit cch and UTF-16 units) per value.
    try:
        for i in range(2 * count):
            units, = struct.unpack_from("<H", data, cursor)
            end = cursor + 2 + units * 2
            if end > len(data):
                return False
            value = data[cursor + 2:end].decode("utf-16-le")
            cursor = end
            if i < count:
                key = value.strip().casefold()
                if (not key or not value.isprintable() or key in names
                        or key in {"sign", "sigagile", "sigv3"}):
                    return False
                names.add(key)
                cursor += extra
    except (UnicodeError, struct.error):
        return False
    return cursor == len(data)


def _check_editable(ole, table, fib, flags):
    # MS-DOC FibRgFcLcb97.fcDop, DopBase and Dop2003. Enforce form
    # restrictions before resolving any target, including a dry run.
    if flags & 0x0C00:
        raise Failure("unsupported_feature", "Read-only or write-reserved document")
    if (len(fib) < _FIB_EDIT_BYTES or struct.unpack_from("<H", fib, 32)[0] != 14
            or struct.unpack_from("<H", fib, 62)[0] != 22
            or struct.unpack_from("<H", fib, 152)[0] < 61):
        raise Failure("invalid_input", "Invalid Word document settings directory")
    offset, length = struct.unpack_from("<II", fib, 154 + 31 * 8)
    if length < 84 or offset + length > ole.get_size(table):
        raise Failure("invalid_input", "Invalid Word document settings")
    stream = ole.openstream(table)
    start, size = struct.unpack_from("<II", fib, 154 + 60 * 8)
    if size:
        if size > _VARIABLES_LIMIT or start + size > ole.get_size(table):
            raise Failure("unsupported_feature", "Unsupported document variable table")
        stream.seek(start)
        variables = stream.read(size)
        if len(variables) != size or not plain_variables(variables):
            raise Failure("unsupported_feature", "Signed or unrecognized document variables")
    stream.seek(offset)
    dop = stream.read(min(length, 616))
    if len(dop) != min(length, 616):
        raise Failure("invalid_input", "Truncated Word document settings")
    # DopBase.fLockAtn, fProtEnabled and fLockRev. The independent
    # fRevMarking preference alone does not restrict direct edits.
    if dop[6] & 0x10 or dop[7] & 0x42:
        raise Failure("unsupported_feature", "Editing is restricted in this document")
    # Dop2003.fStyleLockEnforced and fEnforceDocProt.
    if (len(dop) > 594 and dop[594] & 0x20) or (len(dop) > 598 and dop[598] & 8):
        raise Failure("unsupported_feature", "Editing is restricted in this document")


def screen_doc(data: bytes, *, editing=False) -> dict:
    """Check the CFB container and FibBase before interpreting any content."""
    if not data.startswith(olefile.MAGIC):
        raise Failure("invalid_input", "Expected a binary Word .doc (OLE compound file)")
    if len(data) > DOC_LIMIT:
        raise Failure("unsupported_feature", "Word .doc exceeds 64 MiB")
    try:
        with olefile.OleFileIO(io.BytesIO(data)) as ole:
            names = {name.casefold() for parts in ole.listdir(streams=True, storages=True)
                     for name in parts}
            if "encryptedpackage" in names:
                raise Failure("unsupported_feature", "Encrypted files are unsupported")
            # Plain documents can have an empty ObjectPool left by the producer.
            objects = any(p[0].casefold() == "objectpool" for p in ole.listdir())
            if objects or names & {"macros", "vba", "_vba_project", "_vba_project_cur",
                                   "activex", "encryptedsummary", "package", "\x01ole10native"}:
                raise Failure("unsupported_feature", "Macros, active or embedded OLE content are unsupported")
            if any("digitalsignature" in name for name in names):
                raise Failure("unsupported_feature", "Signed documents are unsupported")
            if not ole.exists("WordDocument") or ole.get_type("WordDocument") != olefile.STGTY_STREAM:
                raise Failure("invalid_input", "No WordDocument stream in this compound file")
            if not 32 <= ole.get_size("WordDocument") <= len(data):
                raise Failure("invalid_input", "Invalid WordDocument stream length")
            fib = ole.openstream("WordDocument").read(_FIB_EDIT_BYTES if editing else 32)
            ident, version = struct.unpack_from("<HH", fib)
            flags, = struct.unpack_from("<H", fib, 10)
            if ident != 0xA5EC or version < 0xC1:
                raise Failure("unsupported_feature", "Expected a Word 97-2003 binary .doc")
            if flags & 0x8100:
                raise Failure("unsupported_feature", "Password-protected documents are unsupported")
            if flags & 1:
                raise Failure("unsupported_feature", "Word templates are unsupported")
            table = "1Table" if flags & 0x200 else "0Table"
            if (not ole.exists(table) or ole.get_type(table) != olefile.STGTY_STREAM
                    or not 0 < ole.get_size(table) <= len(data)):
                raise Failure("invalid_input", f"Missing or truncated {table} stream")
            if editing:
                _check_editable(ole, table, fib, flags)
            return {"format": "MS-DOC", "nFib": version, "table": table}
    except Failure:
        raise
    except Exception as exc:
        # olefile uses several exception classes for damaged stream chains.
        raise Failure("invalid_input", "Invalid Word compound document") from exc
