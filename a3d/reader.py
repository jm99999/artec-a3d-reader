# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 ArtecScanReader contributors
"""Read Artec Studio project databases (the `data/` folder next to a `.a3d` file) without Artec Studio.

Opens the database read-only. See FORMAT.md for how the pieces fit together.

    from a3d import open_project
    prj = open_project("path/to/myproject")          # folder holding myproject.a3d and data/
    for scan in prj.scans():
        print(scan.name, len(scan.frames))
    v, t = prj.frame_mesh(scan.frames[0], world=True)  # vertices (mm) in the scan's coordinates, triangles
"""
from __future__ import annotations

import os
import re
import struct
import uuid
from dataclasses import dataclass, field

import numpy as np
import zstandard
from rocksdict import AccessType, Options, Rdict

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
GUID_KEY = re.compile(rb"^\{[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}\}$")

# Object types, as listed in projectDesc.aspj of an Artec Studio 16 project.
NODE_TYPES = {0: "Undefined", 1: "Scan", 2: "Model", 3: "Point cloud", 4: "CAD object", 5: "Group",
              6: "Linear measurement", 7: "Geodesic measurement", 8: "Section measurement",
              9: "Surface distance map", 10: "Targets cloud", 11: "Photos", 12: "Raw data scan"}

# Typed references inside a frame record (type id - 1000000) and what they point at.
CHANNELS = {1: "geometry", 2: "texture", 4: "texture_preview", 8: "features", 9: "raw_hd", 10: "unknown10"}


# ---------------------------------------------------------------- low-level helpers

def unwrap(value: bytes) -> bytes:
    """Strip the optional 17-byte 'PHOB' header and zstd layer from a stored value."""
    if value[:4] == b"PHOB":
        flag = struct.unpack_from("<I", value, 4)[0]
        if flag == 3:
            raise ValueError("encrypted value (Leo HD raw data); not readable outside Artec Studio")
        value = value[17:]
    if value[:4] == ZSTD_MAGIC:
        value = zstandard.ZstdDecompressor().decompressobj().decompress(value)
    return value


def _varint(b: bytes, i: int):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i


def pb_fields(b: bytes):
    """Parse one level of protobuf wire format into [(field, wiretype, value)]. Raises on malformed input."""
    out, i = [], 0
    while i < len(b):
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if f == 0:
            raise ValueError("field number 0")
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 1:
            v = b[i:i + 8]
            i += 8
        elif wt == 2:
            n, i = _varint(b, i)
            v = b[i:i + n]
            i += n
            if i > len(b):
                raise ValueError("length overrun")
        elif wt == 5:
            v = b[i:i + 4]
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        out.append((f, wt, v))
    return out


def _pb_dict(b: bytes):
    return {f: v for f, _, v in pb_fields(b)}


def _artec_count(b: bytes, i: int):
    """Compact count used in geometry blobs: <0x80 one byte; 10xxxxxx: two bytes big-endian;
    11xxxxxx: four bytes (high 14 bits big-endian, low 16 bits little-endian)."""
    c = b[i]
    if c < 0x80:
        return c, i + 1
    if c < 0xC0:
        return ((c & 0x3F) << 8) | b[i + 1], i + 2
    hi = ((c & 0x3F) << 8) | b[i + 1]
    return (hi << 16) | b[i + 2] | (b[i + 3] << 8), i + 4


def _lp_string(b: bytes, start: int = 0):
    """Find the first '<u32 n+1><u8 n><n printable chars>' string in a property payload."""
    for m in re.finditer(rb"([\x02-\xff])\x00\x00\x00", b[start:]):
        j = start + m.start()
        total = b[j]
        n = b[j + 4] if j + 4 < len(b) else 0
        if n == total - 1 and n >= 1 and re.fullmatch(rb"[ -~]+", b[j + 5:j + 5 + n] or b"\x00"):
            return b[j + 5:j + 5 + n].decode()
    return None


def _guid_keys(gb: bytes):
    return ("{" + str(uuid.UUID(bytes_le=gb)).upper() + "}", "{" + str(uuid.UUID(bytes=gb)).upper() + "}")


