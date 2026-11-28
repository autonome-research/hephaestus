# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Scenario 3: synthetic mixed-component rack with access/clearance checks.

The product path under test: fixture-rendered part scripts build through
``heph build``; constraint entries declare through the engine's
``ConstraintSet`` (the same write path as the ``declare_constraint`` tool);
``heph assembly check`` evaluates residuals against the published artifacts.

The envelopes are SYNTHETIC PLACEHOLDERS with explicit provenance — no DGX
Spark or any other vendor dimension is traced, downloaded or claimed. Thermal
and structural adequacy are out of scope by declaration; a fabricated
``thermal_load`` constraint kind is refused by the engine (asserted below).

Independence: every expected residual is re-derived in this module from
``envelopes.json``; the constraint set is only the product's measurement of
authored geometry.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from _helpers import (
    FIXTURES,
    build_part,
    declare_constraints,
    init_project,
    project_cwd,
    run_cli,
)

RACK_FIXTURES = FIXTURES / "rack"
ENVELOPES = RACK_FIXTURES / "envelopes.json"

PARTS = ("rack_frame", "node_a", "node_b", "psu", "service_corridor", "front_datum")


def load_spec() -> dict[str, Any]:
    return json.loads(ENVELOPES.read_text(encoding="utf-8"))


def analytic_expectations(spec: dict[str, Any]) -> dict[str, float]:
    """The residuals the engine should measure, from the envelopes alone."""
    node_a = spec["components"]["node_a"]
    node_b = spec["components"]["node_b"]
    psu = spec["components"]["psu"]
    corridor = spec["service_corridor"]
    return {
        "c-node-vertical-gap": node_b["origin_mm"][2]
        - (node_a["origin_mm"][2] + node_a["envelope_mm"][2]),
        "c-cable-side-gap": psu["origin_mm"][0]
        - (node_a["origin_mm"][0] + node_a["envelope_mm"][0]),
        "c-node-a-connector-setback": node_a["origin_mm"][1] - spec["front_datum"]["y_mm"][1],
        "c-node-b-connector-setback": node_b["origin_mm"][1] - spec["front_datum"]["y_mm"][1],
        "c-psu-connector-setback": psu["origin_mm"][1] - spec["front_datum"]["y_mm"][1],
        "c-corridor-keeps-node-a": node_a["origin_mm"][1] - corridor["y_mm"][1],
        "c-corridor-keeps-node-b": node_b["origin_mm"][1] - corridor["y_mm"][1],
        "c-corridor-keeps-psu": psu["origin_mm"][1] - corridor["y_mm"][1],
    }


def make_rack_project(root: Path, spec: dict[str, Any]) -> Path:
    """Init, render, build and declare — the whole deterministic lane."""
    import render_rack

    init_project(root)
    for relative, content in render_rack.render_scripts(spec).items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for part in PARTS:
        build_part(root, part)
    declare_constraints(root, render_rack.constraint_entries(spec))
    return root


def assembly_check(root: Path) -> tuple[int, dict[str, Any]]:
    with project_cwd(root):
        code, out, err = run_cli("assembly", "check", "--json")
    assert code in (0, 1), err
    return code, json.loads(out)


@pytest.fixture(scope="module")
def rack_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_rack_project(tmp_path_factory.mktemp("rack") / "proj", load_spec())


def test_declared_clearances_and_access_hold(rack_project: Path) -> None:
    """Every declared constraint is satisfied at the authored analytic value."""
    spec = load_spec()
    expected = analytic_expectations(spec)
    assert spec["provenance"]["kind"] == "synthetic_placeholder"

    code, status = assembly_check(rack_project)
    assert code == 0, f"blocking: {status.get('blocking')}"
    assert status["blocking"] == []
    rows = {row["id"]: row for row in status["constraints"]}
    for constraint_id, expected_value in expected.items():
        row = rows[constraint_id]
        assert row["state"] == "satisfied", row
        assert row["residual"]["measured"] == pytest.approx(expected_value, abs=1e-6)
    for constraint_id in (
        "c-node-a-frame-clear",
        "c-node-b-frame-clear",
        "c-psu-frame-clear",
        "c-corridor-no-interference-node-a",
        "c-corridor-no-interference-node-b",
        "c-corridor-no-interference-psu",
    ):
        row = rows[constraint_id]
        assert row["state"] == "satisfied", row
        assert row["residual"]["measured"] == pytest.approx(0.0, abs=1e-9)
    # The whole declared census is present — nothing silently skipped.
    assert set(rows) == set(expected) | {
        "c-node-a-frame-clear",
        "c-node-b-frame-clear",
        "c-psu-frame-clear",
        "c-corridor-no-interference-node-a",
        "c-corridor-no-interference-node-b",
        "c-corridor-no-interference-psu",
    }


