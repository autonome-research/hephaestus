# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Native CAM: schema/CLI/no-emission regression over the frozen core contract.

Astra's native-core tranche (evidence root ``native-core/HANDOFF.md``) froze
the contained execution adapter and removed persisted program text. CLI/API
now route through that controller; this module tests an explicitly unavailable
dependency closure as a named, no-emission refusal:

* the closed ``ProgramStatus`` schema carries no program text, ever;
* ``heph cam`` prints the declared-state ledgers and nothing else;
* ``heph cam check`` with a missing audited closure fails closed (exit 1),
  emits no program text (stdout, project tree, ``.heph/exports``), and
  reports a closed refusal; the real native CLI happy lane is separately receipt-backed;
* the CLI census contract: unknown setup ids are usage errors (exit 2), and a
  project with no active setups reports an empty census (exit 0) rather than
  fabricating a phantom row;
* the frozen native epoch fixture carries declarations only — independently
  re-derived cylinder arithmetic for its drill, and no program bytes.

The historical native-core lanes are not reused as current CLI evidence.
"""

from __future__ import annotations

import base64
import json
import math
from pathlib import Path
from typing import Any

import pytest
from _helpers import (
    GCODE_PATTERNS,
    REPO_ROOT,
    build_part,
    init_project,
    project_cwd,
    run_cli,
)

EPOCH_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "synthetic_cam" / "native-drill-epoch.json"

#: The closed §5.9 ProgramStatus wire shape (CAM.md): facts and verdicts only.
PROGRAM_STATUS_KEYS = frozenset(
    {
        "setup",
        "state",
        "stale",
        "source_artifact_ref",
        "records",
        "operations",
        "coverage",
        "round_trip",
        "simulation",
        "collision",
        "refusals",
        "findings",
        "reason",
        "detail",
    }
)

SIMPART_SRC = """body = Pos(15.0, 10.0, 3.0) * Box(30.0, 20.0, 6.0)
body = body - Pos(10.0, 10.0, 4.0) * Cylinder(radius=2.5, height=4.0)
cyls = body.faces().filter_by(GeomType.CYLINDER)
tag(cyls[0], "drill_a")
top = [f for f in body.faces().filter_by(Axis.Z) if abs(f.center().Z - 6.0) < 1e-6][0]
tag(top, "datum_top")
part.geometry = body
"""

CLAMPBAR_SRC = "part.geometry = Pos(5.0, 5.0, 40.0) * Box(10.0, 10.0, 80.0)\n"


def _declare_drill_setup(root: Path) -> None:
    from hephaestus.core.project_store.cam import CamState
    from hephaestus.core.project_store.layout import load_project, open_store

    provenance = {"assumed": True, "reason": "synthetic CLI regression fixture"}
    layout = load_project(root)
    store = open_store(layout)
    try:
        cam = CamState(layout, store)
        cam.stock.declare(
            {
                "id": "st-block",
                "kind": "rectangular",
                "extents_mm": [30.0, 20.0, 6.0],
                "origin_anchor": "simpart",
                "origin_offset_mm": [0.0, 0.0, 0.0],
                "material": "al-6061",
                "provenance": provenance,
            }
        )
        cam.fixtures.declare(
            {
                "id": "fx-post",
                "members": [
                    {"part": "clampbar", "anchor": "clampbar", "offset_mm": [-50.0, 0.0, 0.0]}
                ],
                "provenance": provenance,
            }
        )
        cam.wcs.declare(
            {
                "id": "w-g54",
                "code": "G54",
                "datum": "simpart:datum_top",
                "z_zero": "stock_top",
                "provenance": provenance,
            }
        )
        cam.setups.declare(
            {
                "id": "s-op1",
                "spindle_axis": "+Z",
                "order": 1,
                "stock": "st-block",
                "fixture": "fx-post",
                "wcs": "w-g54",
                "tolerance": {
                    "gouge_budget_mm3": 1.5,
                    "rest_budget_mm3": 3.0,
                    "max_deviation_mm": 0.5,
                    "rejects_mm3": 1.5,
                },
                "provenance": provenance,
            }
        )
        cam.operations.declare(
            {
                "id": "op-drill",
                "setup": "s-op1",
                "kind": "drill",
                "feature": "simpart:drill_a",
                "tool": "drill_5mm_hss",
                "depth_mm": 4.0,
                "provenance": provenance,
            }
        )
    finally:
        store.close()


def _make_cam_project(root: Path) -> Path:
    from hephaestus.core.registry import merkle_digest
    from hephaestus.core.registry._pins import RegistryPin, write_pins

    root.mkdir(parents=True, exist_ok=True)
    (root / "hephaestus.toml").write_text('name = "cam-regression"\nunits = "mm"\n')
    (root / "parts").mkdir(exist_ok=True)
    (root / "parts" / "simpart.py").write_text(SIMPART_SRC, encoding="utf-8")
    (root / "parts" / "clampbar.py").write_text(CLAMPBAR_SRC, encoding="utf-8")
    write_pins(
        root,
        {
            kind: RegistryPin(
                kind, f"bundled:{kind}", merkle_digest(REPO_ROOT / "registries" / kind)
            )
            for kind in ("tools", "materials")
        },
    )
    build_part(root, "simpart")
    build_part(root, "clampbar")
    _declare_drill_setup(root)
    return root


@pytest.fixture(scope="module")
def cam_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _make_cam_project(tmp_path_factory.mktemp("cam") / "proj")


def _assert_no_program_text(blob: str) -> None:
    for pattern in GCODE_PATTERNS:
        assert pattern not in blob, f"program-text pattern {pattern!r} leaked"
    assert '"program":' not in blob


def test_program_status_schema_is_closed_and_text_free() -> None:
    """The §5.9 record shape is pinned; no field can smuggle program text."""
    from hephaestus.core.cam_check import ProgramStatus

    status = ProgramStatus(setup_id="s-x", state="unresolvable", reason="probe")
    document = status.to_json()
    assert frozenset(document) == PROGRAM_STATUS_KEYS
    assert "program" not in document
    json.dumps(document)  # serializable as-is


def test_cam_show_reports_declared_state_only(cam_project: Path) -> None:
    """``heph cam --json``: the five ledgers, and not a byte of program text."""
    with project_cwd(cam_project):
        code, out, err = run_cli("cam", "--json")
    assert code == 0, err
    state = json.loads(out)
    assert set(state) == {"setups", "stock", "fixtures", "wcs", "operations"}
    assert [e["id"] for e in state["setups"]["entries"]] == ["s-op1"]
    assert [e["id"] for e in state["operations"]["entries"]] == ["op-drill"]
    assert state["operations"]["entries"][0]["depth_mm"] == 4.0
    assert state["stock"]["entries"][0]["extents_mm"] == [30.0, 20.0, 6.0]
    _assert_no_program_text(out)


def test_cam_check_fails_closed_without_native_closure(
    cam_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Declared setup, missing audited closure: no fallback or publication."""
    monkeypatch.setenv(
        "HEPH_NATIVE_CAM_DEPENDENCY_MANIFEST", str(cam_project / "absent-closure.json")
    )
    with project_cwd(cam_project):
        code, out, _err = run_cli("cam", "check", "--json")
    assert code == 1
    payload = json.loads(out)
    assert payload["status"] == "ok"
    programs = payload["programs"]
    assert programs, "a declared setup must appear in the census"
    for program in programs:
        assert program["state"] == "unresolvable"
        assert program["reason"] == "native_check_unavailable"
    _assert_no_program_text(out)
    # D2: no emission to the filesystem either.
    assert not (cam_project / ".heph" / "exports").exists()
    for path in cam_project.rglob("*"):
        if path.is_file() and path.suffix not in (".py",):
            content = path.read_bytes()
            for pattern in GCODE_PATTERNS:
                assert pattern.encode() not in content, f"{pattern!r} in {path}"


