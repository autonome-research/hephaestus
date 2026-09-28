"""Collision samples include declared travel; arcs are never sampled as chords."""

import math
from dataclasses import replace
from typing import Any

import pytest
from _g14c import check_kwargs, declare_drill_setup
from build123d import Box, Pos
from hephaestus.core.cam_check import SceneBody, collision_check, grid_placements
from hephaestus.core.machining import generate_setup, resolve_setup
from hephaestus.core.project_store.cam import CamState
from hephaestus.geom.toolpath import Move, MoveList


@pytest.mark.parametrize("kind, sign", [("arc_ccw", 1), ("arc_cw", -1)])
def test_semicircular_samples_follow_the_arc_not_the_chord(kind: str, sign: int) -> None:
    moves = (Move(kind="rapid", x=5, y=0, z=0), Move(kind=kind, x=-5, y=0, z=0, i=-5, j=0))
    grid = grid_placements(moves, 0.25)
    assert len(grid) == math.ceil(5 * math.pi / 0.25) + 1
    assert all(math.hypot(p[0], p[1]) == pytest.approx(5) for _, p in grid)
    assert max(sign * p[1] for _, p in grid) > 4.99


def test_mid_rapid_holder_collision_is_measured(bench_copy: Any) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    resolved = resolve_setup(layout, store, "s-op1", **check_kwargs())
    generated = generate_setup(resolved)
    op = generated.operations[0]
    moves = (
        Move(kind="rapid", x=-60, y=0, z=0, op_id=op.op_id),
        Move(kind="rapid", x=60, y=0, z=0, op_id=op.op_id),
    )
    program = replace(
        generated, operations=(replace(op, moves=moves),), move_list=MoveList(moves=moves)
    )
    scene = (SceneBody("mid-travel-clamp", Pos(0, 0, 65) * Box(2, 2, 10)),)
    report = collision_check(resolved, program, scene, subsample=8)
    assert report.verdict == "collision_at_samples"
    assert any(e["move"] == 1 and e["body"] == "holder" for e in report.events)
    assert not any(e["move"] == 0 for e in report.events)  # first destination clears
    assert report.booleans_evaluated == report.samples_evaluated * 2
