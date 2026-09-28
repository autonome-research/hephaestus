"""World/WCS assertions over generated motion from real published artifacts."""

import pytest
from _g14b import (
    build_part,
    declare_baseline,
    make_project,
    materials_index,
    operation_entry,
    tools_index,
)
from hephaestus.core.machining import generate_setup, resolve_setup
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.layout import open_store
from hephaestus.core.project_store.publication import Publisher


@pytest.mark.parametrize(
    "axis,rotation",
    [
        ("+Z", "Rotation(0,0,0)"),
        ("-Z", "Rotation(0,0,0)"),
        ("+X", "Rotation(0,90,0)"),
        ("-X", "Rotation(0,90,0)"),
        ("+Y", "Rotation(90,0,0)"),
        ("-Y", "Rotation(90,0,0)"),
    ],
)
def test_six_spindle_directions_cut_in_the_declared_world_direction(
    tmp_path, axis, rotation
) -> None:
    source = f"""body = Pos(10,10,10) * Box(20,20,20)
body = body - Pos(10,10,10) * {rotation} * Cylinder(2.5,40)
tag(body.faces().filter_by(GeomType.CYLINDER)[0], "drill_hole")
part.geometry = body
"""
    layout = make_project(tmp_path / "project", {"bracket": source})
    store = open_store(layout)
    try:
        build_part(Publisher(layout, store), layout, "bracket")
        cam = CamState(layout, store)
        declare_baseline(cam)
        cam.stock.update("st-plate", {"extents_mm": [20.0, 20.0, 20.0]}, "cube")
        cam.wcs.update("w-g54", {"datum": "bracket"}, "whole part datum")
        cam.setups.update("s-op1", {"spindle_axis": axis}, "declared approach")
        cam.operations.declare(
            operation_entry(
                id="drill",
                kind="drill",
                feature="bracket:drill_hole",
                tool="drill_5mm_hss",
                depth_mm=20.0,
                stepdown_mm=20.0,
                stepover_mm=None,
            )
        )
        resolved = resolve_setup(
            layout,
            store,
            "s-op1",
            tools=tools_index(),
            materials=materials_index(),
            scratch=tmp_path,
        )
        program = generate_setup(resolved)
        assert not program.refusals and not program.operations[0].refusals
        moves = program.operations[0].moves
        assert moves[0].z == pytest.approx(5.0)
        assert moves[1].z == pytest.approx(-20.0)
        start = resolved.frame.world_point((moves[0].x, moves[0].y, moves[0].z))
        end = resolved.frame.world_point((moves[1].x, moves[1].y, moves[1].z))
        index = "XYZ".index(axis[1])
        sign = 1 if axis[0] == "+" else -1
        assert start[index] == pytest.approx(25 if sign == 1 else -5)
        assert end[index] == pytest.approx(0 if sign == 1 else 20)
        for i in range(3):
            if i != index:
                assert start[i] == pytest.approx(10.0)
                assert end[i] == pytest.approx(10.0)
        assert len(resolved.declaration_refs) == 5
        assert all(resolved.declaration_refs.values())
        assert not (layout.store_root / "exports").exists()
    finally:
        store.close()


@pytest.mark.parametrize("mode,origin_z", [("stock_top", 25), ("part_top", 20), ("datum", 14)])
def test_zero_modes_translate_moves_without_moving_the_world_cut(
    bench_copy, tmp_path, mode, origin_z
) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_baseline(cam)
    cam.stock.update("st-plate", {"extents_mm": [120.0, 80.0, 25.0]}, "stock allowance")
    cam.wcs.update("w-g54", {"datum": "bracket:pocket_rect", "z_zero": mode}, "datum")
    # Stock entry is world Z=25 and the independently known floor is Z=14.
    # The previous 6-mm declaration reached that floor only via F4's invented
    # floor+depth entry. Keep the exact world-floor/WCS assertions below.
    cam.operations.declare(operation_entry(depth_mm=11.0))
    resolved = resolve_setup(
        layout, store, "s-op1", tools=tools_index(), materials=materials_index(), scratch=tmp_path
    )
    program = generate_setup(resolved)
    assert not program.refusals and not program.operations[0].refusals
    assert resolved.frame.origin == pytest.approx((5.0, 5.0, origin_z))
    floor_moves = [m for m in program.move_list.moves if m.kind == "linear"]
    assert min(m.z for m in floor_moves) == pytest.approx(14 - origin_z)
    assert min(
        resolved.frame.world_point((m.x, m.y, m.z))[2] for m in floor_moves
    ) == pytest.approx(14.0)