def test_cam_check_unknown_setup_is_usage_error(cam_project: Path) -> None:
    with project_cwd(cam_project):
        code, _out, err = run_cli("cam", "check", "s-nope")
        assert code == 2
        assert "s-nope" in err
        assert "s-op1" in err  # the usage error names the active setups
        code, _out, _err = run_cli("cam", "check", "s-nope", "--json")
        assert code == 2


def test_cam_check_empty_census_is_honest(tmp_path: Path) -> None:
    """No declared setups: an empty program list, not a fabricated row."""
    root = init_project(tmp_path / "proj")
    build_part(root, "example")
    with project_cwd(root):
        code, out, err = run_cli("cam", "check", "--json")
    assert code == 0, err
    payload = json.loads(out)
    assert payload == {"partial": False, "programs": [], "status": "ok"}
    with project_cwd(root):
        code, out, err = run_cli("cam", "check")
    assert code == 0
    assert "no CAM setups declared" in out


def _decode_blob(raw: str) -> Any:
    """base64 -> JSON, or None for non-JSON (BRep) blobs."""
    data = base64.b64decode(raw)
    try:
        return json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return data


def test_native_epoch_fixture_is_declarations_only_with_analytic_consistency() -> None:
    """The frozen native epoch: closed schema, cylinder arithmetic, no program."""
    epoch = json.loads(EPOCH_FIXTURE.read_text(encoding="utf-8"))
    assert set(epoch) == {
        "blobs",
        "collision_subsample",
        "historical",
        "input_refs",
        "post",
        "setup_ids",
        "version",
    }
    assert epoch["version"] == 1
    assert epoch["setup_ids"] == ["setup"]
    assert epoch["historical"] is False
    assert epoch["collision_subsample"] == 8
    assert set(epoch["post"]) == {"decimals", "id"}
    assert epoch["post"]["id"] == "ref_linear_ij"

    blobs: dict[str, Any] = {name: _decode_blob(raw) for name, raw in epoch["blobs"].items()}
    # No decoded blob may carry program motion text.
    for name, decoded in blobs.items():
        content = json.dumps(decoded).encode() if isinstance(decoded, dict) else bytes(decoded)
        for pattern in GCODE_PATTERNS:
            assert pattern.encode() not in content, f"{pattern!r} in epoch blob {name}"

    declarations = {
        pointer: epoch["input_refs"]["declarations"][pointer]
        for pointer in ("setup", "stock", "wcs", "fixture", "operation")
    }
    docs = {key: blobs[ref] for key, ref in declarations.items()}
    for doc in docs.values():
        assert isinstance(doc, dict), "declaration blobs are canonical JSON"
    operation = docs["operation"]["change"]["patch"]
    assert operation["kind"] == "drill"
    assert operation["tool"] == "drill_5mm_hss"
    assert operation["feature"] == "work:drill_a"
    assert operation["depth_mm"] == 4.0
    stock = docs["stock"]["change"]["patch"]
    assert stock["extents_mm"] == [30.0, 20.0, 6.0]

    # Independent analytic expectations: the drill removes a cylinder.
    tool = json.loads((REPO_ROOT / "registries/tools/drill_5mm_hss.json").read_text())
    radius = tool["diameter_mm"] / 2.0
    assert radius == 2.5
    bore_mm3 = math.pi * radius**2 * operation["depth_mm"]
    assert bore_mm3 == pytest.approx(78.53981633974483, rel=0, abs=1e-9)
    gouge_per_mm = math.pi * radius**2
    assert gouge_per_mm == pytest.approx(19.634954084936208, rel=0, abs=1e-12)
    assert bore_mm3 == pytest.approx(4.0 * gouge_per_mm, rel=0, abs=1e-12)
    # Stock volume dwarfs the bore: 10x verdict margins are meaningful.
    stock_mm3 = math.prod(stock["extents_mm"])
    assert stock_mm3 == 3600.0
    assert bore_mm3 / stock_mm3 == pytest.approx(0.0218, abs=1e-4)

    # Registries carried by the epoch pin the tool and material by content.
    registries = blobs[epoch["input_refs"]["registries"]]
    tools = json.loads(base64.b64decode(registries["tools"]["content"]["drill_5mm_hss.json"]))
    assert tools["diameter_mm"] == 5.0
    materials = json.loads(base64.b64decode(registries["materials"]["content"]["al-6061.json"]))
    assert materials["id"] == "al-6061"

    # Every declared part carries immutable build identities; the scene census
    # is complete (work + clamp), never gap-filled from CURRENT.
    parts = epoch["input_refs"]["parts"]
    assert set(parts) == {"clamp", "work"}
    for record in parts.values():
        assert str(record["artifact_ref"]).startswith("artifact:build:sha256:")
        assert str(record["bundle_ref"]).startswith("artifact:build-bundle:sha256:")


def test_cam_check_human_surface_names_the_refusal(
    cam_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The human report with missing closure is never silently green."""
    monkeypatch.setenv(
        "HEPH_NATIVE_CAM_DEPENDENCY_MANIFEST", str(cam_project / "absent-closure.json")
    )
    with project_cwd(cam_project):
        code, out, _err = run_cli("cam", "check")
    assert code == 1
    assert "unresolvable" in out
    assert "native_check_unavailable" in out
    _assert_no_program_text(out)
