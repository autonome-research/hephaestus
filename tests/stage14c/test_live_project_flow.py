"""Reference geometry -> generated program -> live checks -> durable review evidence."""

import json
from typing import Any

import pytest
from _g14c import declare_drill_setup, declare_reference_setup
from hephaestus.agent_bridge.cad_ops import CadOps
from hephaestus.agent_bridge.review import ReviewerResponse, TerminationReviewService
from hephaestus.core.cam_check import projected_statuses
from hephaestus.core.cli import main
from hephaestus.core.executor.sandbox.unsafe import UnsafeLocalBackend
from hephaestus.core.project_store.cam import CamState
from hephaestus.testing.ledger import seed_minimal_ledger


@pytest.mark.parametrize("depth,passed", [(4.0, True), (5.0, False)])
def test_operator_project_checks_and_bridge_measure_real_programs(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any, depth: float, passed: bool
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store), depth_mm=depth)
    layout.checks_dir.mkdir(exist_ok=True)
    (layout.checks_dir / "program.py").write_text(
        'CHECKS = {"program_matches": lambda m: '
        'm.program("s-op1").simulation == "matches_at_samples"}\n'
    )
    monkeypatch.chdir(layout.root)
    code = main(["check", "--project", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == (0 if passed else 1)
    cad = CadOps(layout, store, backend=UnsafeLocalBackend())
    bridge = cad.run_project_checks(None)
    # Strip only the bridge's envelope: both paths report engine measurements.
    assert payload["checks"] == bridge["checks"]
    assert payload["project_snapshot_ref"] == bridge["project_snapshot_ref"]


@pytest.mark.parametrize("part", ["simpart", "refpart"])
def test_reference_project_live_review_persists_the_measured_program(
    bench_copy: Any, part: str
) -> None:
    layout, store = bench_copy
    if part == "refpart":
        declare_reference_setup(CamState(layout, store))
    else:
        declare_drill_setup(CamState(layout, store))
    cad = CadOps(layout, store, backend=UnsafeLocalBackend())
    seed_minimal_ledger(cad)
    seen = []

    class Reviewer:
        def call(self, request: Any) -> ReviewerResponse:
            seen.append(request)
            return ReviewerResponse(
                findings=tuple(
                    {"id": identifier, "verdict": "pass", "channel": "numeric", "evidence": "claim"}
                    for identifier in [*(r["id"] for r in request.context.requirements), "s-op1"]
                )
            )

    report = TerminationReviewService(cad, Reviewer()).review(
        request="Reference machining", run_id="cam-reference-live", parts=(part,)
    )
    assert report.error is None and seen
    measured = seen[0].context.programs[0]
    assert measured["coverage"]["verdict"] == "covered"
    assert measured["round_trip"]["verdict"] == "round_trip_identical"
    assert measured["simulation"]["verdict"] == "matches_at_samples"
    assert measured["collision"]["verdict"] == "no_collision_at_samples_in_declared_scene"
    assert {op["op"] for op in measured["operations"]} == (
        {"op-pocket", "op-drill"} if part == "refpart" else {"op-drill"}
    )
    assert measured["source_artifact_ref"].startswith("artifact:build:")
    assert "clampbar" in measured["records"]["artifact_refs"]
    assert report.programs[0] == measured
    assert "s-op1" in report.unknown_ids  # model cannot assert CAM authority, even on success
    assert projected_statuses(store)[0] == measured
    assert not (layout.store_root / "exports").exists()
