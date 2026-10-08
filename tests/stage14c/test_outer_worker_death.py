# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0

"""Causal outer whole-CAM worker death and incomplete-authority regressions."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from _g14c import (
    SIMPART_SRC,
    build_part,
    declare_drill_setup,
    drill_op,
    stock_entry,
    wcs_entry,
)
from hephaestus.agent_bridge.review import program_review_findings
from hephaestus.core import cam_check
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.layout import open_store
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.store import blob_hash_of_ref
from test_live_epoch import Reviewer, prepare, review


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _assert_dead_refusal(row: dict[str, Any]) -> None:
    assert row["state"] == "unresolvable"
    assert row["reason"] == "cam_sim_child_died"
    refusal = next(item for item in row["refusals"] if item["reason"] == "cam_sim_child_died")
    assert refusal["data"]["lost"] == ["terminal_result", "publication", "return_authority"]
    assert row["records"].get("_check_complete") is None
    assert row["records"].get("_timeout_ops") is None
    assert program_review_findings((row,)) != ()


@contextmanager
def _kill_outer_worker(
    tmp_path: Path,
    phase: str,
    *,
    mutate: Any = None,
    native_delay: bool = False,
) -> Any:
    pid_file = tmp_path / f"{phase}-worker.pid"
    entered = tmp_path / f"{phase}-entered"
    release = tmp_path / f"{phase}-release"
    errors: list[BaseException] = []
    killed: list[int] = []

    def killer() -> None:
        try:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                if pid_file.exists() and entered.exists():
                    if mutate is not None:
                        mutate()
                    pid = int(pid_file.read_text(encoding="utf-8"))
                    os.kill(pid, signal.SIGKILL)
                    killed.append(pid)
                    return
                time.sleep(0.005)
            raise AssertionError(f"outer CAM worker never reached {phase} gate")
        except BaseException as exc:
            errors.append(exc)

    fault: dict[str, Any] = {
        "check_pid_file": str(pid_file),
        f"{phase}_entered_file": str(entered),
    }
    if native_delay:
        fault[f"slow_{phase}_native_s"] = 120.0
    else:
        fault[f"{phase}_release_file"] = str(release)
    thread = threading.Thread(target=killer, name=f"kill-cam-{phase}")
    thread.start()
    try:
        yield fault, killed
    finally:
        thread.join(25.0)
        assert not thread.is_alive(), f"outer CAM {phase} killer did not terminate"
        assert not errors
        assert len(killed) == 1


@contextmanager
def _kill_guardian_at_phase(tmp_path: Path, phase: str) -> Any:
    worker_file = tmp_path / f"{phase}-worker.pid"
    entered = tmp_path / f"{phase}-entered"
    errors: list[BaseException] = []
    observed: dict[str, int] = {}

    def killer() -> None:
        try:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                if worker_file.exists() and entered.exists():
                    worker = int(worker_file.read_text(encoding="utf-8"))
                    guardian = int(Path(f"/proc/{worker}/stat").read_text().split()[3])
                    observed.update(worker=worker, guardian=guardian)
                    os.kill(guardian, signal.SIGKILL)
                    return
                time.sleep(0.005)
            raise AssertionError(f"outer CAM worker never reached {phase} guardian gate")
        except BaseException as exc:
            errors.append(exc)

    fault = {
        "check_pid_file": str(worker_file),
        f"slow_{phase}_native_s": 30.0,
        f"{phase}_entered_file": str(entered),
    }
    thread = threading.Thread(target=killer, name=f"kill-cam-guardian-{phase}")
    thread.start()
    try:
        yield fault, observed
    finally:
        thread.join(25.0)
        assert not thread.is_alive(), f"outer CAM {phase} guardian killer did not terminate"
        assert not errors
        assert set(observed) == {"worker", "guardian"}


def _declare_second_setup(layout: Any, store: Any, cam: CamState) -> None:
    layout.part_path("simpart2").write_text(SIMPART_SRC, encoding="utf-8")
    build_part(layout, store, "simpart2")
    cam.stock.declare(stock_entry("simpart2", id="st-block-2"))
    cam.wcs.declare(wcs_entry("simpart2", id="w-g54-2"))
    cam.setups.declare(
        {
            "id": "s-op2",
            "spindle_axis": "+Z",
            "order": 2,
            "stock": "st-block-2",
            "fixture": "fx-post",
            "wcs": "w-g54-2",
            "tolerance": {
                "gouge_budget_mm3": 1.5,
                "rest_budget_mm3": 3.0,
                "max_deviation_mm": 0.5,
                "rejects_mm3": 1.5,
            },
            "provenance": {"assumed": True, "reason": "the gate's own fixture"},
        }
    )
    cam.operations.declare(drill_op("simpart2", id="op-drill-2", setup="s-op2"))


def test_full_program_outer_death_blocks_every_complete_setup_and_public_surface(
    bench_copy: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    from hephaestus.core.cli import main

    layout, store, cad = prepare(bench_copy)
    _declare_second_setup(layout, store, CamState(layout, store))

    with _kill_outer_worker(tmp_path, "publication") as (fault, killed):
        statuses, partial = cam_check.check_program(layout, store, timeout_s=30.0, fault=fault)

    assert partial is False
    assert [status.setup_id for status in statuses] == ["s-op1", "s-op2"]
    rows = [status.to_json() for status in statuses]
    for row in rows:
        _assert_dead_refusal(row)
        assert row["coverage"]["verdict"] == "covered"
        assert row["round_trip"]["verdict"] == "round_trip_identical"
        assert row["simulation"]["verdict"] == "matches_at_samples"
        assert row["collision"]["verdict"] == "no_collision_at_samples_in_declared_scene"
        assert status_blocking(row)
    numerical = {
        row["setup"]: _canonical({"simulation": row["simulation"], "collision": row["collision"]})
        for row in rows
    }
    with pytest.raises(ProcessLookupError):
        os.kill(killed[0], 0)
    assert Publisher(layout, store).projections.state().program is None

    # The exact causal rows must remain blocking on bridge, CLI and final-review surfaces.
    with monkeypatch.context() as patch:
        patch.setattr(cam_check, "check_program", lambda *args, **kwargs: (statuses, False))
        bridge = cad.check_program()
        assert all(status_blocking(row) for row in bridge["programs"])
        assert "_check_complete" not in _canonical(bridge).decode("utf-8")
        patch.chdir(layout.root)
        assert main(["cam", "check", "--json"]) == 1
        cli = json.loads(capsys.readouterr().out)
        assert all(status_blocking(row) for row in cli["programs"])
        report = review(cad, Reviewer())
        assert not report.green and report.error is None
        assert program_review_findings(report.programs)

    recovered, recovered_partial = cam_check.check_program(layout, store, timeout_s=30.0)
    assert not recovered_partial
    assert all(not status.blocking() for status in recovered)
    recovered_rows = {status.setup_id: status.to_json() for status in recovered}
    for setup_id, measured in numerical.items():
        assert (
            _canonical(
                {
                    "simulation": recovered_rows[setup_id]["simulation"],
                    "collision": recovered_rows[setup_id]["collision"],
                }
            )
            == measured
        )
    assert Publisher(layout, store).projections.state().program is not None


def status_blocking(row: dict[str, Any]) -> bool:
    return bool(program_review_findings((row,)))


def test_guardian_death_during_publication_delay_kills_worker_and_cannot_publish_late(
    bench_copy: Any, tmp_path: Path
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    started = time.monotonic()
    with _kill_guardian_at_phase(tmp_path, "publication") as (fault, observed):
        statuses, partial = cam_check.check_program(
            layout,
            store,
            timeout_s=8.0,
            fault=fault,
        )
    assert not partial
    assert time.monotonic() - started < 9.0
    assert len(statuses) == 1
    _assert_dead_refusal(statuses[0].to_json())
    with pytest.raises(ProcessLookupError):
        os.kill(observed["worker"], 0)
    assert Publisher(layout, store).projections.state().program is None

    recovered, recovered_partial = cam_check.check_program(layout, store, timeout_s=30.0)
    assert not recovered_partial and not recovered[0].blocking()
    assert Publisher(layout, store).projections.state().program is not None


def test_death_after_durable_completion_recovers_the_exact_authoritative_result(
    bench_copy: Any, tmp_path: Path
) -> None:
    """A lost pipe acknowledgement cannot contradict an accepted durable commit."""
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    _declare_second_setup(layout, store, cam)
    with _kill_outer_worker(tmp_path, "return") as (fault, killed):
        statuses, partial = cam_check.check_program(
            layout,
            store,
            timeout_s=30.0,
            fault=fault,
        )
    assert not partial
    assert [status.setup_id for status in statuses] == ["s-op1", "s-op2"]
    assert all(not status.blocking() for status in statuses)
    projection = Publisher(layout, store).projections.state().program
    projected = cam_check.projected_statuses(store)
    assert projection is not None
    assert projection.request_id and projection.completion_blob
    assert "completion_evidence_unavailable" not in projection.stale
    assert projected == tuple(status.to_json() for status in statuses)
    assert not program_review_findings(projected)
    with pytest.raises(ProcessLookupError):
        os.kill(killed[0], 0)


def test_failed_precommit_request_preserves_the_prior_valid_projection(
    bench_copy: Any, tmp_path: Path
) -> None:
    """A failed replacement never erases an earlier authoritative full run."""
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    healthy, partial = cam_check.check_program(layout, store, timeout_s=30.0)
    assert not partial and not healthy[0].blocking()
    before = Publisher(layout, store).projections.state().program
    assert before is not None

    with _kill_outer_worker(tmp_path, "publication") as (fault, _killed):
        failed, failed_partial = cam_check.check_program(
            layout,
            store,
            timeout_s=30.0,
            fault=fault,
        )
    assert not failed_partial
    _assert_dead_refusal(failed[0].to_json())
    after = Publisher(layout, store).projections.state().program
    assert after == before
    assert not program_review_findings(cam_check.projected_statuses(store))


def test_setup_outer_death_after_complete_progress_is_not_live_success(
    bench_copy: Any, tmp_path: Path
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    with _kill_outer_worker(tmp_path, "setup_return") as (fault, killed):
        status = cam_check.check_setup(layout, store, "s-op1", timeout_s=30.0, fault=fault)
    row = status.to_json()
    _assert_dead_refusal(row)
    assert row["simulation"]["samples_evaluated"] > 0
    assert status.blocking()
    with pytest.raises(ProcessLookupError):
        os.kill(killed[0], 0)
    recovered = cam_check.check_setup(layout, store, "s-op1", timeout_s=30.0)
    assert not recovered.blocking()


def test_outer_death_with_no_progress_is_an_explicit_program_refusal(
    bench_copy: Any, tmp_path: Path
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    with _kill_outer_worker(tmp_path, "capture", native_delay=True) as (fault, killed):
        statuses, partial = cam_check.check_program(layout, store, timeout_s=30.0, fault=fault)
    assert not partial
    assert len(statuses) == 1
    row = statuses[0].to_json()
    assert row["setup"] == "<all>"
    _assert_dead_refusal(row)
    assert any(refusal["reason"] == "cam_setup_census_unavailable" for refusal in row["refusals"])
    death = next(
        refusal for refusal in row["refusals"] if refusal["reason"] == "cam_sim_child_died"
    )
    assert death["data"]["setup_census"] == "unavailable"
    assert row["simulation"] is None
    with pytest.raises(ProcessLookupError):
        os.kill(killed[0], 0)


def test_selected_request_death_before_census_does_not_validate_or_invent_rows(
    bench_copy: Any, tmp_path: Path
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    with _kill_outer_worker(tmp_path, "capture", native_delay=True) as (fault, _killed):
        statuses, partial = cam_check.check_program(
            layout,
            store,
            ["s-op1"],
            timeout_s=30.0,
            fault=fault,
        )
    assert partial
    assert [status.setup_id for status in statuses] == ["<all>"]
    row = statuses[0].to_json()
    _assert_dead_refusal(row)
    census = next(
        refusal
        for refusal in row["refusals"]
        if refusal["reason"] == "cam_setup_census_unavailable"
    )
    assert census["data"] == {
        "requested_selection": ["s-op1"],
        "complete_active_census": False,
    }


def test_empty_captured_census_interruption_is_blocking_not_vacuously_complete(
    bench_copy: Any, tmp_path: Path
) -> None:
    layout, store = bench_copy
    with _kill_outer_worker(tmp_path, "census") as (fault, _killed):
        statuses, partial = cam_check.check_program(
            layout,
            store,
            timeout_s=30.0,
            fault=fault,
        )
    assert not partial
    assert [status.setup_id for status in statuses] == ["<all>"]
    row = statuses[0].to_json()
    _assert_dead_refusal(row)
    death = next(
        refusal for refusal in row["refusals"] if refusal["reason"] == "cam_sim_child_died"
    )
    assert death["data"]["setup_census"] == "captured"


@pytest.mark.parametrize(
    ("selection", "expected", "partial"),
    [
        (None, ["s-op1", "s-op2"], False),
        (["s-op2", "s-op1"], ["s-op2", "s-op1"], True),
    ],
)
def test_captured_ordered_census_blocks_every_unstarted_setup_on_death(
    bench_copy: Any,
    tmp_path: Path,
    selection: list[str] | None,
    expected: list[str],
    partial: bool,
) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    _declare_second_setup(layout, store, cam)
    with _kill_outer_worker(tmp_path, "census") as (fault, killed):
        statuses, observed_partial = cam_check.check_program(
            layout,
            store,
            selection,
            timeout_s=30.0,
            fault=fault,
        )
    assert observed_partial is partial
    assert [status.setup_id for status in statuses] == expected
    for row in (status.to_json() for status in statuses):
        _assert_dead_refusal(row)
        death = next(
            refusal for refusal in row["refusals"] if refusal["reason"] == "cam_sim_child_died"
        )
        assert death["data"]["setup_census"] == "captured"
        assert row["coverage"] is None
    with pytest.raises(ProcessLookupError):
        os.kill(killed[0], 0)
    assert Publisher(layout, store).projections.state().program is None


def test_captured_census_does_not_claim_a_concurrent_declaration_is_current(
    bench_copy: Any, tmp_path: Path
) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    _declare_second_setup(layout, store, cam)

    def declare_late() -> None:
        with open_store(layout) as mutation_store:
            CamState(layout, mutation_store).setups.declare(
                {
                    "id": "s-late",
                    "spindle_axis": "+Z",
                    "order": 3,
                    "stock": "st-block",
                    "fixture": "fx-post",
                    "wcs": "w-g54",
                    "tolerance": {
                        "gouge_budget_mm3": 1.5,
                        "rest_budget_mm3": 3.0,
                        "max_deviation_mm": 0.5,
                        "rejects_mm3": 1.5,
                    },
                    "provenance": {"assumed": True, "reason": "concurrent census test"},
                }
            )

    with _kill_outer_worker(tmp_path, "census", mutate=declare_late) as (fault, _killed):
        statuses, partial = cam_check.check_program(
            layout,
            store,
            timeout_s=30.0,
            fault=fault,
        )
    assert not partial
    assert [status.setup_id for status in statuses] == ["s-op1", "s-op2"]
    assert {entry.id for entry in CamState(layout, store).setups.state().active} == {
        "s-op1",
        "s-op2",
        "s-late",
    }
    for row in (status.to_json() for status in statuses):
        _assert_dead_refusal(row)
        death = next(
            refusal for refusal in row["refusals"] if refusal["reason"] == "cam_sim_child_died"
        )
        assert death["data"]["setup_census"] == "captured"
        assert "return_authority" in death["data"]["lost"]


def test_timeout_uses_captured_selected_census_and_never_leaves_progress_checked(
    bench_copy: Any, tmp_path: Path
) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    _declare_second_setup(layout, store, cam)
    entered = tmp_path / "collision-entered"
    started = time.monotonic()
    statuses, partial = cam_check.check_program(
        layout,
        store,
        ["s-op2", "s-op1"],
        timeout_s=4.0,
        fault={
            "slow_collision_native_s": 30.0,
            "collision_entered_file": str(entered),
        },
    )
    elapsed = time.monotonic() - started
    assert partial
    assert elapsed < 5.0
    assert [status.setup_id for status in statuses] == ["s-op2", "s-op1"]
    assert entered.exists()
    for status in statuses:
        row = status.to_json()
        assert row["state"] == "unresolvable"
        assert row["reason"] == "cam_sim_timeout"
        assert any(refusal["reason"] == "cam_sim_timeout" for refusal in row["refusals"])
    assert statuses[0].coverage is not None
    assert statuses[1].coverage is None
    assert Publisher(layout, store).projections.state().program is None


def test_outer_death_after_partial_progress_preserves_facts_but_refuses_authority(
    bench_copy: Any, tmp_path: Path
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    with _kill_outer_worker(tmp_path, "collision", native_delay=True) as (fault, killed):
        status = cam_check.check_setup(
            layout,
            store,
            "s-op1",
            timeout_s=30.0,
            fault=fault,
            simulate=False,
        )
    row = status.to_json()
    _assert_dead_refusal(row)
    assert row["coverage"]["verdict"] == "covered"
    assert row["round_trip"]["verdict"] == "round_trip_identical"
    assert row["collision"] is None
    with pytest.raises(ProcessLookupError):
        os.kill(killed[0], 0)


def test_corrupt_present_bytes_plus_outer_death_restore_exactly_and_never_publish(
    bench_copy: Any, tmp_path: Path
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    publisher = Publisher(layout, store)
    artifact_ref = publisher.current_bundle("simpart")["artifact_ref"]
    artifact_path = store.blobs.path_for(blob_hash_of_ref(artifact_ref))
    exact = artifact_path.read_bytes()
    historical: bytes | None = None

    def corrupt() -> None:
        artifact_path.write_bytes(b"nonempty-corrupt-native-artifact\n")

    try:
        with _kill_outer_worker(tmp_path, "publication", mutate=corrupt) as (fault, killed):
            statuses, partial = cam_check.check_program(layout, store, timeout_s=30.0, fault=fault)
        assert not partial
        row = statuses[0].to_json()
        _assert_dead_refusal(row)
        historical = _canonical({"simulation": row["simulation"], "collision": row["collision"]})
        assert row["simulation"]["verdict"] == "matches_at_samples"
        assert artifact_path.read_bytes() != exact
        assert hashlib.sha256(artifact_path.read_bytes()).digest() != hashlib.sha256(exact).digest()
        assert publisher.projections.state().program is None
        with pytest.raises(ProcessLookupError):
            os.kill(killed[0], 0)
    finally:
        artifact_path.write_bytes(exact)
    assert artifact_path.read_bytes() == exact

    recovered, partial = cam_check.check_program(layout, store, timeout_s=30.0)
    assert not partial and not recovered[0].blocking()
    assert (
        _canonical(
            {
                "simulation": recovered[0].to_json()["simulation"],
                "collision": recovered[0].to_json()["collision"],
            }
        )
        == historical
    )
