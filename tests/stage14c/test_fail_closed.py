"""CAM.md §5.9/§9: absent evidence and refusals cannot become success.

The hostile wire records below test normalization only; the live engine and
CLI cases separately prove that real failed computations reach that policy.
"""

from __future__ import annotations

from typing import Any

import pytest
from _g14c import check_kwargs, declare_drill_setup
from hephaestus.agent_bridge.review import normalize_findings, program_review_findings
from hephaestus.core.cam_check import ProgramStatus, check_setup
from hephaestus.core.cli import main as heph_main
from hephaestus.core.project_store.cam import CamState

SUCCESS = {
    "coverage": "covered",
    "round_trip": "round_trip_identical",
    "simulation": "matches_at_samples",
    "collision": "no_collision_at_samples_in_declared_scene",
}


def complete_record() -> dict[str, Any]:
    return {
        "setup": "s-op1",
        "state": "checked",
        "refusals": [],
        "findings": [],
        **{section: {"verdict": verdict} for section, verdict in SUCCESS.items()},
    }


@pytest.mark.parametrize("section", SUCCESS)
@pytest.mark.parametrize(
    "bad", [None, {}, {"verdict": None}, {"verdict": 1}, {"verdict": "unverifiable"}]
)
def test_missing_or_unknown_section_evidence_blocks(section: str, bad: Any) -> None:
    program = complete_record()
    program[section] = bad
    findings = program_review_findings((program,))
    assert any(f.id == f"s-op1:{section}" and f.harness for f in findings)


@pytest.mark.parametrize("section", SUCCESS)
def test_another_sections_success_is_not_this_sections_success(section: str) -> None:
    program = complete_record()
    program[section] = {"verdict": "covered" if section != "coverage" else "matches_at_samples"}
    assert program_review_findings((program,))


@pytest.mark.parametrize("state", [None, "", "pending", "unverifiable"])
def test_non_checked_state_blocks_even_with_success_shaped_sections(state: Any) -> None:
    program = complete_record()
    program["state"] = state
    assert program_review_findings((program,))


def test_refusal_blocks_despite_all_success_verdicts_and_reviewer_pass() -> None:
    program = complete_record()
    program["refusals"] = [{"reason": "cam_sim_timeout"}]
    report = normalize_findings((), [{"id": "s-op1", "verdict": "pass"}], programs=(program,))
    assert "s-op1" in report.unknown_ids
    assert not report.green


def test_advisory_alone_does_not_block_a_complete_record() -> None:
    program = complete_record()
    program["findings"] = [
        {"id": "holder", "severity": "advisory", "reason": "holder_below_stock_top_at_samples"}
    ]
    assert program_review_findings((program,)) == ()


def test_empty_checked_engine_status_is_not_success() -> None:
    assert ProgramStatus(setup_id="s-op1", state="checked").blocking()


@pytest.mark.parametrize("mode", ["not_requested", "null_boolean"])
def test_live_incomplete_simulation_blocks_engine_and_review(bench_copy: Any, mode: str) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    kwargs = {"simulate": False} if mode == "not_requested" else {"fault": {"null_boolean": True}}
    result = check_setup(layout, store, "s-op1", **check_kwargs(), **kwargs)
    assert result.simulation is None
    if mode == "null_boolean":
        assert any(r["reason"] == "removal_boolean_failed" for r in result.refusals)
    assert result.blocking()
    assert program_review_findings((result.to_json(),))


@pytest.mark.parametrize("depth, verdict", [(5.0, "gouge_at_samples"), (2.0, "rest_at_samples")])
def test_live_cli_material_failure_exits_one(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any, depth: float, verdict: str
) -> None:
    import json

    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store), depth_mm=depth)
    monkeypatch.chdir(layout.root)
    code = heph_main(["cam", "check", "--json"])
    program = json.loads(capsys.readouterr().out)["programs"][0]
    assert program["simulation"]["verdict"] == verdict
    assert code == 1


def test_live_engine_blocks_actual_review_service_despite_confident_reviewer(
    bench_copy: Any,
) -> None:
    from hephaestus.agent_bridge.cad_ops import CadOps
    from hephaestus.agent_bridge.review import (
        ReviewerResponse,
        TerminationReviewService,
    )
    from hephaestus.core.executor.sandbox.unsafe import UnsafeLocalBackend
    from hephaestus.testing.ledger import seed_minimal_ledger

    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store), depth_mm=5.0)
    cad = CadOps(layout, store, backend=UnsafeLocalBackend())
    seed_minimal_ledger(cad)
    seen = []

    class ConfidentReviewer:
        def call(self, request: Any) -> ReviewerResponse:
            seen.append(request)
            return ReviewerResponse(
                findings=tuple(
                    {
                        "id": identifier,
                        "verdict": "pass",
                        "channel": "numeric",
                        "evidence": "confident model assertion",
                    }
                    for identifier in [
                        *(e["id"] for e in request.context.requirements),
                        "s-op1:simulation",
                    ]
                )
            )

    report = TerminationReviewService(cad, ConfidentReviewer()).review(
        request="A synthetic drilled block", run_id="cam-negative-review", parts=("simpart",)
    )
    assert seen and report.error is None
    measured = seen[0].context.programs[0]
    assert measured["simulation"]["verdict"] == "gouge_at_samples"
    assert report.programs[0] == measured
    assert not report.green
    assert "s-op1:simulation" in report.unknown_ids
    assert report.by_id["s-op1:simulation"].harness
    # The service measured through check_program, whose full run projects the
    # actual engine evidence; no hand-authored result was supplied to it.
    from hephaestus.core.cam_check import projected_statuses

    projected = projected_statuses(store)
    assert projected is not None
    assert projected[0] == measured
