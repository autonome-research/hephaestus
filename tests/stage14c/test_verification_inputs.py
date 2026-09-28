"""Adversarial scene and tolerance checks using declared, published geometry."""

from typing import Any

import pytest
from _g14c import check_kwargs, declare_drill_setup
from hephaestus.core.cam_check import CamCheckError, check_setup
from hephaestus.core.project_store.cam import CamState


def test_fixture_body_is_not_its_placement_anchor(bench_copy: Any) -> None:
    layout, store = bench_copy
    declare_drill_setup(
        CamState(layout, store),
        fixture_overrides={
            "members": [
                {"part": "clampbar", "anchor": "simpart:datum_top", "offset_mm": [2, 2, 20]}
            ]
        },
    )
    status = check_setup(layout, store, "s-op1", **check_kwargs(), simulate=False)
    assert status.collision.verdict == "collision_at_samples"
    assert status.records["artifact_refs"]["clampbar"].startswith("artifact:build:")
    assert any(event["body"] == "holder" for event in status.collision.events)


def test_missing_fixture_body_cannot_borrow_a_valid_anchor(bench_copy: Any) -> None:
    layout, store = bench_copy
    declare_drill_setup(
        CamState(layout, store),
        fixture_overrides={
            "members": [{"part": "absent", "anchor": "simpart:datum_top", "offset_mm": [2, 2, 20]}]
        },
    )
    status = check_setup(layout, store, "s-op1", **check_kwargs(), simulate=False)
    assert status.collision.state == "unresolvable"
    assert any(r["reason"] == "undeclared_scene" for r in status.refusals)


def test_live_deviation_limit_is_not_ignored_when_volumes_are_within_budget(
    bench_copy: Any,
) -> None:
    layout, store = bench_copy
    declare_drill_setup(
        CamState(layout, store),
        depth_mm=3.9,
        setup_overrides={
            "tolerance": {
                "gouge_budget_mm3": 1.5,
                "rest_budget_mm3": 3.0,
                "rejects_mm3": 1.5,
                "max_deviation_mm": 0.001,
            }
        },
    )
    status = check_setup(layout, store, "s-op1", **check_kwargs())
    assert status.simulation.a_only_mm3 < 3.0
    assert status.simulation.b_only_mm3 < 1.5
    assert status.simulation.max_deviation_mm > 0.001
    assert status.simulation.verdict != "matches_at_samples"
    assert any(f["reason"] == "max_deviation_exceeded_at_samples" for f in status.findings)
    assert status.blocking()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0, 0.0, 301.0])
def test_invalid_timeout_is_refused_before_geometry(bench_copy: Any, value: float) -> None:
    layout, store = bench_copy
    with pytest.raises(CamCheckError) as error:
        check_setup(layout, store, "s-op1", **check_kwargs(), timeout_s=value)
    assert error.value.reason == "invalid_cam_timeout"


def test_worker_death_is_not_an_elapsed_timeout(bench_copy: Any) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    status = check_setup(layout, store, "s-op1", **check_kwargs(), fault={"child_exit": True})
    assert status.simulation is None
    assert status.coverage.verdict == "covered"
    refusal = next(r for r in status.refusals if r["reason"] == "cam_sim_child_died")
    assert "23" in refusal["message"]
    assert refusal["data"]["cheap"]["round_trip"] == "round_trip_identical"
    assert not any(r["reason"] == "cam_sim_timeout" for r in status.refusals)
    assert status.blocking()


def test_simultaneous_directed_failures_are_both_reported(bench_copy: Any) -> None:
    from hephaestus.core.cam_check import _simulation_report
    from hephaestus.core.machining import resolve_setup

    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    resolved = resolve_setup(layout, store, "s-op1", **check_kwargs())
    report = _simulation_report(
        resolved,
        {
            "a_only_mm3": 40.0,
            "b_only_mm3": 20.0,
            "common_mm3": 3000.0,
            "iou": 0.98,
            "max_deviation_mm": 2.0,
            "samples_evaluated": 37,
        },
        (),
    )
    assert {f["reason"] for f in report.findings} == {
        "gouge_at_samples",
        "rest_at_samples",
        "max_deviation_exceeded_at_samples",
    }
