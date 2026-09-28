"""Frozen CAM inputs must survive edits before first access, not only memoization."""

from typing import Any

import pytest
from _g14c import build_part, check_kwargs, declare_drill_setup
from hephaestus.core.cam_check import SnapshotProgramContext, check_program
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
    original = cam_check.check_setup

    def mutate_after_check(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        cam.operations.update("op-drill", {"depth_mm": 5.0}, reason="concurrent edit")
        return result

    monkeypatch.setattr(cam_check, "check_setup", mutate_after_check)
    statuses, _ = check_program(layout, store, **check_kwargs())
    projection = Publisher(layout, store).projections.state().program
    assert statuses[0].simulation.verdict == "matches_at_samples"
    assert projection.operation_generation == generation
    assert "declarations" in projection.stale
