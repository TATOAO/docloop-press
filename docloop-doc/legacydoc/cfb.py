"""Preserve compound-file storages and streams when writing binary Word files.

MS-CFB puts small streams inside a second stream, with a separate allocation
table. Validate *all* chains before modifying anything. When no stream grows
or shrinks, patch just the requested stream bytes, including in mini sectors.
When sizes change, keep the original directory tree and rebuild allocation.
"""

from __future__ import annotations

import io
import struct

import olefile

from .binary import check, supported
from .errors import Failure
from .files import DOC_LIMIT

_END = olefile.ENDOFCHAIN


def _tables(ole):
    """Check the sectors that olefile used for FATs are marked as reserved."""
    ole.fp.seek(76)
    ids = list(struct.unpack("<109I", ole.fp.read(436)))
    current = ole.first_difat_sector
    seen = set()
    for _ in range(ole.num_difat_sectors):
        check(current < len(ole.fat) and ole.fat[current] == olefile.DIFSECT
              and current not in seen,
              "Invalid DIFAT sector")
        seen.add(current)
        *more, current = struct.unpack(f"<{ole.sectorsize // 4}I", ole.getsect(current))
        ids.extend(more)
    sectors = ids[:ole.num_fat_sectors]
    check(len(set(sectors)) == ole.num_fat_sectors and all(
        i < len(ole.fat) and ole.fat[i] == olefile.FATSECT for i in sectors
    ), "Invalid FAT sectors")


