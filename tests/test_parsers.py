# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 ArtecScanReader contributors
"""Checks of the binary parsers against hand-built data that follows FORMAT.md.

These do not need an Artec project. They prove the code agrees with the written format, not that the written
format is right for your project: for that, run `python -m a3d info` and `scans` on real data.

    python -m pytest tests            (or: python tests/test_parsers.py)
"""
import os
import struct
import sys
import uuid

import numpy as np
import zstandard

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from a3d import parse_geometry, pb_dump, pb_fields, unwrap, wrapping  # noqa: E402
from a3d.reader import Project, _artec_count, _lp_string  # noqa: E402


def enc_count(n):
    """The compact count of FORMAT.md, written the other way round."""
    if n < 0x80:
        return bytes([n])
    if n < 0x4000:
        return bytes([0x80 | (n >> 8), n & 0xFF])
    hi, lo = n >> 16, n & 0xFFFF
    return bytes([0xC0 | (hi >> 8), hi & 0xFF, lo & 0xFF, lo >> 8])


def varint(n):
    out = b""
    while True:
        b7, n = n & 0x7F, n >> 7
        out += bytes([b7 | (0x80 if n else 0)])
        if not n:
            return out


def pb(field, wiretype, payload):
    key = varint((field << 3) | wiretype)
    return key + (varint(len(payload)) + payload if wiretype == 2 else payload)


def test_compact_count_round_trip():
    for n in (0, 5, 0x7F, 0x80, 300, 0x3FFF, 0x4000, 16600, 29600, 65535, 65536, 100000, 1234567):
        b = enc_count(n) + b"\xAA"
        got, i = _artec_count(b, 0)
        assert got == n and i == len(b) - 1, (n, got, i)


def test_unwrap_plain_phob_and_zstd():
    body = b"hello artec " * 50
    assert unwrap(body) == body
    assert unwrap(b"PHOB" + struct.pack("<IQB", 0, len(body), 0) + body) == body
    # a zstd frame written by a streaming compressor carries no content size, like the ones in real projects
    c = zstandard.ZstdCompressor().compressobj()
    frame = c.compress(body) + c.flush()
    stored = b"PHOB" + struct.pack("<IQB", 1, len(body), 0) + frame
    assert unwrap(stored) == body
    w = wrapping(stored)
    assert w["phob"] and w["flag"] == 1 and w["declared_size"] == len(body) and w["zstd"]


def test_unwrap_refuses_encrypted():
    try:
        unwrap(b"PHOB" + struct.pack("<IQB", 3, 10, 0) + b"\x00" * 10)
    except ValueError as err:
        assert "encrypted" in str(err)
    else:
        raise AssertionError("flag 3 should raise")


def test_geometry_blob():
    verts = np.array([[0, 0, 500], [10, 0, 500], [0, 10, 505], [10, 10, 505.5]], np.float32)
    tris = np.array([[0, 1, 2], [1, 3, 2]], np.int32)
    blob = enc_count(len(verts)) + b"".join(b"\x01" + v.tobytes() for v in verts)
    blob += enc_count(len(tris)) + b"".join(b"\x01" + t.tobytes() for t in tris) + bytes(5)
    v, t = parse_geometry(blob)
    assert v.shape == (4, 3) and np.allclose(v, verts)
    assert t.shape == (2, 3) and (t == tris).all()


def test_geometry_blob_with_many_vertices():
    n = 16600                                   # a typical Leo frame; needs the four-byte count
    verts = np.random.default_rng(0).random((n, 3)).astype(np.float32)
    rec = np.empty(n, dtype=[("f", "u1"), ("xyz", "<f4", 3)])
    rec["f"], rec["xyz"] = 1, verts
    blob = enc_count(n) + rec.tobytes() + enc_count(0) + bytes(5)
    v, t = parse_geometry(blob)
    assert len(v) == n and len(t) == 0 and np.allclose(v, verts)


def test_protobuf_wire_and_dump():
    msg = pb(1, 0, varint(150)) + pb(2, 2, b"Artec phobos project") + pb(3, 5, struct.pack("<f", 1.5)) \
        + pb(4, 1, struct.pack("<d", 2.5)) + pb(5, 2, pb(1, 0, varint(7)))
    fs = pb_fields(msg)
    assert [(f, wt) for f, wt, _ in fs] == [(1, 0), (2, 2), (3, 5), (4, 1), (5, 2)]
    assert fs[0][2] == 150 and fs[1][2] == b"Artec phobos project"
    text = "\n".join(pb_dump(msg))
    assert "varint 150" in text and "Artec phobos project" in text and "message" in text


def test_length_prefixed_string():
    assert _lp_string(b"\x00\x01" + struct.pack("<I", 8) + b"\x07Leo 1.1" + b"\x00\x00") == "Leo 1.1"
    assert _lp_string(b"\x00\x00\x00\x00") is None


def test_frame_record():
    """A frame record as FORMAT.md describes it: name and pose in field 3, typed references in field 5."""
    m = np.eye(4)
    m[:3, 3] = [100.0, -20.0, 950.0]
    f3 = struct.pack("<I", 8) + b"\x07Frame 0" + b"\x09\x00\x00\x00\x81\x00\x00\x00\x01" + struct.pack("<16d", *m.ravel())
    geo, tex = uuid.uuid4(), uuid.uuid4()
    refs = [(1000001, geo.bytes_le), (1000002, tex.bytes_le), (1000009, bytes(16))]     # the third one is empty
    f5 = struct.pack("<II", 1, len(refs)) + b"".join(struct.pack("<II", tid, 19) + b"\x01\x01\x01" + g for tid, g in refs)
    rmap = {"{" + str(geo).upper() + "}": "{AAAA}.res", "{" + str(tex).upper() + "}": "{BBBB}.res"}
    fr = Project._frame({3: f3, 5: f5}, 0, rmap)
    assert fr.name == "Frame 0"
    assert np.allclose(fr.matrix, m)
    assert fr.refs == {"geometry": "{AAAA}.res", "texture": "{BBBB}.res"}


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
