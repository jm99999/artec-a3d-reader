# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 ArtecScanReader contributors
"""Register the scans of an Artec project with Open3D, without Artec Studio.

Two levels, matching how an Artec Leo records:
  1. pieces within a session ("Leo 1.1", "Leo 1.2", ... all belong to session "Leo 1") are registered to each
     other (the object didn't move during a session, so the floor helps);
  2. each other session is aligned onto a reference session using the object only (floor removed), so a part
     that moved between sessions (a stand, a lid, a door) doesn't spoil the fit, as long as most of the object
     stayed rigid.

    python register_scans.py PROJECT OUT [--reference "Leo 1"] [--frame-step 2] [--vertex-step 3] [--voxel 3]

Writes OUT/session_<name>.ply (merged clouds with normals, all in the reference session's coordinates, mm)
and OUT/transforms.json. Needs: pip install open3d (plus the a3d requirements).
"""
import argparse
import copy
import json
import os
import sys
import time

import numpy as np
import open3d as o3d

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from a3d import open_project  # noqa: E402
from a3d.cli import vertex_normals  # noqa: E402

reg = o3d.pipelines.registration
T0 = time.time()


def log(*a):
    print(f"[{time.time() - T0:7.1f}s]", *a, flush=True)


def piece_cloud(prj, scan, cache, fstep, vstep, vox):
    path = os.path.join(cache, scan.name.replace(" ", "_") + ".ply")
    if os.path.exists(path):
        return o3d.io.read_point_cloud(path)
    P, N = [], []
    for f in [f for f in scan.frames if "geometry" in f.refs and f.matrix is not None][::fstep]:
        v, t = prj.frame_mesh(f, world=True)
        if len(t):
            P.append(v[::vstep])
            N.append(vertex_normals(v, t)[::vstep])
    pc = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(np.concatenate(P)))
    pc.normals = o3d.utility.Vector3dVector(np.concatenate(N))
    pc = pc.voxel_down_sample(vox)
    o3d.io.write_point_cloud(path, pc)
    return pc


def prep(pc, vox):
    d = pc.voxel_down_sample(vox)
    d.estimate_normals(o3d.geometry.KDTreeSearchParamHybrid(radius=vox * 3, max_nn=30))
    return d


def icp(src, tgt, init, scales):
    T, res = init, None
    for vox, dist in scales:
        est = reg.TransformationEstimationPointToPlane(reg.TukeyLoss(k=dist / 2))
        res = reg.registration_icp(prep(src, vox), prep(tgt, vox), dist, T, est,
                                   reg.ICPConvergenceCriteria(max_iteration=80))
        T = res.transformation
    return T, res


def floor_split(pc):
    """Split off the floor: the biggest near-horizontal plane (Leo scan coordinates have +Z roughly up)."""
    rest, best = copy.deepcopy(pc), None
    for _ in range(4):
        if len(rest.points) < 1000:
            break
        (a, b, c, d), inl = rest.segment_plane(distance_threshold=8, ransac_n=3, num_iterations=3000)
        if abs(c) > 0.85 and (best is None or len(inl) > best[1]):
            best = ((np.array([a, b, c]), d), len(inl))
        rest = rest.select_by_index(inl, invert=True)
    if best is None:
        return pc, None, None
    (n, d), _ = best
    if n[2] < 0:
        n, d = -n, -d
    h = np.asarray(pc.points) @ n + d
    return pc.select_by_index(np.where(h > 20)[0]), (-d * n).tolist(), n.tolist()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("out")
    ap.add_argument("--reference", help="session to align the others onto (default: the largest)")
    ap.add_argument("--frame-step", type=int, default=2)
    ap.add_argument("--vertex-step", type=int, default=3)
    ap.add_argument("--voxel", type=float, default=3.0)
    a = ap.parse_args()
    os.makedirs(os.path.join(a.out, "pieces"), exist_ok=True)
    prj = open_project(a.project)
    sessions = {}
    for s in prj.scans():
        sessions.setdefault(s.name.rsplit(".", 1)[0], []).append(s)
    out = {"pieces": {}, "sessions": {}}
    models = {}
    for name, scans in sorted(sessions.items()):
        pcs = [(s.name, piece_cloud(prj, s, os.path.join(a.out, "pieces"), a.frame_step, a.vertex_step, a.voxel))
               for s in scans]
        order = sorted(range(len(pcs)), key=lambda i: -len(pcs[i][1].points))
        model = copy.deepcopy(pcs[order[0]][1])
        for i in order[1:]:
            pname, pc = pcs[i]
            T, res = icp(pc, model, np.eye(4), ((15, 60), (8, 25), (4, 10), (3, 5)))
            ok = res.fitness > 0.25
            out["pieces"][pname] = {"T": T.tolist(), "fitness": res.fitness, "rmse": res.inlier_rmse, "used": ok}
            model = (model + copy.deepcopy(pc).transform(T if ok else np.eye(4))).voxel_down_sample(a.voxel)
            log(name, pname, f"fitness={res.fitness:.3f} rmse={res.inlier_rmse:.2f}mm", "" if ok else "(kept scanner pose)")
        models[name] = model
    ref = a.reference or max(models, key=lambda k: len(models[k].points))
    ref_obj, ffloor, fup = floor_split(models[ref])
    out["sessions"][ref] = {"T": np.eye(4).tolist(), "floor_point": ffloor, "up": fup, "reference": True}
    tgt = prep(ref_obj, 10)
    tgt_f = reg.compute_fpfh_feature(tgt, o3d.geometry.KDTreeSearchParamHybrid(radius=50, max_nn=100))
    for name in models:
        if name == ref:
            continue
        obj, gfloor, gup = floor_split(models[name])
        src = prep(obj, 10)
        src_f = reg.compute_fpfh_feature(src, o3d.geometry.KDTreeSearchParamHybrid(radius=50, max_nn=100))
        cands = [reg.registration_ransac_based_on_feature_matching(
            src, tgt, src_f, tgt_f, True, 25, reg.TransformationEstimationPointToPoint(False), 3,
            [reg.CorrespondenceCheckerBasedOnEdgeLength(0.9), reg.CorrespondenceCheckerBasedOnDistance(25)],
            reg.RANSACConvergenceCriteria(2000000, 0.9999)).transformation for _ in range(3)]
        cs, ct = np.asarray(obj.points).mean(0), np.asarray(ref_obj.points).mean(0)
        for yaw in np.radians(np.arange(0, 360, 20)):   # gravity-aware fallback starts
            R = np.array([[np.cos(yaw), -np.sin(yaw), 0], [np.sin(yaw), np.cos(yaw), 0], [0, 0, 1]])
            T = np.eye(4); T[:3, :3] = R; T[:3, 3] = ct - R @ cs
            cands.append(T)
        best = max((icp(obj, ref_obj, c, ((20, 80), (10, 30))) for c in cands), key=lambda r: r[1].fitness)
        T, res = icp(obj, ref_obj, best[0], ((8, 20), (4, 8), (3, 5)))
        out["sessions"][name] = {"T": T.tolist(), "fitness": res.fitness, "rmse": res.inlier_rmse,
                                 "floor_point": gfloor, "up": gup}
        models[name].transform(T)
        log(name, "->", ref, f"fitness={res.fitness:.3f} rmse={res.inlier_rmse:.2f}mm")
    for name, m in models.items():
        o3d.io.write_point_cloud(os.path.join(a.out, f"session_{name.replace(' ', '')}.ply"), m)
    json.dump(out, open(os.path.join(a.out, "transforms.json"), "w"), indent=1)
    log("done")


if __name__ == "__main__":
    main()
