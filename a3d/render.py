# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 ArtecScanReader contributors
"""Quick-look rendering of point clouds with normals: z-buffered splats, no GPU or display needed."""
import numpy as np


def splat(P2, depth, val, px, shape, rgb=False):
    """Nearest point per pixel wins (2x2 splats). P2: Nx2 image-plane coords in mm (x right, y down);
    depth: N (smaller = nearer); val: N grey values or Nx3 colours. Returns an image with NaN background."""
    h, w = shape
    img = np.full((h, w, 3) if rgb else (h, w), np.nan)
    order = np.argsort(depth)
    ij = np.floor(P2[order] / px).astype(int)
    vv = val[order]
    flat = img.reshape(h * w, -1) if rgb else img.reshape(-1)
    for di in (0, 1):
        for dj in (0, 1):
            ii, jj = ij[:, 1] + di, ij[:, 0] + dj
            ok = (ii >= 0) & (ii < h) & (jj >= 0) & (jj < w)
            lin = ii[ok] * w + jj[ok]
            _, first = np.unique(lin, return_index=True)
            idx = lin[first]
            empty = np.isnan(flat[idx, 0] if rgb else flat[idx])
            flat[idx[empty]] = vv[ok][first][empty]
    return img


def camera(yaw_deg, pitch_deg, look=(0.0, -1.0, 0.0)):
    """Right/up/forward unit vectors for a camera looking along `look` (Z up), turned by yaw, tilted by pitch."""
    look = np.asarray(look, float)
    yaw, pitch = np.radians(yaw_deg), np.radians(pitch_deg)
    c, s = np.cos(yaw), np.sin(yaw)
    fwd = np.array([c * look[0] - s * look[1], s * look[0] + c * look[1], 0.0])
    fwd = fwd / np.linalg.norm(fwd) * np.cos(pitch) + np.array([0, 0, 1.0]) * np.sin(pitch)
    fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, [0, 0, 1.0])
    right /= np.linalg.norm(right)
    return right, np.cross(right, fwd), fwd


def shaded_view(P, N, right, up, fwd, px=2.0, colors=None):
    """Render points P (Nx3, mm) with normals N from a camera; returns an image array (grey or RGB)."""
    u, v, d = P @ right, P @ up, P @ fwd
    light = -fwd + 0.6 * up + 0.3 * right
    light /= np.linalg.norm(light)
    shade = 0.2 + 0.8 * np.abs(N @ light)
    P2 = np.stack([u - u.min(), v.max() - v], 1)
    shape = (int(P2[:, 1].max() / px) + 3, int(P2[:, 0].max() / px) + 3)
    if colors is None:
        return splat(P2, d, shade, px, shape)
    return splat(P2, d, np.asarray(colors) * shade[:, None], px, shape, rgb=True)
