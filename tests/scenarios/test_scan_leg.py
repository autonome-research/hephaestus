# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Scenario 2: synthetic NONPATIENT leg-shaped scan -> mirrored cosmetic cover.

The product path under test: ``heph import add --units mm`` admits the
committed mesh file (real file input, confined ingress); the seeded
``import_mesh`` + ``mesh_to_solid`` part builds; ``heph scan`` reports file
facts; a fixture-authored contralateral part mirrors the sewn solid;
``heph scan check`` measures the geometric distance both ways.

Scope honesty (MESH_INGEST.md §11.3): this measures COSMETIC SHAPE SIMILARITY
of editable geometry against a synthetic mesh that was never a person. It is
not a clinical prosthetic prescription and evidences nothing about patient
fit, pressure, gait, load-bearing safety or biocompatibility. A functional
load-bearing prosthesis is outside scope.

Independence: expectations come from ``make_leg_scan.analytic_facts`` (closed
form) and from ``_mesh_oracle`` (exact numpy point-to-triangle distances over
the committed mesh) — never from product measurement code.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from typing import Any

import numpy as np
import pytest
from _helpers import FIXTURES, build_part, init_project, project_cwd, run_cli

SCAN_FIXTURES = FIXTURES / "scan"
LEG_STL = SCAN_FIXTURES / "leg-left.stl"

#: sha256 of the committed mesh; the generator must reproduce it byte-exactly.
COMMITTED_SHA256 = "5bdd00484c7da439d12f7ffd7ef00375f5d19df3a5bc9434850511ba2c804596"

MIRRORED_PART_SCRIPT = (
    "# Fixture-authored contralateral part: the same admitted scan, sewn and\n"
    "# mirrored across the YZ plane. Cosmetic appearance geometry only.\n"
    'scan = import_mesh("leg-left.stl", units="mm")\n'
    'left = mesh_to_solid(scan, intent="measurement_target")\n'
    "part.geometry = mirror(left, about=Plane.YZ)\n"
)


def test_committed_mesh_regenerates_byte_identically() -> None:
    """Provenance chain: generator -> committed file, checked by hash."""
    import make_leg_scan as gen

    vertices, faces = gen.build_mesh()
    regenerated = gen.stl_bytes(vertices, faces)
    committed = LEG_STL.read_bytes()
    assert regenerated == committed
    assert hashlib.sha256(committed).hexdigest() == COMMITTED_SHA256
    facts = gen.analytic_facts()
    assert facts["triangle_count"] == 1968
    assert facts["stl_sha256"] == f"sha256:{COMMITTED_SHA256}"


