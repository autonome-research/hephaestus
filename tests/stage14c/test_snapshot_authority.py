"""Frozen CAM inputs must survive edits before first access, not only memoization."""

from typing import Any

import pytest
from _g14c import build_part, check_kwargs, declare_drill_setup
from hephaestus.core.cam_check import SnapshotProgramContext, check_program, projected_statuses
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.publication import Publisher


def test_lazy_context_freezes_declarations_and_artifact_before_first_read(
    bench_copy: Any, tmp_path: Any
) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    snapshot = Publisher(layout, store).projections.assemble_snapshot(layout.part_names())
    context = SnapshotProgramContext(
        layout, store, snapshot_ref=snapshot.ref, scratch=tmp_path, **check_kwargs()
    )
    generation = cam.operations.state().generation
    cam.operations.update("op-drill", {"depth_mm": 5.0}, reason="deliberate overdepth")
    script = layout.part_path("simpart")
    script.write_text(script.read_text().replace("radius=2.5", "radius=2.4"))
    build_part(layout, store, "simpart")
    result = context.program("s-op1")
    assert result["simulation"]["verdict"] == "matches_at_samples"
    assert result["records"]["generations"]["operation"] == generation
    assert result["source_artifact_ref"] == snapshot.manifest["parts"]["simpart"]["artifact_ref"]


def test_mutation_during_check_cannot_stamp_old_result_with_new_generation(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hephaestus.core import cam_check

    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    generation = cam.operations.state().generation
    # Full runs now compute privately, then guard publication/return. Keep
    # the mutation at the computation/publication seam, not on an unused API.
    original = cam_check._check_captured_setup

    def mutate_after_check(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        cam.operations.update("op-drill", {"depth_mm": 5.0}, reason="concurrent edit")
        return result

    monkeypatch.setattr(cam_check, "_check_captured_setup", mutate_after_check)
    statuses, _ = check_program(layout, store, **check_kwargs())
    projection = Publisher(layout, store).projections.state().program
    assert statuses[0].simulation.verdict == "matches_at_samples"
    assert projection.operation_generation == generation
    assert "declarations" in projection.stale


def test_same_historical_ref_replays_cam_after_ledger_and_pin_changes(
    bench_copy: Any, tmp_path: Any
) -> None:
    from hephaestus.core.registry._pins import write_pins

    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    snapshot = Publisher(layout, store).projections.assemble_snapshot(layout.part_names())
    first = SnapshotProgramContext(
        layout, store, snapshot_ref=snapshot.ref, scratch=tmp_path, **check_kwargs()
    ).program("s-op1")
    cam.operations.update("op-drill", {"depth_mm": 5.0}, reason="overdepth")
    write_pins(layout.root, {})
    second = SnapshotProgramContext(
        layout, store, snapshot_ref=snapshot.ref, scratch=tmp_path, **check_kwargs()
    ).program("s-op1")
    assert first == second
    assert second["simulation"]["verdict"] == "matches_at_samples"
    newer = Publisher(layout, store).projections.assemble_snapshot(layout.part_names())
    assert newer.ref != snapshot.ref
    refused = SnapshotProgramContext(
        layout, store, snapshot_ref=newer.ref, scratch=tmp_path, **check_kwargs()
    ).program("s-op1")
    assert refused["reason"] == "registry_unpinned"


@pytest.mark.parametrize("kind", ["setup", "stock", "fixture", "wcs", "operation", "config"])
def test_subsequent_edits_restale_projection_and_block_projected_review(
    bench_copy: Any, kind: str
) -> None:
    from hephaestus.agent_bridge.review import program_review_findings
    from hephaestus.core.registry._pins import write_pins

    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    check_program(layout, store)
    assert not Publisher(layout, store).projections.state().program.stale
    if kind == "config":
        write_pins(layout.root, {})
    else:
        ledger = next(item for item in cam.ledgers() if kind == item.KIND_LABEL)
        ledger.update(ledger.state().active[0].id, {"note": "subsequent edit"}, reason="edit")
    projection = Publisher(layout, store).projections.state().program
    assert ("config" if kind == "config" else f"declarations:{kind}") in projection.stale
    assert program_review_findings(projected_statuses(store))


def test_incomplete_historical_cam_snapshot_is_explicitly_refused(
    bench_copy: Any, tmp_path: Any
) -> None:
    from opstore import canonical_json

    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    snapshot = Publisher(layout, store).projections.assemble_snapshot(layout.part_names())
    legacy = dict(snapshot.manifest)
    del legacy["cam_inputs"]
    blob = store.blobs.put(canonical_json(legacy).encode())
    result = SnapshotProgramContext(
        layout,
        store,
        snapshot_ref=f"artifact:project-snapshot:{blob}",
        scratch=tmp_path,
        **check_kwargs(),
    ).program("s-op1")
    assert result["state"] == "unresolvable"
    assert result["reason"] == "incomplete_cam_snapshot"
