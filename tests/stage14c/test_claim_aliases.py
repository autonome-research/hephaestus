"""Distinct tag strings naming one published topology are not distinct features."""

from typing import Any

from _g14c import (
    CLAMPBAR_SRC,
    SIMPART_SRC,
    build_part,
    check_kwargs,
    declare_drill_setup,
    drill_op,
    make_project,
    setup_entry,
)
from hephaestus.core.cam_check import check_setup
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.layout import open_store


def test_alias_duplicate_and_setup_withdrawal_reactivation(tmp_path: Any) -> None:
    layout = make_project(
        tmp_path / "project",
        {
            "simpart": SIMPART_SRC + 'tag(cyls[0], "drill_alias")\n',
            "clampbar": CLAMPBAR_SRC,
        },
    )
    with open_store(layout) as store:
        for part in layout.part_names():
            build_part(layout, store, part)
        cam = CamState(layout, store)
        declare_drill_setup(cam)
        cam.setups.declare(setup_entry(id="s-op2", order=2))
        cam.operations.declare(
            drill_op(tag="drill_alias", id="op-alias", setup="s-op2", depth_mm=999.0)
        )
        for active in (True, False, True):
            if not active:
                cam.setups.withdraw("s-op2", reason="withdraw duplicate setup")
            elif cam.setups.state().by_id["s-op2"].withdrawn:
                cam.setups.update("s-op2", {"withdrawn": False}, reason="reactivate")
            result = check_setup(layout, store, "s-op1", **check_kwargs(), simulate=False)
            if active:
                assert result.coverage.verdict == "uncovered"
                assert {row["tag"] for row in result.coverage.uncovered} == {
                    "simpart:drill_a",
                    "simpart:drill_alias",
                }
                assert all(
                    row["reason"] == "duplicate_feature_claim" for row in result.coverage.uncovered
                )
            else:
                assert result.coverage.verdict == "covered"