def blocks(ole):
    """Return sector widths and physical file offsets by directory index."""
    size = ole.sectorsize
    check(size in (512, 4096) and ole.minisectorsize == 64 and ole.minisectorcutoff == 4096,
          "Invalid compound-file geometry")
    # A nonzero reserved CLSID, written by some exporters, is immaterial.
    check(all(reason == "incorrect CLSID in OLE header" for _, reason in ole.parsing_issues),
          "Invalid compound-file structure")
    _tables(ole)
    # Mini sectors need only 64 bytes of data each. Keep their visited
    # flags proportional to the stream size even for many small streams.
    used = [bytearray(len(ole.fat)), bytearray()]

    def chain(first, mini=False):
        fat = ole.minifat if mini else ole.fat
        chain = []
        n = first
        while n != _END:
            check(fat is not None and 0 <= n < len(used[mini]) and not used[mini][n],
                  "Shared, cyclic or missing compound-file sector")
            used[mini][n] = 1
            chain.append(n)
            n = fat[n]
        return chain

    directory = ole.directory_fp.getvalue()
    check(len(chain(ole.first_dir_sector)) * size == len(directory), "Short directory")
    if ole.num_mini_fat_sectors:
        check(len(chain(ole.first_mini_fat_sector)) == ole.num_mini_fat_sectors,
              "Wrong mini FAT length")
        if ole.minifat is None:
            ole.loadminifat()
        used[1] = bytearray(len(ole.minifat))

    check(ole.root.size % 64 == 0, "Invalid mini stream size")
    entries = {}
    root = []
    for i, entry in enumerate(ole.direntries):
        if entry is None:
            check(not directory[128 * i + 66], "Unreachable compound-file entry")
            continue
        if entry.entry_type not in (olefile.STGTY_STREAM, olefile.STGTY_ROOT):
            continue
        mini = entry.is_minifat
        width = 64 if mini else size
        sectors = chain(entry.isectStart, mini) if entry.size else []
        check(len(sectors) == (entry.size + width - 1) // width, "Wrong stream length")
        if entry is ole.root:
            root = sectors
        elif mini:
            offsets = []
            for n in sectors:
                page, offset = divmod(n * width, size)
                check(n * width < ole.root.size and page < len(root), "Invalid mini sector")
                offsets.append((root[page] + 1) * size + offset)
            entries[i] = width, offsets
        else:
            entries[i] = width, [(n + 1) * size for n in sectors]
    return entries


def _pack(values, width):
    """Encode FAT words and mark all unused slots free."""
    raw = struct.pack(f"<{len(values)}I", *values)
    return raw + b"\xff" * (-len(raw) % width)


def _allocate(target, fat, size, data):
    if not data:
        return _END
    first = len(fat)
    target.extend(data)
    target.extend(bytes(-len(data) % size))
    count = (len(data) + size - 1) // size
    fat.extend(range(first + 1, first + count))
    fat.append(_END)
    return first


def _serialize(ole, source, streams):
    size = ole.sectorsize
    directory = bytearray(ole.directory_fp.getvalue())
    image, fat = bytearray(source[:size]), []
    mini, mini_fat = bytearray(), []

    def store(data):
        return _allocate(image, fat, size, data)

    def point(index, first, length):
        struct.pack_into("<IQ", directory, 128 * index + 116, first, length)

    for index, data in streams():
        first = store(data) if len(data) >= 4096 else _allocate(mini, mini_fat, 64, data)
        point(index, first, len(data))

    point(0, store(mini), len(mini))
    first_dir = store(directory)
    table = _pack(mini_fat, size)
    first_mini = store(table)

    # Each FAT and DIFAT sector needs its own slot in the FAT. The header
    # holds 109 FAT sector numbers. Each DIFAT sector reserves its last
    # word for the link to the next one.
    words = size // 4
    count = extra = 0
    while count * words < len(fat) + count + extra:
        count = (len(fat) + count + extra + words - 1) // words
        extra = max(0, (count - 109 + words - 2) // (words - 1))
    first_fat = len(fat)
    first_difat = first_fat + count
    fat.extend([olefile.FATSECT] * count)
    fat.extend([olefile.DIFSECT] * extra)
    image.extend(_pack(fat, size))
    ids = list(range(first_fat, first_difat))
    image[76:512] = _pack(ids[:109], 436)
    for i in range(extra):
        start = 109 + i * (words - 1)
        image.extend(_pack(ids[start:start + words - 1], size - 4))
        image.extend(struct.pack("<I", first_difat + i + 1 if i + 1 < extra else _END))
    struct.pack_into("<III", image, 40, len(directory) // size if size == 4096 else 0,
                     count, first_dir)
    struct.pack_into("<IIII", image, 60, first_mini, len(table) // size,
                     first_difat if extra else _END, extra)
    supported(len(image) <= DOC_LIMIT, "Edited file exceeds 64 MiB")
    return bytes(image)


def replace_streams(source, changes):
    """Replace existing root streams, checking the rebuilt storage by name."""
    try:
        with olefile.OleFileIO(io.BytesIO(source)) as ole:
            allocation = blocks(ole)
            by_id = {ole.root.kids_dict[name.lower()].sid: data for name, data in changes.items()}
            if all(len(data) == ole.direntries[i].size for i, data in by_id.items()):
                image = bytearray(source)
                for i, data in by_id.items():
                    width, offsets = allocation[i]
                    for pos, offset in enumerate(offsets):
                        part = data[pos * width:(pos + 1) * width]
                        check(offset + len(part) <= len(source), "Stream outside compound file")
                        image[offset:offset + len(part)] = part
                return bytes(image)

            names = ole.listdir()

            def streams():
                for name in names:
                    entry = ole.root
                    for part in name:
                        entry = entry.kids_dict[part.lower()]
                    if entry.sid in by_id:
                        yield entry.sid, by_id[entry.sid]
                    else:
                        raw = ole.openstream(name).read()
                        check(len(raw) == entry.size, "Truncated compound-file stream")
                        yield entry.sid, raw

            image = _serialize(ole, source, streams)
            with olefile.OleFileIO(io.BytesIO(image)) as output:
                check(names == output.listdir(), "Compound-file directory changed")
                for name, (_, expected) in zip(names, streams(), strict=True):
                    check(output.openstream(name).read() == expected, "Stream verification failed")
            return image
    except Failure:
        raise
    except (OSError, ValueError, LookupError, TypeError, struct.error, OverflowError, RecursionError) as exc:
        raise Failure("invalid_input", "Malformed compound file") from exc
