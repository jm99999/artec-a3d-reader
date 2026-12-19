# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 ArtecScanReader contributors
"""Command line for the Artec project reader.

    python -m a3d info     PROJECT
    python -m a3d scans    PROJECT [--raw]
    python -m a3d export   PROJECT --scan "Leo 1.1" [--scan ...|--prefix "Leo 1."] -o out.ply
                           [--mesh] [--frame-step N] [--vertex-step N]
    python -m a3d textures PROJECT --scan "Leo 1.1" -o folder [--step N] [--preview]

For exploring a project this reader doesn't fully understand (another Artec Studio version, another scanner):

    python -m a3d keys     PROJECT [--cf default|attrs|header] [--grep TEXT] [--limit N]
    python -m a3d raw      PROJECT KEY [--cf default|attrs|header] [--depth N] [-o FILE]
"""
import argparse
import os
import sys
from collections import Counter

import numpy as np

from .reader import open_project, pb_dump, unwrap, wrapping


def write_ply(path, verts, normals=None, faces=None):
    """Binary little-endian PLY: float32 xyz (+ normals), optional int32 triangle faces."""
    verts = np.asarray(verts, np.float32)
    props = ["x", "y", "z"] + (["nx", "ny", "nz"] if normals is not None else [])
    data = verts if normals is None else np.hstack([verts, np.asarray(normals, np.float32)])
    with open(path, "wb") as fh:
        hdr = ["ply", "format binary_little_endian 1.0", f"element vertex {len(verts)}"]
        hdr += [f"property float {p}" for p in props]
        if faces is not None:
            hdr += [f"element face {len(faces)}", "property list uchar int vertex_indices"]
        fh.write(("\n".join(hdr + ["end_header"]) + "\n").encode())
        fh.write(np.ascontiguousarray(data, np.float32).tobytes())
        if faces is not None:
            rec = np.empty(len(faces), dtype=[("n", "u1"), ("i", "<i4", 3)])
            rec["n"], rec["i"] = 3, faces
            fh.write(rec.tobytes())


def vertex_normals(v, t):
    fn = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
    vn = np.zeros_like(v)
    for k in range(3):
        np.add.at(vn, t[:, k], fn)
    return vn / (np.linalg.norm(vn, axis=1, keepdims=True) + 1e-12)


def cmd_info(prj, args):
    d = prj.description()
    nodes = prj.nodes()
    print("application:", d["application"])
    print("nodes by type:", dict(Counter(n.type for n in nodes)))
    for n in nodes:
        if n.type == "Group":
            print("group:", n.name)
    scans = prj.scans()
    print(f"scans: {len(scans)}, frames with geometry: "
          f"{sum(1 for s in scans for f in s.frames if 'geometry' in f.refs)}")


def cmd_scans(prj, args):
    print(f"{'name':40s} {'type':14s} {'frames':>7s} {'geometry':>9s} {'texture':>8s}")
    for n in prj.scans(include_raw=args.raw):
        geo = sum(1 for f in n.frames if "geometry" in f.refs)
        tex = sum(1 for f in n.frames if "texture" in f.refs)
        print(f"{n.name or '?':40s} {n.type:14s} {len(n.frames):7d} {geo:9d} {tex:8d}")


def _selected(prj, args):
    scans = prj.scans()
    if args.prefix:
        sel = [s for s in scans if (s.name or "").startswith(args.prefix)]
    else:
        sel = [s for s in scans if s.name in (args.scan or [])]
    if not sel:
        sys.exit("no scans matched; run `scans` to list names")
    return sel


def cmd_export(prj, args):
    V, N, F, off = [], [], [], 0
    for s in _selected(prj, args):
        frames = [f for f in s.frames if "geometry" in f.refs][::args.frame_step]
        for f in frames:
            v, t = prj.frame_mesh(f, world=True)
            if len(t) == 0:
                continue
            n = vertex_normals(v, t)
            if args.mesh:
                V.append(v); N.append(n); F.append(t + off); off += len(v)
            else:
                V.append(v[::args.vertex_step]); N.append(n[::args.vertex_step])
        print(f"{s.name}: {len(frames)} frames", file=sys.stderr)
    write_ply(args.output, np.concatenate(V), np.concatenate(N), np.concatenate(F) if args.mesh else None)
    print(f"wrote {args.output} ({sum(len(v) for v in V):,} vertices)", file=sys.stderr)