_VERT = np.dtype([("flag", "u1"), ("xyz", "<f4", 3)])
_TRI = np.dtype([("flag", "u1"), ("idx", "<i4", 3)])


def parse_geometry(b: bytes):
    """Decode a geometry resource body (already unwrapped): (vertices float64 Nx3, triangles int32 Mx3).
    Layout: count V, V x (u8, 3 f32), count T, T x (u8, 3 i32). Vertices are in the frame's own coordinates."""
    nv, i = _artec_count(b, 0)
    if i + _VERT.itemsize * nv > len(b):
        raise ValueError(f"geometry blob too short for {nv} vertices (is this a geometry resource?)")
    verts = np.frombuffer(b, dtype=_VERT, count=nv, offset=i)["xyz"].astype(np.float64)
    i += _VERT.itemsize * nv
    nt, i = _artec_count(b, i)
    if i + _TRI.itemsize * nt > len(b):
        raise ValueError(f"geometry blob too short for {nt} triangles")
    tris = np.frombuffer(b, dtype=_TRI, count=nt, offset=i)["idx"].copy()
    return verts, tris


def wrapping(value: bytes) -> dict:
    """Describe how a stored value is wrapped, without decoding it: PHOB flag and size, zstd or not."""
    out = {"stored_bytes": len(value), "phob": False, "flag": None, "declared_size": None, "zstd": False}
    body = value
    if value[:4] == b"PHOB" and len(value) >= 17:
        out["phob"] = True
        out["flag"], out["declared_size"] = struct.unpack_from("<IQ", value, 4)
        body = value[17:]
    out["zstd"] = body[:4] == ZSTD_MAGIC
    return out


def pb_dump(b: bytes, depth: int = 3, indent: int = 0, max_items: int = 40, _out=None) -> list:
    """Schema-less protobuf dump as text lines, for exploring objects nobody has decoded yet. Length-delimited
    fields are shown as a nested message when they parse cleanly as one, else as text or a hex preview."""
    out = [] if _out is None else _out
    pad = "  " * indent
    try:
        fs = pb_fields(b)
    except (ValueError, IndexError):
        out.append(f"{pad}<{len(b)} bytes, not protobuf> {b[:24].hex()}")
        return out
    for n, (f, wt, v) in enumerate(fs):
        if n >= max_items:
            out.append(f"{pad}... {len(fs) - n} more fields")
            break
        if wt == 0:
            out.append(f"{pad}{f}: varint {v}")
        elif wt == 5:
            out.append(f"{pad}{f}: fixed32 {struct.unpack('<I', v)[0]} (float {struct.unpack('<f', v)[0]:.6g})")
        elif wt == 1:
            out.append(f"{pad}{f}: fixed64 {struct.unpack('<Q', v)[0]} (double {struct.unpack('<d', v)[0]:.6g})")
        else:
            nested = None
            if depth > 0 and len(v) >= 2:
                try:
                    inner = pb_fields(v)
                    if inner and all(0 < ff < 5000 for ff, _, _ in inner):
                        nested = inner
                except (ValueError, IndexError):
                    nested = None
            if nested is not None:
                out.append(f"{pad}{f}: message, {len(v)} bytes")
                pb_dump(v, depth - 1, indent + 1, max_items, out)
            elif v and re.fullmatch(rb"[\t\n\r -~]+", v):
                out.append(f"{pad}{f}: text {v[:120].decode()!r}" + (" ..." if len(v) > 120 else ""))
            else:
                out.append(f"{pad}{f}: bytes[{len(v)}] {v[:32].hex()}" + (" ..." if len(v) > 32 else ""))
    return out


# ---------------------------------------------------------------- data classes

@dataclass
class Frame:
    name: str | None
    index: int
    matrix: np.ndarray | None          # 4x4, frame -> scan coordinates (mm)
    refs: dict = field(default_factory=dict)   # channel name -> resource key ("{GUID}.res")


@dataclass
class Node:
    guid: str
    name: str | None = None
    type: str | None = None
    frames: list = field(default_factory=list)

    def __repr__(self):
        return f"Node({self.name!r}, {self.type}, frames={len(self.frames)})"


