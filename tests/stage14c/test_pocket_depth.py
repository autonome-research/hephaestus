"""F4 / G14C7: a real pocket's declared depth is measured from stock entry."""

import math
from typing import Any

import pytest
from _g14c import (
    CLAMPBAR_SRC,
    build_part,
    check_kwargs,
    fixture_entry,
    make_project,
    provenance,
    setup_entry,
    stock_entry,
    wcs_entry,
)
from hephaestus.core.cam_check import CAM_VERDICT_MARGIN, check_setup
from hephaestus.core.machining import generate_setup, resolve_setup
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.layout import open_store

POCKET = """body = Pos(15,10,3) * Box(30,20,6)
cut = Pos(12,8,2) * extrude(RectangleRounded(8,8,3), amount=4)
body = body - cut
tag([f for f in body.faces().filter_by(Axis.Z) if abs(f.center().Z-2)<1e-6][0], "pocket_test")
tag([f for f in body.faces().filter_by(Axis.Z) if abs(f.center().Z-6)<1e-6][0], "datum_top")
part.geometry = body
"""
# The planar footprint is a 2x2 square expanded by a radius-3 disk.
AREA = 4 + 4 * 2 * 3 + math.pi * 3**2
# Sampling scallops bound the directed volume error by <1 mm3 here; this
# rejects a 1-mm wrong depth (56 mm3) by more than an order of magnitude.
VOLUME_ERROR_MM3 = 1.0


@pytest.mark.parametrize(
    "depth,verdict",
    [(4.0, "matches_at_samples"), (2.0, "rest_at_samples"), (5.0, "gouge_at_samples")],
)
def test_pocket_entry_final_depth_doc_and_directed_volumes(
    tmp_path: Any, depth: float, verdict: str
) -> None:
    layout = make_project(tmp_path / "project", {"simpart": POCKET, "clampbar": CLAMPBAR_SRC})
    with open_store(layout) as store:
        for part in layout.part_names():
            build_part(layout, store, part)
        cam = CamState(layout, store)
        cam.stock.declare(stock_entry())
        cam.fixtures.declare(fixture_entry())
        cam.wcs.declare(wcs_entry())
        cam.setups.declare(setup_entry())
        cam.operations.declare(
            {
                "id": "op-pocket",
                "setup": "s-op1",
                "kind": "pocket",
                "feature": "simpart:pocket_test",
                "tool": "em_6mm_3fl_carbide",
                "depth_mm": depth,
                "stepdown_mm": 2.0,
                "stepover_mm": 2.4,
                "provenance": provenance(),
            }
        )
        resolved = resolve_setup(layout, store, "s-op1", **check_kwargs())
        program = generate_setup(resolved)
        assert not program.refusals and not program.operations[0].refusals
        cuts = sorted(
            {
                resolved.frame.world_point((m.x, m.y, m.z))[2]
                for m in program.move_list.moves
                if m.kind == "linear"
            },
            reverse=True,
        )
        assert min(cuts) == 6.0 - depth  # independently known material entry, NOT floor+depth
        previous = 6.0
        for z in cuts:
            assert 0 < previous - z <= 2.0 <= resolved.operations[0].feeds.doc_mm
            previous = z
        status = check_setup(layout, store, "s-op1", **check_kwargs())
        assert not status.refusals
        sim = status.simulation
        assert sim.verdict == verdict
        if depth == 2.0:
            assert sim.a_only_mm3 == pytest.approx(2 * AREA, abs=VOLUME_ERROR_MM3)
            assert sim.a_only_mm3 >= CAM_VERDICT_MARGIN * sim.budgets["rest_budget_mm3"]
        elif depth == 5.0:
            assert sim.b_only_mm3 == pytest.approx(AREA, abs=VOLUME_ERROR_MM3)
            assert sim.b_only_mm3 >= CAM_VERDICT_MARGIN * sim.budgets["gouge_budget_mm3"]
        else:
            assert sim.a_only_mm3 * CAM_VERDICT_MARGIN < sim.budgets["rest_budget_mm3"]
            assert sim.b_only_mm3 * CAM_VERDICT_MARGIN < sim.budgets["gouge_budget_mm3"]