def cmd_textures(prj, args):
    os.makedirs(args.output, exist_ok=True)
    s = _selected(prj, args)[0]
    n = 0
    poses = {}
    for f in [f for f in s.frames if ("texture_preview" if args.preview else "texture") in f.refs][::args.step]:
        data = prj.frame_texture(f, preview=args.preview)
        ext = ".dds" if args.preview else ".bmp"
        fname = f"{(f.name or str(f.index)).replace(' ', '_')}{ext}"
        with open(os.path.join(args.output, fname), "wb") as fh:
            fh.write(data)
        if f.matrix is not None:
            poses[fname] = f.matrix.tolist()
        n += 1
    import json
    with open(os.path.join(args.output, "poses.json"), "w") as fh:
        json.dump({"scan": s.name, "units": "mm",
                   "meaning": "4x4 row-major frame->scan matrix of the geometry frame taken with this photo. The colour "
                              "camera sits slightly offset from the depth camera (calibration not decoded), so treat it "
                              "as an approximate camera pose, e.g. as a prior for photogrammetry.",
                   "poses": poses}, fh, indent=1)
    print(f"wrote {n} images and poses.json to {args.output}", file=sys.stderr)


def cmd_keys(prj, args):
    n = 0
    for k in prj.keys(args.cf):
        if args.grep and args.grep not in k:
            continue
        print(k)
        n += 1
        if args.limit and n >= args.limit:
            print(f"... stopped at --limit {args.limit}", file=sys.stderr)
            break
    print(f"{n} keys in column family '{args.cf}'", file=sys.stderr)


def cmd_raw(prj, args):
    key = args.key
    if args.cf != "default" and not key.endswith(":" + args.cf):
        key += ":" + args.cf                      # attrs and header keys are '<key>:attrs' / '<key>:header'
    stored = prj.get_stored(key, args.cf)
    w = wrapping(stored)
    print(f"key {key!r} in '{args.cf}': {w['stored_bytes']} bytes stored; "
          + (f"PHOB flag {w['flag']}, declared size {w['declared_size']}; " if w["phob"] else "no PHOB header; ")
          + ("zstd-compressed" if w["zstd"] else "not compressed"))
    if w["flag"] == 3:
        print("flag 3 = encrypted (HD raw data). Nothing more can be shown.")
        return
    body = unwrap(stored)
    print(f"payload {len(body)} bytes; starts {body[:16].hex()}")
    if args.output:
        with open(args.output, "wb") as fh:
            fh.write(body)
        print(f"wrote the payload to {args.output}")
        return
    if body[:2] == b"BM":
        print("looks like a BMP image (a texture photo); use `textures` or `raw -o file.bmp`")
    elif body[:4] == b"DDS ":
        print("looks like a DDS image (a texture preview)")
    else:
        print("\n".join(pb_dump(body, depth=args.depth)))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="a3d", description="Read Artec Studio projects without Artec Studio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("info", "scans", "export", "textures", "keys", "raw"):
        sp = sub.add_parser(name)
        sp.add_argument("project")
        if name in ("keys", "raw"):
            sp.add_argument("--cf", default="default", choices=("default", "attrs", "header"), help="column family")
        if name == "keys":
            sp.add_argument("--grep", help="only keys containing this text")
            sp.add_argument("--limit", type=int, default=0, help="stop after this many keys")
        if name == "raw":
            sp.add_argument("key", help="a key as printed by `keys`, e.g. projectDesc.aspj or {GUID}")
            sp.add_argument("--depth", type=int, default=3, help="how deep to decode nested protobuf")
            sp.add_argument("-o", "--output", help="write the unwrapped payload to this file instead of dumping it")
        if name == "scans":
            sp.add_argument("--raw", action="store_true", help="also list HD raw data scans")
        if name in ("export", "textures"):
            sp.add_argument("--scan", action="append", help="scan name (repeatable)")
            sp.add_argument("--prefix", help="all scans whose name starts with this, e.g. 'Leo 1.'")
            sp.add_argument("-o", "--output", required=True)
        if name == "export":
            sp.add_argument("--mesh", action="store_true", help="keep triangles (large) instead of points")
            sp.add_argument("--frame-step", type=int, default=1)
            sp.add_argument("--vertex-step", type=int, default=1)
        if name == "textures":
            sp.add_argument("--step", type=int, default=1)
            sp.add_argument("--preview", action="store_true")
    args = ap.parse_args(argv)
    prj = open_project(args.project)
    {"info": cmd_info, "scans": cmd_scans, "export": cmd_export, "textures": cmd_textures,
     "keys": cmd_keys, "raw": cmd_raw}[args.cmd](prj, args)


if __name__ == "__main__":
    main()
