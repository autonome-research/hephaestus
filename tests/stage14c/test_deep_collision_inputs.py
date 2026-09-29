"""Nonvacuous collision-input proof, NOT a generated deep-cut success claim.

The generation contract refuses depth > flute/stickout. That contract cannot
produce a shank below stock entry from a fresh rectangular stock. These tests
exercise the collision consumer with explicit parsed positioning inputs; the
separate generated deep-pocket gate remains owed, not waived by these tests.
"""

from dataclasses import replace
from typing import Any

import pytest
from _g14c import check_kwargs, declare_deep_setup
from hephaestus.core.assembly import AnchorResolver
from hephaestus.core.cam_check import (
    CAM_COLLISION_SUBSAMPLE,
    IN_PROCESS_STOCK_STAMP,
    REFERENCE_POST,
    SceneBody,
    _collision_grid,
    collision_check,
    resolve_scene,
)
from hephaestus.core.cam_text import emit_program, parse_program
from hephaestus.core.machining import generate_setup, resolve_setup
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.publication import Publisher
from hephaestus.geom.toolpath import Move, MoveList, tool_solid


def test_deep_parsed_collision_input_is_inside_stock_and_not_a_stock_crash(
    bench_copy: Any,
    tmp_path: Any,
) -> None:
    from build123d import Align, Box, Pos
    from hephaestus.geom.measure import interference

    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_deep_setup(cam)
    resolver = AnchorResolver(layout, store, Publisher(layout, store), tmp_path)
    resolved = resolve_setup(layout, store, "s-deep", resolver=resolver, **check_kwargs())
    generated = generate_setup(resolved)
    assert not generated.refusals and all(not op.refusals for op in generated.operations)
    tool = resolved.operations[0].tool
    # One explicit positioning endpoint: world Z=2, WCS Z=-38 under a
    # world-Z=40 stock top. No cut, no stock-removal or reach approval claimed.
    point = (15.0, 10.0, -38.0)
    internal = MoveList((Move(kind="rapid", x=point[0], y=point[1], z=point[2]),))
    parsed = parse_program(emit_program(internal, REFERENCE_POST))
    assert parsed.to_json() == internal.to_json()
    moves = tuple(replace(m, op_id=generated.operations[0].op_id) for m in parsed.moves)
    program = replace(
        generated,
        move_list=MoveList(moves),
        operations=(replace(generated.operations[0], moves=moves),),
    )
    grid = _collision_grid(resolved, program)[::CAM_COLLISION_SUBSAMPLE]
    assert len(grid) == 1 and grid[0][2] == point
    stock = Pos(*resolved.stock_wcs_min_mm) * Box(
        *(
            hi - lo
            for lo, hi in zip(resolved.stock_wcs_min_mm, resolved.stock_wcs_max_mm, strict=True)
        ),
        align=(Align.MIN, Align.MIN, Align.MIN),
    )
    solids = tool_solid(
        diameter_mm=tool.diameter_mm,
        flute_length_mm=tool.flute_length_mm,
        shank_diameter_mm=tool.shank_diameter_mm,
        stickout_mm=tool.stickout_mm,
        holder_diameter_mm=tool.holder.diameter_mm,
        holder_length_mm=tool.holder.length_mm,
    )
    # Actual placed solids, not merely a nominal depth or an absence of findings.
    for body in (solids.shank, solids.holder):
        placed = Pos(*point) * body
        assert resolved.stock_wcs_max_mm[2] > placed.bounding_box().min.Z
        assert interference(placed, stock) > 1.0
    scene = resolve_scene(resolved, resolved.fixture, resolver)
    clear = collision_check(resolved, program, scene, subsample=CAM_COLLISION_SUBSAMPLE)
    assert clear.verdict == "no_collision_at_samples_in_declared_scene"
    assert not clear.events and clear.samples_evaluated == 1
    assert clear.to_json()[IN_PROCESS_STOCK_STAMP] is True
    advisory = next(f for f in clear.findings if f["reason"] == "holder_below_stock_top_at_samples")
    assert advisory["severity"] == "advisory"
    assert advisory["depth_mm"] == pytest.approx(20.0, abs=1e-9)
    assert not any(f["severity"] == "crash_risk" for f in clear.findings)
    # Mutation control: if stock WERE a scene body these same actual samples
    # would crash, proving this test detects reintroduction of undisturbed stock.
    with_stock = collision_check(
        resolved,
        program,
        (*scene, SceneBody("explicit-stock-control", stock)),
        subsample=CAM_COLLISION_SUBSAMPLE,
    )
    assert with_stock.verdict == "collision_at_samples"
    assert {e["body"] for e in with_stock.events} == {"shank", "holder"}
    assert all(e["scene_body"] == "explicit-stock-control" for e in with_stock.events)
    assert any(f["severity"] == "crash_risk" for f in with_stock.findings)


def test_generated_deep_reach_refusal_is_not_counted_as_collision_coverage(bench_copy: Any) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_deep_setup(cam)
    operation = cam.operations.state().active[0]
    cam.operations.update(operation.id, {"depth_mm": 38.0}, reason="reach contradiction control")
    resolved = resolve_setup(layout, store, "s-deep", **check_kwargs())
    program = generate_setup(resolved)
    assert not program.move_list.moves
    assert program.operations[0].refusals[0]["reason"] == "tool_too_short"
