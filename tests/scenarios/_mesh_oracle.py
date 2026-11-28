# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Independent finite point-to-triangle distance oracle for synthetic scan tests.

Distances are computed from local point/vertex differences, not expanded
world-coordinate squared norms (which cancel under translation). Each triangle
contributes three clamped segment candidates and, when noncollinear, a planar
projection candidate if it falls within the triangle. No angular cutoff turns
skinny nondegenerate triangles into their edges. Memory is bounded by tiles.
"""

from __future__ import annotations

import numpy as np


def _closest_points_on_triangles(
    points: np.ndarray, tri_a: np.ndarray, tri_b: np.ndarray, tri_c: np.ndarray
) -> np.ndarray:
    """Euclidean distances from each point to the union of triangle surfaces."""
    points = np.asarray(points, dtype=np.float64)
    a = np.asarray(tri_a, dtype=np.float64)
    b = np.asarray(tri_b, dtype=np.float64)
    c = np.asarray(tri_c, dtype=np.float64)
    ab, ac, bc = b - a, c - a, c - b
    normal = np.cross(ab, ac)
    normal_len = np.linalg.norm(normal, axis=1)
    out = np.full(len(points), np.inf)

    # 32 * 128 * 3 float64 = 96 KiB per vector temporary; no P*T*3
    # allocation across the entire mesh. Direct differences preserve nearby
    # distances even for a mesh translated far from the origin.
    for start in range(0, len(points), 32):
        p = points[start : start + 32]
        best = np.full(len(p), np.inf)
        for first in range(0, len(a), 128):
            sl = slice(first, first + 128)
            aa, bb, cc = a[sl], b[sl], c[sl]
            pa = p[:, None, :] - aa[None, :, :]
            pb = p[:, None, :] - bb[None, :, :]
            pc = p[:, None, :] - cc[None, :, :]

            def edge_distance2(displacement: np.ndarray, edge: np.ndarray) -> np.ndarray:
                length2 = np.einsum("tk,tk->t", edge, edge)
                along = np.einsum("ptk,tk->pt", displacement, edge)
                t = np.clip(along / np.where(length2 > 0, length2, 1), 0, 1)
                residual = displacement - t[:, :, None] * edge[None, :, :]
                return np.einsum("ptk,ptk->pt", residual, residual)

            d2 = np.minimum(
                edge_distance2(pa, ab[sl]),
                np.minimum(edge_distance2(pb, bc[sl]), edge_distance2(pc, -ac[sl])),
            )
            # Signed plane distance and projection. Edge half-planes are
            # invariant under orthogonal projection, since edges lie in the
            # plane; testing local pa/pb/pc directly avoids a Gram denominator
            # or arbitrary skinny-triangle threshold.
            n = normal[sl]
            length = normal_len[sl]
            unit = n / np.where(length[:, None] > 0, length[:, None], 1)
            signed = np.einsum("ptk,tk->pt", pa, unit)
            side_ab = np.einsum("ptk,tk->pt", np.cross(ab[sl], pa), n)
            side_bc = np.einsum("ptk,tk->pt", np.cross(bc[sl], pb), n)
            side_ca = np.einsum("ptk,tk->pt", np.cross(-ac[sl], pc), n)
            inside = (length[None, :] > 0) & (side_ab >= 0) & (side_bc >= 0) & (side_ca >= 0)
            d2 = np.minimum(d2, np.where(inside, signed * signed, np.inf))
            best = np.minimum(best, np.sqrt(d2.min(axis=1)))
        out[start : start + len(p)] = best
    return out


def point_mesh_distances(points: np.ndarray, vertices: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """Exact mathematical point-to-triangle distances at supplied finite points.

    Float64 arithmetic approximates the exact mathematical distances; this is
    not a continuous surface-to-surface Hausdorff bound.
    """
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    return _closest_points_on_triangles(
        np.asarray(points, dtype=np.float64),
        vertices[faces[:, 0]], vertices[faces[:, 1]], vertices[faces[:, 2]],
    )


def surface_samples(
    vertices: np.ndarray, faces: np.ndarray, count: int, *, seed: int
) -> np.ndarray:
    """Deterministic area-weighted uniform samples over the mesh surface."""
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    a, b, c = vertices[faces[:, 0]], vertices[faces[:, 1]], vertices[faces[:, 2]]
    areas = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    total = areas.sum()
    rng = np.random.RandomState(seed)
    pick = np.searchsorted(np.cumsum(areas) / total, rng.random_sample(count))
    pick = np.clip(pick, 0, len(faces) - 1)
    r1 = np.sqrt(rng.random_sample(count))
    r2 = rng.random_sample(count)
    u = 1.0 - r1
    v = r1 * (1.0 - r2)
    w = r1 * r2
    return u[:, None] * a[pick] + v[:, None] * b[pick] + w[:, None] * c[pick]
