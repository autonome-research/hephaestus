# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Synthetic NONPATIENT leg-shaped scan generator (fixture tooling).

Generates ``leg-left.stl``: a closed, watertight, deliberately asymmetric
triangle mesh that merely *silhouettes* a leg cover — a tapered lofted tube
with a calf, a knee and a one-sided knee-pad bulge. It is authored geometry
from closed-form parameters; it is not, and never was, a scan of a person.
No patient data exists anywhere in this fixture, and no result measured
against this mesh is a clinical, fit, pressure, gait, load-bearing or
biocompatibility claim (MESH_INGEST.md §11.3): the scenario measures
**cosmetic shape similarity only**.

Determinism: vertices are exact float64 expressions of the constants below,
written as little-endian float32 STL; two runs produce byte-identical files.
The scenario test regenerates the mesh and asserts equality with the
committed fixture bytes, so the provenance chain (this script -> committed
file -> ``heph import add`` admission) is machine-checked.

Asymmetry: ring centres stay on the Z axis; the ONLY asymmetry is the
knee-pad bulge on the +X side (a ``max(0, cos θ)**4`` lobe of amplitude
``BULGE_MM`` at ``BULGE_Z_MM``). Mirroring the derived part across the YZ
plane therefore changes its measured distance to this scan by an amount an
independent oracle can predict, without any centreline drift contaminating
the arithmetic.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
from itertools import pairwise
from pathlib import Path
from typing import Final

__all__ = [
    "BULGE_MM",
    "BULGE_Z_MM",
    "HEIGHT_MM",
    "RINGS",
    "SEGMENTS",
    "analytic_facts",
    "build_mesh",
    "mirrored",
    "stl_bytes",
]

#: Leg tube height (mm): ankle ring at z=0, upper thigh ring at z=400.
HEIGHT_MM: Final[float] = 400.0
#: Ring pitch (mm): 41 rings.
RING_PITCH_MM: Final[float] = 10.0
RINGS: Final[int] = int(HEIGHT_MM / RING_PITCH_MM) + 1
#: Segments per ring.
SEGMENTS: Final[int] = 24

#: (z, rx, ry) control points, linearly interpolated between stations.
_PROFILE: Final[tuple[tuple[float, float, float], ...]] = (
    (0.0, 26.0, 23.0),  # ankle
    (100.0, 30.0, 27.0),  # lower calf
    (200.0, 38.0, 34.0),  # calf max
    (260.0, 34.0, 31.0),  # knee
    (400.0, 58.0, 52.0),  # upper thigh
)

#: One-sided knee-pad bulge: amplitude and centre height (mm), Gaussian width.
BULGE_MM: Final[float] = 10.0
BULGE_Z_MM: Final[float] = 260.0
_BULGE_SIGMA_Z: Final[float] = 30.0


def _radii(z: float) -> tuple[float, float]:
    """(rx, ry) at height z, piecewise-linear between the profile stations."""
    for (z0, rx0, ry0), (z1, rx1, ry1) in pairwise(_PROFILE):
        if z0 <= z <= z1:
            t = (z - z0) / (z1 - z0)
            return (rx0 + t * (rx1 - rx0), ry0 + t * (ry1 - ry0))
    raise ValueError(f"z {z} outside the profile")  # pragma: no cover


def _ring(z: float) -> list[tuple[float, float, float]]:
    """One ring's vertices, CCW about +Z, with the one-sided +X bulge."""
    rx, ry = _radii(z)
    bulge = BULGE_MM * math.exp(-(((z - BULGE_Z_MM) / _BULGE_SIGMA_Z) ** 2))
    out: list[tuple[float, float, float]] = []
    for j in range(SEGMENTS):
        theta = 2.0 * math.pi * j / SEGMENTS
        dx = bulge * max(0.0, math.cos(theta)) ** 4
        out.append((rx * math.cos(theta) + dx, ry * math.sin(theta), z))
    return out


