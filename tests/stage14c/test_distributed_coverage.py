"""F12: the declaration census is global, not multi-setup stock simulation."""

from typing import Any

import pytest
from _g14c import (
    CLAMPBAR_SRC,
    SIMPART_SRC,
    build_part,
    declare_drill_setup,
    drill_op,
    make_project,
    setup_entry,
)
from hephaestus.core.cam_check import check_program, check_setup
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.layout import open_store


@pytest.fixture
def distributed(tmp_path: Any) -> Any:
    source = SIMPART_SRC.replace(
        "cyls = body.faces()",
        "body = body - Pos(22.0,10.0,4.0) * Cylinder(radius=2.5,height=4.0)\ncyls = body.faces()",
    ).replace(
        'tag(cyls[0], "drill_a")',
        "cyls = sorted(cyls, key=lambda f: f.center().X)\n"
        'tag(cyls[0], "drill_a")\ntag(cyls[1], "drill_b")',
    )
    layout = make_project(tmp_path / "project", {"simpart": source, "clampbar": CLAMPBAR_SRC})
    with open_store(layout) as store:
        for part in layout.part_names():
            build_part(layout, store, part)
        cam = CamState(layout, store)
        declare_drill_setup(cam)
        cam.operations.declare(drill_op(tag="drill_b", id="op-b"))
        control = check_setup(layout, store, "s-op1", simulate=False)
        assert control.coverage.verdict == "covered" and not control.refusals
        cam.setups.declare(setup_entry(id="s-op2", order=2))
        cam.operations.update("op-b", {"setup": "s-op2"}, reason="distribute unique claims")
        yield layout, store, cam


@pytest.mark.parametrize("selection", ["setup1", "setup2", "subset", "full"])
def test_distributed_unique_claims_are_covered(distributed: Any, selection: str) -> None:
    layout, store, _ = distributed
    if selection.startswith("setup"):
        rows = (check_setup(layout, store, "s-op" + selection[-1], simulate=False),)
    else:
        rows, partial = check_program(layout, store, ["s-op1"] if selection == "subset" else None)
        assert partial == (selection == "subset")
    for row in rows:
        assert row.coverage.verdict == "covered"
        assert row.coverage.uncovered == ()
        assert {item["operation"] for item in row.coverage.covered} == {"op-drill", "op-b"}
        # No claim that either setup alone removes both bores, or that their
        # separate rectangular stocks describe in-process stock transitions.


@pytest.mark.parametrize(
    "change", ["missing", "withdrawn_setup", "refused", "unresolved", "duplicate"]
)
def test_other_setup_cannot_hide_a_missing_or_refused_claim(distributed: Any, change: str) -> None:
    layout, store, cam = distributed
    if change == "missing":
        cam.operations.withdraw("op-b", reason="missing claimant")
    elif change == "withdrawn_setup":
        cam.setups.withdraw("s-op2", reason="inactive claimant")
    elif change == "refused":
        cam.operations.update("op-b", {"depth_mm": 999.0}, reason="refused reach")
    elif change == "unresolved":
        cam.setups.update("s-op2", {"wcs": "w-missing"}, reason="unresolved setup")
    else:
        cam.operations.declare(drill_op(tag="drill_b", id="op-duplicate"))
    row = check_setup(layout, store, "s-op1", simulate=False)
    assert row.coverage.verdict == "uncovered"
    bad = next(item for item in row.coverage.uncovered if item["tag"] == "simpart:drill_b")
    expected = (
        "no_operation"
        if change in ("missing", "withdrawn_setup")
        else "duplicate_feature_claim"
        if change == "duplicate"
        else "operation_refused"
    )
    assert bad["reason"] == expected
    if change in ("refused", "unresolved"):
        assert bad["operation"] == "op-b" and bad["refusal"]["reason"]
