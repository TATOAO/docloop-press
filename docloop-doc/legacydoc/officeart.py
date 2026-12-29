"""Read Word OfficeArt trees and BLIP stores (MS-DOC 2.9.171, MS-ODRAW 2.2)."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from typing import NamedTuple

from .binary import check, supported, u32
from .files import DOC_LIMIT, digest

# pib, pibPrint, fillBlip and the five lineFillBlip properties.
_BLIP_IDS = {0x104, 0x10F, 0x186, 0x1C5, 0x545, 0x585, 0x5C5, 0x605}


class Record(NamedTuple):
    kind: int
    instance: int
    body: memoryview


class GroupFrame(NamedTuple):
    rect: tuple
    placement: tuple
    character_relative: bool
    in_cell: bool


def record(data, pos):
    """Each atom or container has the same eight-byte header."""
    check(0 <= pos <= len(data) - 8, "Truncated OfficeArt header")
    version, kind, length = struct.unpack_from("<HHI", data, pos)
    end = pos + 8 + length
    check(kind >= 0xF000 and end <= len(data), "Invalid OfficeArt record extent")
    return Record(kind, version >> 4, data[pos + 8:end]), end


def records(data):
    pos = count = 0
    while pos < len(data):
        count += 1
        supported(count <= 40_000, "OfficeArt container exceeds the record limit")
        item, pos = record(data, pos)
        yield item


def warn(warnings, message):
    item = {"code": "unsupported_feature", "feature": "drawing", "message": message}
    if item not in warnings:
        warnings.append(item)


def signed(value):
    return value - (1 << 32) if value & 0x80000000 else value


def _stride(value):
    # IMsoArray uses the special stride 0xFFF0 for two short coordinates.
    return 4 if value == 0xFFF0 else value


def _options(item, props, *, inline=False):
    # In an FOPT, all six-byte property headers precede *all* variable data.
    # A Boolean property block can override individual flags from the drawing
    # defaults. Its upper word is the used-bit mask for its lower word.
    body = item.body
    cursor = item.instance * 6
    check(cursor <= len(body), "Truncated OfficeArt properties")
    for opid, value in struct.iter_unpack("<HI", body[:cursor]):
        key = opid & 0x3FFF
        if inline and key in _BLIP_IDS:
            # InlineSpContainer stores the BLIPs after this shape. Even the
            # complex bit and length of such an option must be ignored.
            continue
        if opid & 0x8000:
            end = cursor + value
            if key in (0x145, 0x146, 0x157) and value and end + 6 <= len(body):
                # Some producers count just the elements, excluding the
                # six-byte IMsoArray header, in a geometry option's length.
                n, _, stride = struct.unpack_from("<HHH", body, cursor)
                if n * _stride(stride) == value:
                    end += 6
            check(end <= len(body), "Truncated complex OfficeArt property")
            props[key] = body[cursor:end]
            cursor = end
        elif key & 63 == 63:
            mask = value >> 16
            prior = props.get(key, 0)
            check(isinstance(prior, int), "Invalid OfficeArt Boolean property")
            props[key] = (prior & ~mask) | (value & mask) | (mask << 16)
        else:
            props[key] = value


@dataclass(slots=True)
class Art:
    spid: int
    kind: int
    flags: int
    z: int
    props: dict
    local: tuple = ()
    child: tuple = ()
    children: list[Art] = field(default_factory=list)
    image: bytes | None = field(default=None, repr=False)
    image_hash: str = ""
    frame: GroupFrame | None = None
    parent_visible: bool = True
    parent_angle: float = 0
    parent_flips: int = 0

    def get(self, key, default=0):
        value = self.props.get(key)
        return value if isinstance(value, int) else default

    def flag(self, key, mask, default=False):
        value = self.get(key)
        return bool(value & mask) if value & (mask << 16) else default

    def array(self, key, formats):
        """Read a typed IMsoArray with its own bounded element count."""
        data = self.props.get(key)
        if not isinstance(data, memoryview) or not data:
            return []
        check(len(data) >= 6, "Truncated OfficeArt array header")
        n, _, stride = struct.unpack_from("<HHH", data)
        size = _stride(stride)
        check(6 + n * size <= len(data), "Truncated OfficeArt array")
        supported(n <= 32_768, "Oversized OfficeArt array")
        if size not in formats:
            return []
        return list(struct.iter_unpack(formats[size], data[6:6 + n * size]))

    def geometry(self):
        return tuple(signed(self.get(0x140 + i, default))
                     for i, default in enumerate((0, 0, 21600, 21600)))

    @property
    def angle(self):
        return self.parent_angle + signed(self.get(4)) / 65536

    @property
    def page_flips(self):
        return (self.flags ^ self.parent_flips) & 0xC0

    @property
    def swapped(self):
        return 45 <= self.angle % 180 < 135

    @property
    def flips(self):
        # FSP flips describe page axes. When undoing a quarter turn to
        # recover the unrotated box, exchange the axes of its flips too.
        h, v = self.page_flips & 64, self.page_flips & 128
        return (v, h) if self.swapped else (h, v)

    def fingerprint(self):
        """Include the drawing's content, independent of its stream offset."""
        h = hashlib.sha256()
        h.update(struct.pack("<II", self.kind, self.flags))
        for key, value in sorted(self.props.items()):
            h.update(struct.pack("<H", key))
            if isinstance(value, int):
                h.update(struct.pack("<BI", 0, value))
            else:
                h.update(struct.pack("<BI", 1, len(value)))
                h.update(value)
        h.update(self.image_hash.encode())
        h.update(repr((self.local, self.child)).encode())
        for child in self.children:
            h.update(child.fingerprint().encode())
        return h.hexdigest()