def build_mesh() -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """``(vertices, triangles)`` of the watertight leg mesh (sphere topology).

    Vertex order: ring-major, then the bottom cap centre, then the top cap
    centre. Triangle winding is outward (side strips, then the two fans).
    """
    vertices: list[tuple[float, float, float]] = []
    for i in range(RINGS):
        vertices.extend(_ring(i * RING_PITCH_MM))
    bottom_c = len(vertices)
    vertices.append((0.0, 0.0, 0.0))
    top_c = len(vertices)
    vertices.append((0.0, 0.0, HEIGHT_MM))

    faces: list[tuple[int, int, int]] = []
    for i in range(RINGS - 1):
        lo, hi = i * SEGMENTS, (i + 1) * SEGMENTS
        for j in range(SEGMENTS):
            j1 = (j + 1) % SEGMENTS
            faces.append((lo + j, lo + j1, hi + j))
            faces.append((lo + j1, hi + j1, hi + j))
    for j in range(SEGMENTS):
        j1 = (j + 1) % SEGMENTS
        faces.append((bottom_c, j1, j))  # downward fan
        top = (RINGS - 1) * SEGMENTS
        faces.append((top_c, top + j, top + j1))  # upward fan
    return vertices, faces


def mirrored(
    vertices: list[tuple[float, float, float]], faces: list[tuple[int, int, int]]
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """The contralateral mesh: x -> -x with triangle winding flipped."""
    moved = [(-x, y, z) for x, y, z in vertices]
    flipped = [(a, c, b) for a, b, c in faces]
    return moved, flipped


def stl_bytes(
    vertices: list[tuple[float, float, float]], faces: list[tuple[int, int, int]]
) -> bytes:
    """Binary little-endian STL, float32 corners, computed facet normals."""
    out = bytearray(b"\x00" * 80)
    out += struct.pack("<I", len(faces))
    for a, b, c in faces:
        pa, pb, pc = vertices[a], vertices[b], vertices[c]
        ux, uy, uz = (pb[k] - pa[k] for k in range(3))
        vx, vy, vz = (pc[k] - pa[k] for k in range(3))
        nx, ny, nz = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
        norm = math.sqrt(nx * nx + ny * ny + nz * nz)
        if norm:
            nx, ny, nz = nx / norm, ny / norm, nz / norm
        out += struct.pack("<3f", nx, ny, nz)
        for corner in (pa, pb, pc):
            out += struct.pack("<3f", *corner)
        out += struct.pack("<H", 0)
    return bytes(out)


def analytic_facts() -> dict[str, object]:
    """Independent facts about the mesh, derived without any product code.

    ``bbox_mm`` is the exact min/max over ring vertices; ``volume_mm3`` is the
    signed-tetrahedron sum of the triangle soup (exact for this closed mesh up
    to float rounding); ``triangle_count`` and ``vertex_count`` are
    arithmetic. The scenario test asserts the product's measured facts against
    these numbers.
    """
    vertices, faces = build_mesh()
    xs = [v[0] for v in vertices]
    ys = [v[1] for v in vertices]
    zs = [v[2] for v in vertices]
    volume = 0.0
    for a, b, c in faces:
        pa, pb, pc = vertices[a], vertices[b], vertices[c]
        volume += (
            pa[0] * (pb[1] * pc[2] - pb[2] * pc[1])
            - pa[1] * (pb[0] * pc[2] - pb[2] * pc[0])
            + pa[2] * (pb[0] * pc[1] - pb[1] * pc[0])
        ) / 6.0
    data = stl_bytes(vertices, faces)
    return {
        "vertex_count": len(vertices),
        "triangle_count": len(faces),
        "bbox_mm": [max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)],
        "bbox_min_mm": [min(xs), min(ys), min(zs)],
        "bbox_max_mm": [max(xs), max(ys), max(zs)],
        "volume_mm3": volume,
        "stl_sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
        "stl_bytes": len(data),
    }


def main(argv: list[str] | None = None) -> int:
    """``make_leg_scan.py OUT.stl [--mirror] [--facts]`` — write the mesh."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--mirror",
        action="store_true",
        help="write the contralateral (YZ-mirrored) mesh instead",
    )
    parser.add_argument("--facts", action="store_true", help="print analytic facts as JSON")
    args = parser.parse_args(argv)
    vertices, faces = build_mesh()
    if args.mirror:
        vertices, faces = mirrored(vertices, faces)
    data = stl_bytes(vertices, faces)
    args.out.write_bytes(data)
    print(f"wrote {args.out} ({len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()})")
    if args.facts:
        print(json.dumps(analytic_facts(), sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