def test_undersized_gap_is_a_measured_violation(tmp_path: Path) -> None:
    """The violated lane: same constraints, node_b dropped to a 7 mm gap."""
    spec = copy.deepcopy(load_spec())
    node_a = spec["components"]["node_a"]
    node_b = spec["components"]["node_b"]
    node_b["origin_mm"][2] = node_a["origin_mm"][2] + node_a["envelope_mm"][2] + 7.0
    root = make_rack_project(tmp_path / "proj-violated", spec)

    code, status = assembly_check(root)
    assert code == 1
    rows = {row["id"]: row for row in status["constraints"]}
    row = rows["c-node-vertical-gap"]
    assert row["state"] == "violated"
    assert row["residual"]["measured"] == pytest.approx(7.0, abs=1e-6)
    assert "c-node-vertical-gap" in status["blocking"]
    # The gap violation must not contaminate unrelated rows.
    assert rows["c-cable-side-gap"]["state"] == "satisfied"


def test_corridor_obstruction_is_detected_even_with_zero_clearance_floor(tmp_path: Path) -> None:
    """A zero-minimum clearance floors overlap at zero; interference must block."""
    spec = copy.deepcopy(load_spec())
    spec["service_corridor"]["y_mm"][1] = 15.1
    root = make_rack_project(tmp_path / "proj-corridor-obstructed", spec)
    code, status = assembly_check(root)
    assert code == 1
    rows = {row["id"]: row for row in status["constraints"]}
    assert rows["c-corridor-keeps-node-a"]["residual"]["measured"] == 0.0
    row = rows["c-corridor-no-interference-node-a"]
    assert row["state"] == "violated"
    assert row["residual"]["measured"] > 0.0
    assert row["id"] in status["blocking"]


def test_dangling_anchor_is_unresolvable_never_skipped(rack_project: Path, tmp_path: Path) -> None:
    """A constraint naming a part with no build is unresolvable and blocking."""
    root = tmp_path / "proj-dangling"
    shutil.copytree(rack_project, root)
    declare_constraints(
        root,
        [
            {
                "id": "c-dangling-node-c",
                "kind": "clearance_min",
                "a": "node_a",
                "b": "node_c",
                "value_mm": 5.0,
                "provenance": {"assumed": True, "reason": "dangling anchor lane"},
            }
        ],
    )
    code, status = assembly_check(root)
    assert code == 1
    rows = {row["id"]: row for row in status["constraints"]}
    row = rows["c-dangling-node-c"]
    assert row["state"] == "unresolvable"
    assert row["residual"] is None
    assert "c-dangling-node-c" in status["blocking"]
    # Existing satisfied rows stay measured and satisfied beside it.
    assert rows["c-node-vertical-gap"]["state"] == "satisfied"


def test_unsupported_and_dishonest_declarations_refuse(rack_project: Path) -> None:
    """No provenance, or a fabricated kind ('thermal_load'), is refused.

    Nothing is written on refusal: the generation must not advance, so a
    rejected claim never enters project state.
    """
    from hephaestus.core.project_store.constraints import ConstraintError, ConstraintSet
    from hephaestus.core.project_store.layout import load_project, open_store

    layout = load_project(rack_project)
    store = open_store(layout)
    try:
        constraints = ConstraintSet(layout, store)
        before = constraints.state().generation
        with pytest.raises(ConstraintError, match="provenance is required"):
            constraints.declare(
                {"id": "c-no-prov", "kind": "no_interference", "a": "node_a", "b": "psu"}
            )
        with pytest.raises(ConstraintError, match="kind must be one of"):
            constraints.declare(
                {
                    "id": "c-thermal",
                    "kind": "thermal_load",
                    "a": "node_a",
                    "b": "psu",
                    "provenance": {"assumed": True, "reason": "unsupported claim lane"},
                }
            )
        assert constraints.state().generation == before
    finally:
        store.close()