class Reader:
    def __init__(self, binary, warnings):
        self.word = memoryview(binary.word)
        self.warnings = warnings
        self.store = []
        self.defaults = {}
        self.blips = {}
        self.z = 0
        self.bytes_read = 0
        self.properties = 0
        self.property_bytes = 0

    def _blip(self, item):
        """Use embedded data first. A delayed FBSE points into WordDocument."""
        if item.kind == 0xF007:
            body = item.body
            check(len(body) >= 36, "Truncated OfficeArt image directory")
            start = 36 + body[33]  # cbName includes the trailing NUL.
            check(start <= len(body), "Truncated OfficeArt image name")
            if start < len(body):
                item, _ = record(body, start)
            else:
                offset = u32(body, 28)
                if offset == 0xFFFFFFFF or not u32(body, 24):
                    warn(self.warnings, "Missing or external picture data")
                    return None, digest(body)
                item, _ = record(self.word, offset)
        self.bytes_read += len(item.body)
        supported(self.bytes_read <= DOC_LIMIT, "OfficeArt image data exceeds the input limit")
        if item.kind not in (0xF01D, 0xF01E, 0xF01F, 0xF029, 0xF02A):
            warn(self.warnings, "Unsupported picture format, retaining its digest and size")
            return None, digest(item.body)
        # The odd instances have a second 16-byte identifier before the tag.
        skip = 33 if item.instance & 1 else 17
        check(len(item.body) > skip, "Truncated OfficeArt bitmap")
        data = bytes(item.body[skip:])
        return data, digest(data)

    def _picture(self, art):
        for key in (0x104, 0x10F, 0x186):  # pib, pibPrint, fillBlip
            ref = art.props.get(key)
            if not ref:
                continue
            if isinstance(ref, memoryview):
                item, _ = record(ref, 0)
                return self._blip(item)
            if not 1 <= ref <= len(self.store):
                warn(self.warnings, "Drawing references a missing picture")
                continue
            if ref not in self.blips:
                self.blips[ref] = self._blip(self.store[ref - 1])
            return self.blips[ref]
        if art.kind == 75:
            warn(self.warnings, "Picture frame has no usable embedded image")
        return None, ""

    def shape(self, data, *, inline=False):
        self.z += 1
        supported(self.z <= 40_000, "Too many OfficeArt shapes")
        props = self.defaults.copy()
        local = child = ()
        spid = None
        for item in records(data):
            if item.kind == 0xF00A:  # FSP
                check(len(item.body) == 8 and spid is None, "Invalid OfficeArt shape header")
                spid, flags = struct.unpack("<II", item.body)
                kind = item.instance
            elif item.kind in (0xF00B, 0xF121, 0xF122):
                _options(item, props, inline=inline)
            elif item.kind in (0xF009, 0xF00F):  # FSPGR, ChildAnchor
                check(len(item.body) == 16, "Invalid OfficeArt coordinate system")
                coords = struct.unpack("<4i", item.body)
                if item.kind == 0xF009:
                    local = coords
                else:
                    child = coords
        check(spid is not None, "Missing OfficeArt shape header")
        # Defaults are shared views. Charge each use to bound later path
        # decoding and fingerprinting even for repeated complex defaults.
        self.properties += len(props)
        supported(self.properties <= 500_000, "Too many OfficeArt shape properties")
        self.property_bytes += sum(len(v) for v in props.values() if isinstance(v, memoryview))
        supported(self.property_bytes <= DOC_LIMIT, "Excessive OfficeArt property data")
        art = Art(spid, kind, flags, self.z, props, local, child)
        if not inline:
            art.image, art.image_hash = self._picture(art)
        return art

    def _group(self, data, depth=0):
        supported(depth < 32, "Excessively nested OfficeArt groups")
        items = records(data)
        header = next(items, None)
        check(header is not None and header.kind == 0xF004, "Missing OfficeArt group header")
        group = self.shape(header.body)
        for item in items:
            if item.kind == 0xF003:
                group.children.append(self._group(item.body, depth + 1))
            elif item.kind == 0xF004:
                group.children.append(self.shape(item.body))
        return group

    def floating(self, data):
        data = memoryview(data)
        root, pos = record(data, 0)
        check(root.kind == 0xF000, "Missing OfficeArt drawing group")
        for item in records(root.body):
            if item.kind == 0xF001:
                self.store.extend(records(item.body))
                supported(len(self.store) <= 40_000, "Too many OfficeArt pictures")
            elif item.kind in (0xF00B, 0xF121, 0xF122):
                _options(item, self.defaults)
        while pos < len(data):
            # Word prefixes each DgContainer with a one-byte story label.
            check(data[pos] in (0, 1), "Invalid OfficeArt story label")
            drawing, pos = record(data, pos + 1)
            check(drawing.kind == 0xF002, "Invalid OfficeArt drawing")
            for item in records(drawing.body):
                if item.kind == 0xF003:
                    root_group = self._group(item.body)
                    if root_group.flags & 4:  # The drawing's patriarch has no Word anchor.
                        yield from root_group.children
                    else:
                        yield root_group
                elif item.kind == 0xF004:
                    yield self.shape(item.body)

    def inline(self, data):
        shape, pos = record(data, 0)
        check(shape.kind == 0xF004, "Missing inline picture shape")
        art = self.shape(shape.body, inline=True)
        # InlineSpContainer stores the picture after SpContainer. Its pib
        # property is *not* an index into the document-level BLIP store.
        for item in records(data[pos:]):
            if item.kind == 0xF007 or 0xF018 <= item.kind <= 0xF117:
                art.image, art.image_hash = self._blip(item)
                if art.image:
                    break
        if not art.image_hash:
            warn(self.warnings, "Inline picture has no embedded image")
        return art
