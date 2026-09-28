"""Real paths, not hand-authored result records, exercise bounded generation."""

from dataclasses import replace
from itertools import pairwise

import pytest
from _g14b import declare_baseline, materials_index, operation_entry, tools_index
from hephaestus.core.machining import generate_setup, resolve_setup
from hephaestus.core.project_store.cam import CamState


def resolve(bench_copy, tmp_path, **overrides):
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_baseline(cam)
    cam.operations.declare(operation_entry(**overrides))
    return resolve_setup(
        layout, store, "s-op1", tools=tools_index(), materials=materials_index(), scratch=tmp_path
    )


def test_profile_is_compensated_layered_and_has_measured_tabs(bench_copy, tmp_path) -> None:
    resolved = resolve(
        bench_copy,
        tmp_path,
        kind="profile",
        feature="bracket:profile_outer",
        depth_mm=6.0,
        stepdown_mm=2.0,
        feed_mm_min=1200.0,
        rpm=9000.0,
        plunge_mm_min=300.0,
        doc_mm=3.0,
        tabs={"count": 4, "width_mm": 5.0, "height_mm": 1.0},
    )
    program = generate_setup(resolved)
    op = program.operations[0]
    assert not op.refusals and not program.refusals
    cuts = [m for m in op.moves if m.kind == "linear"]
    assert min(m.x for m in cuts) == pytest.approx(-3.0)
    assert max(m.x for m in cuts) == pytest.approx(123.0)
    assert min(m.y for m in cuts) == pytest.approx(-3.0)
    assert max(m.y for m in cuts) == pytest.approx(83.0)
    assert {-2.0, -4.0, -6.0}.issubset({m.z for m in cuts})
    raised_lengths = []
    for a, b in pairwise(op.moves):
        if a.z == b.z == -5.0 and a.kind == b.kind == "linear":
            raised_lengths.append(((a.x - b.x) ** 2 + (a.y - b.y) ** 2) ** 0.5)
    assert sum(raised_lengths) == pytest.approx(20.0)
    assert op.tabs_emitted == 4


def test_climb_changes_actual_motion_direction(bench_copy, tmp_path) -> None:
    resolved = resolve(bench_copy, tmp_path)
    reverse = replace(
        resolved,
        operations=(
            replace(
                resolved.operations[0], entry=replace(resolved.operations[0].entry, climb=False)
            ),
        ),
    )
    a, b = generate_setup(resolved), generate_setup(reverse)
    assert not a.operations[0].refusals and not b.operations[0].refusals
    assert a.move_list.serialize() != b.move_list.serialize()

    def winding(program):
        cuts = [m for m in program.operations[0].moves[:7] if m.kind == "linear"]
        return sum(a.x * b.y - b.x * a.y for a, b in pairwise(cuts))

    assert winding(a) < 0 < winding(b)


def test_declaring_before_dependencies_cannot_bypass_the_generation_cap(
    bench_copy, tmp_path
) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    cam.operations.declare(operation_entry(stepdown_mm=1e-100))
    declare_baseline(cam)
    resolved = resolve_setup(
        layout, store, "s-op1", tools=tools_index(), materials=materials_index(), scratch=tmp_path
    )
    program = generate_setup(resolved)
    assert program.refusals[0]["reason"] == "sample_cap_exceeded"
    assert program.refusals[0]["data"]["total_is_prefix"] is True
    assert program.samples_total > 200000
    assert not program.move_list.moves
    assert not program.operations[0].moves


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 10**400, True])
def test_move_records_refuse_nonfinite_coordinates(value) -> None:
    from hephaestus.geom.toolpath import Move

    with pytest.raises(ValueError, match="finite"):
        Move(kind="linear", x=value)


def test_declared_stepdown_cannot_disregard_the_transported_doc(bench_copy, tmp_path) -> None:
    resolved = resolve(bench_copy, tmp_path, stepdown_mm=6.0)
    program = generate_setup(resolved)
    assert program.operations[0].refusals[0]["reason"] == "doc_exceeds_tool_limit"
    assert not program.move_list.moves
