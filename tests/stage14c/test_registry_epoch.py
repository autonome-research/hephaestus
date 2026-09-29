"""F5: pin authority belongs to a captured request, never to the bridge lifetime."""

from typing import Any

import pytest
from _g14c import declare_drill_setup
from hephaestus.agent_bridge.cad_ops import CadOps
from hephaestus.agent_bridge.review import program_review_findings
from hephaestus.core.executor.sandbox.unsafe import UnsafeLocalBackend
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.registry._pins import read_pins, write_pins


def test_reused_bridge_rechecks_removed_and_restored_pins(bench_copy: Any) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    cad = CadOps(layout, store, backend=UnsafeLocalBackend())
    assert cad.registries().tools.pinned  # explicitly prime the lifetime cache
    pins = read_pins(layout.root)
    first = cad.check_program()["programs"][0]
    assert not program_review_findings((first,))
    write_pins(layout.root, {})
    second = cad.check_program()["programs"][0]
    assert second["reason"] == "registry_unpinned"
    assert program_review_findings((second,))
    from hephaestus.agent_bridge.review import ReviewerResponse, TerminationReviewService
    from hephaestus.testing.ledger import seed_minimal_ledger

    seed_minimal_ledger(cad)

    class Reviewer:
        def call(self, request: Any) -> ReviewerResponse:
            return ReviewerResponse(
                findings=tuple(
                    {"id": e["id"], "verdict": "pass", "channel": "numeric", "evidence": "claim"}
                    for e in request.context.requirements
                )
            )

    report = TerminationReviewService(cad, Reviewer()).review(
        request="A synthetic block", run_id="removed-pins-review", parts=("simpart",)
    )
    assert report.error is None
    assert not report.green and report.programs[0]["reason"] == "registry_unpinned"
    assert any(f.harness for f in report.findings)
    write_pins(layout.root, pins)
    third = cad.check_program()["programs"][0]
    assert not program_review_findings((third,))


def test_midrun_pin_edit_does_not_redirect_captured_bytes_but_next_request_refuses(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hephaestus.core import cam_check

    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    cad = CadOps(layout, store, backend=UnsafeLocalBackend())
    from test_live_epoch import phase_mutation

    with phase_mutation(layout, "generation", lambda: write_pins(layout.root, {})) as fault:
        original = cam_check.check_program

        def checked(*args: Any, **kwargs: Any) -> Any:
            return original(*args, **kwargs, fault=fault)

        monkeypatch.setattr(cam_check, "check_program", checked)
        first = cad.check_program()["programs"][0]
    assert first["simulation"]["verdict"] == "matches_at_samples"
    assert first["records"]["tools"][0]["registry_digest"]
    second = cad.check_program()["programs"][0]
    assert second["reason"] == "registry_unpinned"
    assert program_review_findings((second,))
