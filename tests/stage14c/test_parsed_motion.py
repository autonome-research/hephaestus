"""The simulator consumes the same bytes the round-trip checked, not precursors."""

from dataclasses import replace
from typing import Any

import pytest
from _g14c import check_kwargs, declare_drill_setup
from hephaestus.core import cam_check
from hephaestus.core.cam_text import emit_program as real_emit
from hephaestus.core.project_store.cam import CamState
from hephaestus.geom.toolpath import MoveList


def test_parsed_rounded_coordinates_reach_the_simulation_worker(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    generate = cam_check.generate_setup
    captured = []

    def slightly_displaced(resolved: Any) -> Any:
        program = generate(resolved)
        ops = tuple(
            replace(op, moves=tuple(replace(m, x=m.x + 0.0000004) for m in op.moves))
            for op in program.operations
        )
        return replace(
            program,
            operations=ops,
            move_list=MoveList(moves=tuple(m for op in ops for m in op.moves)),
        )

    def observe(spec: Any, **kwargs: Any) -> Any:
        captured.append(spec)
        return None, ("removal_boolean_failed", "observation seam"), ()

    monkeypatch.setattr(cam_check, "generate_setup", slightly_displaced)
    monkeypatch.setattr(cam_check, "_bounded_sim", observe)
    status = cam_check._check_setup_local(layout, store, "s-op1", **check_kwargs())
    assert status.round_trip.verdict == "round_trip_identical"
    assert captured
    assert {m["x"] for m in captured[0]["ops"][0]["moves"]} == {10.0}


def test_divergent_post_never_simulates_the_internal_path(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))

    def drop_block(moves: Any, post: Any) -> bytes:
        return real_emit(MoveList(moves=moves.moves[:-1]), post)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("native checks must not substitute internal motion after divergence")

    monkeypatch.setattr(cam_check, "emit_program", drop_block)
    monkeypatch.setattr(cam_check, "_bounded_sim", forbidden)
    monkeypatch.setattr(cam_check, "collision_check", forbidden)
    status = cam_check._check_setup_local(layout, store, "s-op1", **check_kwargs())
    assert status.round_trip.verdict == "round_trip_diverged"
    assert status.simulation is None and status.collision is None
    assert status.blocking()
