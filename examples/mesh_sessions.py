# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 ArtecScanReader contributors
"""Dense point clouds and Poisson surface meshes for each session, using transforms from register_scans.py.

    python mesh_sessions.py PROJECT REGISTERED_DIR OUT [--voxel 1.5] [--depth 11] [--frame-step 1]

For every piece: all frames, all vertices, normals oriented toward the scanner, voxel-averaged; transformed by
the piece->session and session->reference transforms in REGISTERED_DIR/transforms.json. Writes per session:
  OUT/dense_<session>.ply   oriented points (mm, reference coordinates)
  OUT/mesh_<session>.ply    Poisson mesh, trimmed where the scan had no support
Needs open3d.
"""
import argparse
import json
import os
import sys
import time

import numpy as np
import open3d as o3d

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from a3d import open_project  # noqa: E402
from a3d.cli import vertex_normals  # noqa: E402

T0 = time.time()


def log(*a):
    print(f"[{time.time() - T0:7.1f}s]", *a, flush=True)


def dense_piece(prj, scan, vox, fstep, chunk=150):
    acc = o3d.geometry.PointCloud()
    buf_p, buf_n = [], []
    frames = [f for f in scan.frames if "geometry" in f.refs and f.matrix is not None][::fstep]
    for k, f in enumerate(frames):
        v, t = prj.frame_mesh(f, world=False)
        if len(t) == 0:
            continue
        n = vertex_normals(v, t)
        flip = np.einsum("ij,ij->i", n, -v) < 0          # face the scanner (it sits at the frame origin)
        n[flip] *= -1
        R, tr = f.matrix[:3, :3], f.matrix[:3, 3]
        buf_p.append((v @ R.T + tr).astype(np.float32))
        buf_n.append((n @ R.T).astype(np.float32))
        if len(buf_p) >= chunk or k == len(frames) - 1:
            pc = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(np.concatenate(buf_p).astype(np.float64)))
            pc.normals = o3d.utility.Vector3dVector(np.concatenate(buf_n).astype(np.float64))
            acc += pc.voxel_down_sample(vox)
            acc = acc.voxel_down_sample(vox)
            buf_p, buf_n = [], []
    acc.normalize_normals()
    return acc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("registered")
    ap.add_argument("out")
    ap.add_argument("--voxel", type=float, default=1.5)
    ap.add_argument("--depth", type=int, default=11)
    ap.add_argument("--frame-step", type=int, default=1)
    ap.add_argument("--trim", type=float, default=0.03, help="drop this quantile of lowest-support vertices")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    J = json.load(open(os.path.join(a.registered, "transforms.json")))
    sess_key = "sessions" if "sessions" in J else "groups"
    prj = open_project(a.project)
    sessions = {}
    for s in prj.scans():
        sessions.setdefault(s.name.rsplit(".", 1)[0], []).append(s)
    for name, scans in sorted(sessions.items()):
        key = name.replace(" ", "")
        Tg = np.array(J[sess_key].get(name, J[sess_key].get(key, {"T": np.eye(4).tolist()}))["T"])
        merged = o3d.geometry.PointCloud()
        for s in scans:
            info = J["pieces"].get(s.name, {"T": np.eye(4).tolist()})
            used = info.get("used", info.get("used_icp", True))
            Tp = np.array(info["T"]) if used else np.eye(4)
            pc = dense_piece(prj, s, a.voxel, a.frame_step)
            pc.transform(Tg @ Tp)
            merged += pc
            merged = merged.voxel_down_sample(a.voxel)
            log(name, s.name, "points so far", len(merged.points))
        merged.normalize_normals()
        o3d.io.write_point_cloud(os.path.join(a.out, f"dense_{key}.ply"), merged)
        mesh, dens = o3d.geometry.TriangleMesh.create_from_point_cloud_poisson(merged, depth=a.depth, scale=1.1)
        dens = np.asarray(dens)
        mesh.remove_vertices_by_mask(dens < np.quantile(dens, a.trim))
        # drop surface farther than 3 voxels from any scanned point (Poisson fills open areas)
        from scipy.spatial import cKDTree
        dist, _ = cKDTree(np.asarray(merged.points)).query(np.asarray(mesh.vertices), workers=-1)
        far = dist > 3 * a.voxel
        mesh.remove_vertices_by_mask(far)
        mesh.remove_unreferenced_vertices()
        mesh.compute_vertex_normals()
        o3d.io.write_triangle_mesh(os.path.join(a.out, f"mesh_{key}.ply"), mesh)
        log(name, "mesh", len(mesh.vertices), "vertices", len(mesh.triangles), "triangles")


if __name__ == "__main__":
    main()