# ---------------------------------------------------------------- project

class Project:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.db = Rdict(data_dir, options=Options(raw_mode=True),
                        column_families={c: Options(raw_mode=True) for c in ("attrs", "header")},
                        access_type=AccessType.read_only())
        self.attrs = self.db.get_column_family("attrs")
        self._objects = None
        self._res_map = None
        self._nodes = None

    # -- raw access
    def get(self, key: str) -> bytes:
        v = self.db.get(key.encode())
        if v is None:
            raise KeyError(key)
        return unwrap(v)

    def column_family(self, name: str = "default"):
        """The raw database handle for 'default', 'attrs' or 'header'."""
        return self.db if name == "default" else self.db.get_column_family(name)

    def keys(self, cf: str = "default"):
        """Iterate over the keys of one column family, as text. Does not read the values."""
        for k in self.column_family(cf).keys():
            yield k.decode(errors="replace")

    def get_stored(self, key: str, cf: str = "default") -> bytes:
        """The value exactly as stored (PHOB header and compression still on). KeyError if absent."""
        v = self.column_family(cf).get(key.encode())
        if v is None:
            raise KeyError(key)
        return v

    def get_attrs(self, key: str) -> dict:
        v = self.attrs.get(key.encode() + b":attrs")
        return _pb_dict(unwrap(v)) if v is not None else {}

    def description(self) -> dict:
        """projectDesc.aspj: project id, application string, the object-type table."""
        d = _pb_dict(self.get("projectDesc.aspj"))
        info = _pb_dict(d[1])
        types = {}
        for f, _, v in pb_fields(d[1]):
            if f == 8:
                e = _pb_dict(v)
                types[e.get(1, 0) if isinstance(e.get(1, 0), int) else struct.unpack("<I", e[1])[0]] = e[2].decode()
        return {"application": info.get(3, b"").decode(errors="replace"), "types": types}

    def objects(self) -> dict:
        """Top-level stored objects: {key: decompressed protobuf bytes}."""
        if self._objects is None:
            self._objects = {k.decode(): unwrap(v) for k, v in self.db.items() if GUID_KEY.match(k)}
        return self._objects

    # -- frame GUID -> resource key map (the 'Import Leo project' object, field 5 entries)
    def resource_map(self) -> dict:
        if self._res_map is None:
            m = {}
            for body in self.objects().values():
                try:
                    fs = pb_fields(body)
                except ValueError:
                    continue
                entries = [v for f, wt, v in fs if f == 5 and wt == 2]
                if len(entries) < 10:
                    continue
                for e in entries:
                    try:
                        d = _pb_dict(e)
                        g = _pb_dict(d[1])[1].decode()
                        r = _pb_dict(d[2])[1].decode()
                    except (KeyError, ValueError, UnicodeDecodeError):
                        break
                    if r.endswith(".res"):
                        m[g] = r
            self._res_map = m
        return self._res_map

    # -- scene tree
    def _scene_object(self):
        for body in self.objects().values():
            try:
                fs = pb_fields(body)
            except ValueError:
                continue
            if sum(1 for f, _, _ in fs if f == 1) > 10 and any(f == 8 and b"Artec Studio" in v for f, _, v in fs):
                return fs
        raise RuntimeError("scene object not found (no object with an 'Artec Studio' application tag)")

    def nodes(self) -> list[Node]:
        """All scene nodes (scans, raw data scans, groups, ...) with their frames."""
        if self._nodes is not None:
            return self._nodes
        rmap = self.resource_map()
        nodes: dict[str, Node] = {}
        for f, _, v in self._scene_object():
            if f != 1:
                continue
            d = _pb_dict(v)
            a = struct.unpack("<I", pb_fields(d[1])[0][2])[0]
            t = struct.unpack("<I", pb_fields(d[2])[0][2])[0]
            inner = pb_fields(d[3])
            gid = pb_fields(inner[0][2])[0][2].hex()
            node = nodes.setdefault(gid, Node(gid))
            rest = {ff: vv for ff, _, vv in inner[1:]}
            if (a, t) == (1, 4) and 2 in rest:
                node.type = NODE_TYPES.get(struct.unpack("<I", rest[2][1:5])[0], "unknown")
            elif (a, t) == (1, 5) and 2 in rest:
                node.name = _lp_string(rest[2])
            elif (a, t) == (1, 2):
                node.frames.append(self._frame(rest, len(node.frames), rmap))
        self._nodes = list(nodes.values())
        return self._nodes

    @staticmethod
    def _frame(rest: dict, index: int, rmap: dict) -> Frame:
        b3 = rest.get(3, b"")
        name = _lp_string(b3)
        matrix = None
        j = b3.find(b"\x09\x00\x00\x00\x81\x00\x00\x00\x01")
        if j >= 0 and len(b3) >= j + 9 + 128:
            m = np.array(struct.unpack_from("<16d", b3, j + 9)).reshape(4, 4)
            if np.allclose(m[3], [0, 0, 0, 1]):
                matrix = m
        refs = {}
        b5 = rest.get(5, b"")
        if len(b5) >= 8:
            cnt = struct.unpack_from("<I", b5, 4)[0]
            i = 8
            for _ in range(cnt):
                tid, ln = struct.unpack_from("<II", b5, i)
                i += 8
                gb = b5[i + 3:i + 19]
                i += ln
                if gb == bytes(16):
                    continue
                for k in _guid_keys(gb):
                    if k in rmap:
                        refs[CHANNELS.get(tid - 1000000, f"type{tid - 1000000}")] = rmap[k]
                        break
        return Frame(name, index, matrix, refs)

    def scans(self, include_raw: bool = False) -> list[Node]:
        kinds = ("Scan", "Raw data scan") if include_raw else ("Scan",)
        return [n for n in self.nodes() if n.type in kinds]

    def scan(self, name: str) -> Node:
        for n in self.scans():
            if n.name == name:
                return n
        raise KeyError(name)

    # -- frame payloads
    def frame_mesh(self, frame: Frame, world: bool = True):
        """(vertices float64 Nx3 in mm, triangles int32 Mx3). world=True applies the frame matrix."""
        key = frame.refs.get("geometry")
        if key is None:
            raise KeyError("frame has no geometry")
        verts, tris = parse_geometry(self.get(key))
        if world and frame.matrix is not None:
            verts = verts @ frame.matrix[:3, :3].T + frame.matrix[:3, 3]
        return verts, tris

    def frame_texture(self, frame: Frame, preview: bool = False) -> bytes | None:
        """Texture photo for the frame: a BMP file (1936x1216 on Leo) or, with preview=True, a DDS file."""
        key = frame.refs.get("texture_preview" if preview else "texture")
        return self.get(key) if key else None

    def geometry_info(self, frame: Frame) -> dict:
        """Vertex/triangle counts, centroid, bounding box and the device-side pose from the resource attrs."""
        key = frame.refs.get("geometry")
        a = self.get_attrs(key)
        out = {"vertices": a.get(2), "triangles": a.get(3)}
        if 11 in a:
            out["centroid"] = [struct.unpack("<f", v)[0] for _, _, v in pb_fields(a[11])]
        return out


def open_project(path: str) -> Project:
    """Accept a project folder (holding NAME.a3d and data/), the .a3d file, or the data/ folder itself."""
    p = os.path.abspath(path)
    if p.endswith(".a3d"):
        p = os.path.dirname(p)
    if os.path.isdir(os.path.join(p, "data")):
        p = os.path.join(p, "data")
    if not os.path.exists(os.path.join(p, "CURRENT")):
        raise FileNotFoundError(f"{p} is not an Artec project data folder (no CURRENT file)")
    cur = open(os.path.join(p, "CURRENT")).read().strip()
    if not os.path.exists(os.path.join(p, cur)):
        raise FileNotFoundError(
            f"{cur} is missing from {p}: the project was copied while Artec Studio had it open, or the copy is "
            "incomplete. Copy it again with Artec Studio closed (or use a zip made after closing it).")
    return Project(p)