@pytest.fixture(scope="module")
def scan_project(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """The built two-part project, once for the whole module."""
    root = init_project(tmp_path_factory.mktemp("scan") / "proj")
    with project_cwd(root):
        code, _out, err = run_cli(
            "import", "add", str(LEG_STL), "--units", "mm", "--part", "leg_cover_left"
        )
        assert code == 0, err
        assert (root / "imports" / "leg-left.stl").is_file()
        # The seeded Stage 12 script is the real ingress contract.
        seeded = (root / "parts" / "leg_cover_left.py").read_text(encoding="utf-8")
        assert seeded == (
            'scan = import_mesh("leg-left.stl", units="mm")\n'
            'part.geometry = mesh_to_solid(scan, intent="measurement_target")\n'
        )
        (root / "parts" / "leg_cover_right.py").write_text(MIRRORED_PART_SCRIPT, encoding="utf-8")
    started = time.monotonic()
    left = build_part(root, "leg_cover_left")
    print(f"scan-stage build-left {time.monotonic()-started:.3f}s", file=sys.stderr, flush=True)
    started = time.monotonic()
    right = build_part(root, "leg_cover_right")
    print(f"scan-stage build-right {time.monotonic()-started:.3f}s", file=sys.stderr, flush=True)
    return {"root": root, "left": left, "right": right}


def test_scan_facts_match_independent_analytics(scan_project: dict[str, Any]) -> None:
    """``heph scan`` facts vs the closed-form mesh arithmetic."""
    import make_leg_scan as gen

    analytic = gen.analytic_facts()
    root = scan_project["root"]
    with project_cwd(root):
        code, out, err = run_cli("scan", "leg-left.stl", "--units", "mm", "--json")
    assert code == 0, err
    facts = json.loads(out)
    assert facts["units_declared"] == "mm"
    assert facts["triangle_count"] == analytic["triangle_count"]
    assert facts["watertight_at_weld_tol"] is True
    assert facts["euler_characteristic"] == 2
    assert facts["bbox_mm"] == pytest.approx(analytic["bbox_mm"], abs=1e-5)
    # float32 STL rounding: the tessellated volume differs from the exact
    # float64 sum well under 1e-6 relative.
    assert facts["tessellated_volume_mm3"] == pytest.approx(
        analytic["volume_mm3"], rel=1e-8, abs=0.01
    )
    assert facts["quality"]["boundary_edge_count"] == 0
    assert facts["quality"]["nonmanifold_edge_count"] == 0


def test_mirrored_cosmetic_comparison_against_independent_oracle(
    scan_project: dict[str, Any],
) -> None:
    """Unmirrored matches the scan; mirrored deviates by the authored bulge.

    Both directions use independent numpy point-to-triangle distance arithmetic.
    Direction B reuses the product's deterministic B-rep sample LOCATIONS so
    that its finite-grid mean and maximum have the same mathematical domain;
    it does not reuse the product's distance calculation or reported values.
    """
    import make_leg_scan as gen
    from _mesh_oracle import point_mesh_distances
    from hephaestus.core.executor.artifact_geometry import load_brep_shape
    from hephaestus.core.project_store.layout import load_project, open_store
    from hephaestus.core.project_store.publication import Publisher
    from hephaestus.core.project_store.store import blob_hash_of_ref
    from hephaestus.geom.compare import _surface_samples

    root = scan_project["root"]
    # Mirror preserves volume exactly: the two builds' metrics agree.
    assert scan_project["left"]["metrics"]["volume_mm3"] == pytest.approx(
        scan_project["right"]["metrics"]["volume_mm3"], rel=0, abs=1e-6
    )

    vertices, faces = gen.build_mesh()
    # The comparison ingests the FILE, whose corners are float32-rounded.
    v32 = np.asarray(vertices, dtype=np.float64).astype(np.float32).astype(np.float64)
    faces_arr = np.asarray(faces)
    mverts, mfaces = gen.mirrored(list(map(tuple, v32)), faces)
    mverts_arr = np.asarray(mverts, dtype=np.float64)
    mfaces_arr = np.asarray(mfaces)

    # Oracle A: every scan vertex -> mirrored mesh surface (exact triangles).
    # The product's scan->part direction measures vertex-to-FACE distance
    # (surface, not solid semantics — verified against OCP during fixture
    # development: interior vertices keep their wall distance).
    started = time.monotonic()
    dist_a = point_mesh_distances(v32, mverts_arr, mfaces_arr)
    print(f"scan-stage oracle-A {time.monotonic()-started:.3f}s points={len(v32)} triangles={len(mfaces_arr)}", file=sys.stderr, flush=True)
    oracle_a_max = float(dist_a.max())
    oracle_a_mean = float(dist_a.mean())
    assert oracle_a_max > 5.0, "oracle bug: the authored asymmetry must be visible"
    # The bulge-peak vertex is the argmax; its distance is positive and near
    # the authored amplitude.
    rx_at_bulge, _ry = gen._radii(gen.BULGE_Z_MM)
    peak = np.array([[rx_at_bulge + gen.BULGE_MM, 0.0, gen.BULGE_Z_MM]])
    peak = peak.astype(np.float32).astype(np.float64)
    peak_d = float(point_mesh_distances(peak, mverts_arr, mfaces_arr)[0])
    assert 5.0 < peak_d < 15.0

    # Direction B is NOT the continuous directed distance of the mesh, nor
    # an independently seeded mesh sample. Recover the built B-rep and choose
    # the same deterministic finite sample locations that scan_distance uses;
    # independently compute their point-to-TRIANGLE distances over FILE corners.
    layout = load_project(root)
    store = open_store(layout)
    try:
        built = Publisher(layout, store).current_result("leg_cover_right")
        assert built is not None
        right_shape = load_brep_shape(store.blobs.get(blob_hash_of_ref(built.artifact_ref)))
        samples = np.asarray(_surface_samples(right_shape), dtype=np.float64)
    finally:
        store.close()
    assert len(samples) > 0
    started = time.monotonic()
    dist_b = point_mesh_distances(samples, v32, faces_arr)
    print(f"scan-stage oracle-B {time.monotonic()-started:.3f}s points={len(samples)} triangles={len(faces_arr)}", file=sys.stderr, flush=True)
    oracle_b_max = float(dist_b.max())
    oracle_b_mean = float(dist_b.mean())

    with project_cwd(root):
        started = time.monotonic()
        print("scan-stage product-left start", file=sys.stderr, flush=True)
        code, out, err = run_cli(
            "scan", "check", "leg_cover_left", "leg-left.stl", "--units", "mm", "--json"
        )
        print(f"scan-stage product-left {time.monotonic()-started:.3f}s code={code}", file=sys.stderr, flush=True)
        assert code == 0, err
        left = json.loads(out)
        started = time.monotonic()
        print("scan-stage product-right start", file=sys.stderr, flush=True)
        code, out, err = run_cli(
            "scan", "check", "leg_cover_right", "leg-left.stl", "--units", "mm", "--json"
        )
        print(f"scan-stage product-right {time.monotonic()-started:.3f}s code={code}", file=sys.stderr, flush=True)
        assert code == 0, err
        right = json.loads(out)

    left_d = left["distance"]
    assert left_d["scan_to_part_max_mm"] == pytest.approx(0.0, abs=1e-9)
    assert left_d["part_to_scan_max_mm"] == pytest.approx(0.0, abs=1e-9)

    right_d = right["distance"]
    assert right["scan"]["sha256"] == f"sha256:{COMMITTED_SHA256}"
    assert right["align"] == "as_posed"
    # Direction A is exact in the product (scan vertices vs B-rep): the sewn
    # solid's faces ARE the mesh triangles, so exact agreement is expected.
    assert right_d["scan_to_part_max_mm"] == pytest.approx(oracle_a_max, abs=1e-3)
    assert right_d["scan_to_part_mean_mm"] == pytest.approx(oracle_a_mean, abs=1e-3)
    # Same sample domain; no invented tolerance for different random grids.
    # An overflow returns a named upper bound rather than exact values and
    # cannot be passed off as an exact geometric comparison.
    assert right_d["part_samples"] == len(samples)
    assert right_d["part_to_scan_method"] == "kdtree_bound_exact_triangle"
    assert right_d["part_to_scan_bias"] == "exact"
    assert right_d["part_to_scan_refusal"] is None
    assert right_d["part_to_scan_upper_bound_mm"] is None
    assert right_d["part_to_scan_max_mm"] == pytest.approx(oracle_b_max, abs=1e-3)
    assert right_d["part_to_scan_mean_mm"] == pytest.approx(oracle_b_mean, abs=1e-3)
    # The mirrored comparison is a real, measured difference — not noise.
    assert right_d["scan_to_part_max_mm"] > 5.0
    assert right_d["scan_to_part_max_mm"] < 15.0


def test_units_orientation_and_alignment_refusals(scan_project: dict[str, Any]) -> None:
    """Missing units, 'principal' alignment and non-rigid transforms refuse."""
    root = scan_project["root"]
    with project_cwd(root):
        # heph scan without --units: argparse usage failure (exit 2).
        code, _out, err = run_cli("scan", "leg-left.stl")
        assert code == 2
        assert "--units" in err

        # import of a mesh without units: named refusal, nothing written.
        code, _out, err = run_cli("import", "add", str(LEG_STL), "--name", "again.stl")
        assert code == 1
        assert "mesh_units_undeclared" in err
        assert not (root / "imports" / "again.stl").exists()

        # 'principal' alignment is not a CLI choice at all (exit 2, invalid
        # choice)...
        code, _out, err = run_cli(
            "scan",
            "check",
            "leg_cover_left",
            "leg-left.stl",
            "--units",
            "mm",
            "--align",
            "principal",
        )
        assert code == 2
        assert "principal" in err

        # ...and the engine surface the compare_to_scan tool routes through
        # refuses it BY NAME (geom's refusal rides through unchanged).
        from hephaestus.core.project_store.layout import load_project, open_store
        from hephaestus.core.scan_compare import ProjectScanComparer
        from hephaestus.geom.compare import ScanCompareError

        layout = load_project(root)
        store = open_store(layout)
        try:
            comparer = ProjectScanComparer(layout, store)
            with pytest.raises(ScanCompareError) as caught:
                comparer.compare(
                    "leg_cover_left", "scan:leg-left.stl", units="mm", align="principal"
                )
            assert caught.value.reason == "scan_principal_unavailable"
        finally:
            store.close()

        # --align declared without --transform is usage (exit 2).
        code, _out, err = run_cli(
            "scan",
            "check",
            "leg_cover_left",
            "leg-left.stl",
            "--units",
            "mm",
            "--align",
            "declared",
        )
        assert code == 2
        assert "--transform" in err

        # A mirror is not a pose: det -1 declared transform refused by name.
        mirror = "-1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1"
        code, _out, err = run_cli(
            "scan",
            "check",
            "leg_cover_left",
            "leg-left.stl",
            "--units",
            "mm",
            "--align",
            "declared",
            f"--transform={mirror}",
        )
        assert code == 1
        assert "declared_transform_not_rigid" in err


def test_incompatible_scan_inputs_are_refused(scan_project: dict[str, Any]) -> None:
    """Truncated mesh bytes and point-cloud seeding are named refusals."""
    root = scan_project["root"]
    truncated = root / "truncated.stl"
    truncated.write_bytes(LEG_STL.read_bytes()[:1000])
    with project_cwd(root):
        code, _out, err = run_cli(
            "import", "add", str(truncated), "--units", "mm", "--name", "truncated.stl"
        )
        # Ingress copies bytes; admission happens at use. Either way the
        # refusal must be named — assert the scan-time refusal.
        assert code == 0, err
        code, _out, err = run_cli("scan", "truncated.stl", "--units", "mm")
        assert code == 1
        assert "truncated" in err or "unexpected" in err or "refused" in err.lower()

        # A point cloud cannot seed a part (no solid without reconstruction).
        cloud = root / "cloud.xyz"
        cloud.write_text("0 0 0\n1 0 0\n0 1 0\n", encoding="utf-8")
        code, _out, err = run_cli(
            "import", "add", str(cloud), "--units", "mm", "--part", "cloud_part"
        )
        assert code == 1
        assert "point_cloud_has_no_solid" in err
        assert not (root / "parts" / "cloud_part.py").exists()
