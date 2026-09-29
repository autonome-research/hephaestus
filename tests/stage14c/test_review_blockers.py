"""Independent review F1/F2/F3/F10: actual published declarations cannot vanish."""

import json
from typing import Any

import pytest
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
from hephaestus.agent_bridge.review import program_review_findings
from hephaestus.core.cam_check import check_program, check_setup
from hephaestus.core.cli import main
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.layout import open_store


@pytest.mark.parametrize(
    "extra,empty,reason",
    [
        (
            'tag(Pos(100, 0, 0) * Box(2, 2, 2), "pocket_ghost")',
            False,
            "feature_anchor_unresolvable",
        ),
        ('tag(Pos(100, 0, 0) * Box(2, 2, 2), "keepout_ghost")', False, "undeclared_scene"),
        ('tag(top, "keepout_face")', False, "undeclared_scene"),
        ("", True, "undeclared_scene"),
        ('tag(body.solids()[0], "keepout_whole")', True, "undeclared_scene"),
        (
            'tag(body.solids()[0], "keepout_one")\ntag(body.solids()[0], "keepout_two")',
            True,
            "undeclared_scene",
        ),
    ],
)
def test_declared_geometry_never_disappears_from_cli_and_review(
    tmp_path: Any, monkeypatch: Any, capsys: Any, extra: str, empty: bool, reason: str
) -> None:
    layout = make_project(
        tmp_path / "project", {"simpart": SIMPART_SRC + extra + "\n", "clampbar": CLAMPBAR_SRC}
    )
    store = open_store(layout)
    try:
        for part in layout.part_names():
            build_part(layout, store, part)
        declare_drill_setup(
            CamState(layout, store), fixture_overrides={"members": []} if empty else None
        )
        monkeypatch.chdir(layout.root)
        assert main(["cam", "check", "--json"]) == 1
        program = json.loads(capsys.readouterr().out)["programs"][0]
        assert program["simulation"]["verdict"] == "matches_at_samples"
        assert program_review_findings((program,))
        if reason == "feature_anchor_unresolvable":
            assert program["coverage"]["verdict"] == "uncovered"
            assert any(
                row["tag"] == "simpart:pocket_ghost" and row["reason"] == reason
                for row in program["coverage"]["uncovered"]
            )
        else:
            assert program["collision"]["state"] == "unresolvable"
            assert any(r["reason"] == reason for r in program["refusals"])
            if "ghost" in extra:
                assert "keepout_ghost" in str(program["refusals"])
            if "keepout_face" in extra:
                assert "keepout_face" in str(program["refusals"])
    finally:
        store.close()


@pytest.mark.parametrize("subset", [None, ["s-op1"], ["s-op2"]])
def test_cross_setup_duplicate_claims_block_even_subset_checks(
    bench_copy: Any, subset: Any
) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    cam.setups.declare(setup_entry(id="s-op2", order=2))
    cam.operations.declare(drill_op(id="op-again", setup="s-op2"))
    statuses, _ = check_program(layout, store, subset, **check_kwargs())
    for status in statuses:
        assert status.simulation.verdict == "matches_at_samples"
        assert status.coverage.verdict == "uncovered"
        duplicate = next(
            r for r in status.coverage.uncovered if r["reason"] == "duplicate_feature_claim"
        )
        assert duplicate["tag"] == "simpart:drill_a"
        assert set(duplicate["operations"]) == {"op-drill", "op-again"}
        assert set(duplicate["setups"]) == {"s-op1", "s-op2"}
        assert program_review_findings((status.to_json(),))
    cam.operations.withdraw("op-again", reason="remove duplicate")
    status = check_setup(layout, store, "s-op1", **check_kwargs())
    assert status.coverage.verdict == "covered" and not status.blocking()


@pytest.mark.parametrize("overlap", [float("nan"), float("inf"), -1.0])
def test_collision_measurement_failure_is_not_zero_overlap(
    bench_copy: Any, monkeypatch: Any, capsys: Any, overlap: float
) -> None:
    from hephaestus.core import cam_check

    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    original = cam_check.check_program

    def checked(*args: Any, **kwargs: Any) -> Any:
        return original(*args, **kwargs, fault={"collision_overlap": overlap})

    monkeypatch.setattr(cam_check, "check_program", checked)
    monkeypatch.chdir(layout.root)
    assert main(["cam", "check", "--json"]) == 1
    program = json.loads(capsys.readouterr().out)["programs"][0]
    assert program["collision"]["state"] == "unresolvable"
    assert program["collision"]["reason"] == "undeclared_scene"
    assert "invalid collision volume" in program["collision"]["detail"]
    assert program_review_findings((program,))
