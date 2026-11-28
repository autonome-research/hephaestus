# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Small analytic and exact-rational controls for the independent scan oracle."""

from __future__ import annotations

from fractions import Fraction as Q

import numpy as np
import pytest
from _mesh_oracle import point_mesh_distances


def _reference_distance2(point: tuple[int, int, int], vertices: list[tuple[int, int, int]]) -> Q:
    """Exact rational single-triangle reference, independent of vectorized oracle."""
    def dot(x, y):
        return sum(i * j for i, j in zip(x, y))

    def sub(x, y):
        return tuple(i - j for i, j in zip(x, y))

    a, b, c = (tuple(map(int, vertex)) for vertex in vertices)
    p = tuple(map(int, point))
    distances = []
    for u, v in ((a, b), (b, c), (c, a)):
        e = sub(v, u)
        rel = sub(p, u)
        length = dot(e, e)
        t = max(Q(0), min(Q(1), Q(dot(rel, e), length))) if length else Q(0)
        distances.append(sum((Q(rel[k]) - t * e[k]) ** 2 for k in range(3)))
    ab, ac, ap = sub(b, a), sub(c, a), sub(p, a)
    n = (ab[1] * ac[2] - ab[2] * ac[1],
         ab[2] * ac[0] - ab[0] * ac[2],
         ab[0] * ac[1] - ab[1] * ac[0])
    n2 = dot(n, n)
    if n2:
        # Exact barycentrics of orthogonal projection, with no angular cutoff.
        d00, d01, d11 = dot(ab, ab), dot(ab, ac), dot(ac, ac)
        d20, d21 = dot(ap, ab), dot(ap, ac)
        det = d00 * d11 - d01 * d01
        v = Q(d20 * d11 - d21 * d01, det)
        w = Q(d21 * d00 - d20 * d01, det)
        if v >= 0 and w >= 0 and v + w <= 1:
            distances.append(Q(dot(ap, n) ** 2, n2))
    return min(distances)


@pytest.mark.parametrize("vertices,point", [
    ([(0, 0, 0), (4, 0, 0), (0, 4, 0)], (1, 1, 3)),  # face
    ([(0, 0, 0), (4, 0, 0), (0, 4, 0)], (2, -2, 0)),  # edge
    ([(0, 0, 0), (4, 0, 0), (0, 4, 0)], (7, -3, 0)),  # vertex
    ([(0, 0, 0), (4, 0, 0), (8, 0, 0)], (5, 3, 2)),  # collinear
    ([(0, 0, 0), (0, 0, 0), (0, 0, 0)], (3, 4, 0)),  # point
    ([(0, 0, 0), (10_000_000_000, 0, 0), (10_000_000_000, 100, 0)],
     (7_500_000_000, 25, 3)),  # sin(angle) = 1e-8; face nearer than edges
    ([(0, 0, 0), (10_000_000_000, 0, 0), (10_000_000_000, 100, 0)],
     (7_500_000_000, -1, 3)),  # skinny: outside
    ([(0, 0, 0), (10_000_000_000, 0, 0), (10_000_000_000, 100, 0)],
     (10_000_000_001, 100, 2)),  # short BC edge; expanded |BC|² cancels
])
def test_against_rational(vertices, point):
    expected = float(_reference_distance2(point, vertices)) ** 0.5
    observed = point_mesh_distances(np.asarray([point]), np.asarray(vertices), np.array([[0, 1, 2]]))[0]
    assert observed == pytest.approx(expected, abs=1e-11, rel=1e-12)


def test_translation_and_edge_endpoints():
    v = np.array([[0, 0, 0], [4, 0, 0], [0, 4, 0]], dtype=float)
    p = np.array([[0, 0, 0], [4, 0, 0], [2, 0, 0], [0, 2, 0], [2, 2, 0], [1, 1, 3]], dtype=float)
    expected = [0, 0, 0, 0, 0, 3]
    for shift in ([0, 0, 0], [1e9, -1e9, 1e9]):
        actual = point_mesh_distances(p + shift, v + shift, [[0, 1, 2]])
        assert actual == pytest.approx(expected, abs=1e-12)

    skinny = np.array([[0, 0, 0], [10_000_000_000, 0, 0], [10_000_000_000, 100, 0]])
    probe = np.array([[7_500_000_000, 25, 3], [10_000_000_001, 100, 2]])
    reference = [float(_reference_distance2(tuple(x), list(map(tuple, skinny)))) ** .5 for x in probe]
    for shift in ([0, 0, 0], [1_000_000_000, -1_000_000_000, 1_000_000_000]):
        actual = point_mesh_distances(probe + shift, skinny + shift, [[0, 1, 2]])
        assert actual == pytest.approx(reference, abs=1e-11, rel=1e-12)
