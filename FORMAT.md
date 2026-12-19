# Artec Studio project format (as found in Artec Studio 16)

Reverse engineered in November 2026 from one project: an Artec Leo project imported into Artec Studio 16 and
saved there (24 scans, about 11,000 geometry frames, 19 GB). Everything here was checked against that project.
Other versions, other scanners, and objects this project didn't contain (fused models, CAD objects,
measurements) may differ. Where something is a guess, it says so.

This document was written by an AI coding agent as it decoded the format. `docs/DECODING-NOTES.md` tells how
each part was found and checked. `python -m a3d keys PROJECT` and `python -m a3d raw PROJECT KEY` show the raw
contents of any project, which is the way to compare yours with what is described here.

## Files on disk

```
myproject/
  myproject.a3d        44 bytes: a pointer, "data" + "projectDesc.aspj"
  data/                a RocksDB database (written by RocksDB 6.19.3)
    CURRENT            names the live MANIFEST-nnnnnn
    MANIFEST-nnnnnn    the database's index of files. Without it the project can't be opened.
    *.sst              the data
    OPTIONS-*, LOG, IDENTITY, LOCK, nnnnnn.log, recoveryData
```

**Copy projects only while Artec Studio is closed.** Windows Explorer silently skipped the open `MANIFEST`,
the write-ahead log, and the newest `.sst` files when the folder was copied while Artec Studio had the project
open. A zip made after closing Artec Studio was complete. `open_project()` checks for this.

## The database

Three column families. All values in all of them use the same wrapping.

| Column family | Keys | Holds |
|---|---|---|
| `default` | `projectDesc.aspj`, `{GUID}`, `{GUID}.res` | the project description, objects, and binary resources |
| `attrs` | `<key>:attrs` | a small protobuf of attributes for each key (sizes, counts, bounding boxes, poses) |
| `header` | `<key>:header` | a 17-byte PHOB header only |

**Value wrapping.** A value either starts with a 17-byte header or doesn't:

```
"PHOB"  u32 flag  u64 uncompressed_size  u8 0     then the payload
flag 0 = stored as is, 1 = zstd-compressed, 3 = encrypted (Leo HD raw data, unreadable)
```

A payload starting with `28 B5 2F FD` is a zstd frame. Many frames don't record their content size, so use a
streaming decompressor.

Almost everything inside is **protobuf** (no schema available; decode the wire format). Strings are UTF-8.
GUIDs appear either as text, `{XXXXXXXX-XXXX-...}`, or as 16 raw bytes. The raw bytes are in Windows
(little-endian) order, so use `uuid.UUID(bytes_le=...)`.

## Objects

`projectDesc.aspj` (protobuf, not compressed):
- `1.3` = "Artec phobos project"
- `1.8` = the object type table: 0 Undefined, 1 Scan, 2 Model, 3 Point cloud, 4 CAD object, 5 Group,
  6–9 measurements, 10 Targets cloud, 11 Photos, 12 Raw data scan
- `2` = the list of tree nodes (16-byte ids), `3` and `4` = keys of two root objects.

Top-level `{GUID}` objects in this project:

| Object | Recognise it by | What it is |
|---|---|---|
| Scene | field 8 = "Artec Studio 16", field 6 = "Import Leo project", about 28,000 field-1 entries | the scene tree as a property table |
| Import map | field 4 = "Import Leo project", many field-5 entries | maps frame-data GUID to `{GUID}.res` resource key |
| Texture sets | many field-4 entries `{1: "{GUID}.res", 2: 2}` | lists of texture and feature resources (two identical copies here) |
| Tree stubs | 175 bytes, contain "default" | small links to the scene object |

### The scene property table

Each field-1 entry is `{1: {1: fixed32 a}, 2: {1: fixed32 t}, 3: {1: {1: node_id(16 bytes)}, 2.., 3.., ...}}`.
The `(a, t)` pair says which property:

| (a, t) | Meaning |
|---|---|
| (1, 4) | node type: payload field 2 = `0D` + u32 type id (from the table above) |
| (1, 5) | node name and scanner info. Strings are `u32 (n+1)`, `u8 n`, then n chars, e.g. "Leo 1.1" |
| (1, 2) | **one entry per frame** (see below) |
| (1, 1) | one per frame, in step with (1,2): the frame index plus a type tag |
| (1, 7), (2, 2), (2, 5) | not decoded (flags, visibility) |

In this project the nodes were: one group per Leo project (named as it was on the scanner), one group
per scanning session ("Leo scans 1", 2, 3), and per session several pieces "Leo N.k". The Leo starts a new piece
whenever scanning pauses or tracking is lost. Each piece appears twice: as a **Scan** (type 1), which has
geometry, and as a **Raw data scan** (type 12), which has encrypted HD data.

### A frame record ((1,2) entry)

- **Field 3**: the frame name ("Frame 0"), a display colour, and the **frame pose**: 16 doubles
  (row-major 4×4) right after the bytes `09 00 00 00 81 00 00 00 01`. It maps the frame's vertices into the
  scan's coordinate system, in millimetres. Scan coordinates from a Leo are roughly gravity-aligned with **+Z
  up**.
- **Field 4**: a second 4×4 matrix, identity here.
- **Field 5**: typed references, `u32 1, u32 count`, then for each `u32 type_id, u32 19, 01 01 01,
  16-byte GUID`. The GUID is looked up in the import map to get the resource key. Types (type id − 1000000):

| Type | Resource | Contents |
|---|---|---|
| 1 | geometry | the frame mesh (below) |
| 2 | texture | a complete **BMP file**, 1936×1216×24 bit (the Leo's colour camera) |
| 4 | texture preview | a DDS file, 968×608, BC3 compressed |
| 8 | features | protobuf list of 2D feature points (two floats plus a 32-byte binary descriptor), used for texture registration |
| 9 | raw HD | PHOB flag 3, encrypted, about 4.7 MB each. Not decodable; only Artec's HD reconstruction uses these |
| 10 | (always empty here) | |

A null GUID (16 zero bytes) means the channel is empty for that frame.

## Geometry resource (`{GUID}.res`, type 1)

The attrs give `2` = vertex count, `3` = triangle count, `11` = centroid (3 floats), `12` = bounding box,
`13` = a device-side pose (a 3×4 float matrix). That pose is *not* the one that registers frames together; use
the frame record's matrix.

The body (after zstd) is:

```
count  V                       compact count (below)
V x { u8 flag(=1), f32 x, f32 y, f32 z }        vertices, mm, in scanner coordinates (z = distance, ~300-1000)
count  T
T x { u8 flag(=1), i32 a, i32 b, i32 c }        triangles, indices into the vertex list
5 zero bytes                                      (probably empty normal/uv lists)
```

**Compact count**: if the first byte is below 0x80 it is the value. `10xxxxxx b1` gives `(x << 8) | b1`.
`11xxxxxx b1 b2 b3` gives `(((x << 8) | b1) << 16) | b2 | (b3 << 8)`. This was checked against the attrs
counts for every frame.

A typical Leo frame has about 16,600 vertices and 29,600 triangles.

## What is not decoded

- Fused models, point-cloud objects, CAD objects and measurements: none were in this project.
- Registration state (whether a scan was globally registered) and the per-scan error values.
- Texture-to-geometry calibration (which pixel each vertex sees). The textures are there, but mapping them
  onto vertices needs the camera intrinsics and extrinsics, which haven't been located.
- HD raw data: encrypted by design.
