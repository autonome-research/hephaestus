# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false, reportMissingTypeStubs=false
"""G14C clauses 13 and 16: bounded execution and reproducibility.

Clause 13 is the ``COMPARE.md`` §5 gate-addendum shape applied to the removal
simulation: a fault-injected slow boolean under a short ceiling returns the
named ``cam_sim_timeout`` refusal CARRYING the moves already simulated,
naming the lost halves, with the cheap facts present — and the subprocess is
provably dead afterwards, by pid.

Clause 16 is the §4.4/§8 reproducibility posture: two FRESH interpreters give
identical move lists, sample grids and simulation records; the golden's
provenance sidecar names the (container image, OCCT version) pair and is
asserted against the running one — the golden binds only where its sidecar
matches, exactly as render goldens bind to their rasterizer.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from _g14c import check_kwargs, declare_drill_setup
from hephaestus.core.cam_check import check_setup, simulation_provenance
from hephaestus.core.project_store.cam import CamState

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "goldens" / "simulation.json"
SIDECAR = HERE / "goldens" / "simulation.sidecar.json"


# -- clause 13: cam_sim_timeout with partial facts and a dead subprocess ----


def test_a_slow_boolean_is_cam_sim_timeout_with_the_cheap_facts_and_a_dead_child(
    bench_copy: tuple[Any, Any], tmp_path: Path
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    pid_file = tmp_path / "child.pid"
    check_pid_file = tmp_path / "check.pid"
    status = check_setup(
        layout,
        store,
        "s-op1",
        **check_kwargs(),
        timeout_s=10.0,
        fault={
            "slow_boolean_s": 120,
            "pid_file": str(pid_file),
            "check_pid_file": str(check_pid_file),
        },
    )
    refusal = next(r for r in status.refusals if r["reason"] == "cam_sim_timeout")
    # The moves already simulated: the per-op progress streamed BEFORE the
    # boolean, so a ceiling kill costs the boolean, never the evidence.
    assert refusal["ops_simulated"] == [{"op": "op-drill", "samples": 37, "moves": 3}]
    assert refusal["moves_simulated"] == 3
    # Which halves were lost, by name.
    assert refusal["lost"] == ["removal_boolean", "surface_sampling"]
    assert refusal["timeout_s"] == 10.0
    assert "HEPHAESTUS_CAM_SIM_TIMEOUT_S" in str(refusal["message"])
    # The cheap facts are present — on the refusal AND as the record's own
    # coverage/round-trip halves (§5.8: computed first, streamed first).
    assert refusal["cheap"]["coverage"] == "covered"
    assert refusal["cheap"]["round_trip"] == "round_trip_identical"
    assert status.coverage is not None and status.round_trip is not None
    assert status.simulation is None
    # The owned group leader is reaped and its nested native worker is either
    # reaped or a non-running zombie awaiting init; neither can continue work.
    for path in (pid_file, check_pid_file):
        pid = int(path.read_text(encoding="utf-8"))
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split()[2]
        assert state == "Z"


def test_whole_check_kills_capture_and_native_collision_delays_and_recovers(
    bench_copy: tuple[Any, Any], tmp_path: Path
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    for phase, timeout_s in (("capture", 4.0), ("collision", 4.0)):
        check_pid = tmp_path / f"{phase}-check.pid"
        entered = tmp_path / f"{phase}-entered.pid"
        fault = {
            "check_pid_file": str(check_pid),
            f"slow_{phase}_native_s": 10.0,
            f"{phase}_entered_file": str(entered),
        }
        started = time.monotonic()
        status = check_setup(
            layout,
            store,
            "s-op1",
            **check_kwargs(),
            timeout_s=timeout_s,
            fault=fault,
            simulate=False,
        )
        elapsed = time.monotonic() - started
        refusal = next(item for item in status.refusals if item["reason"] == "cam_sim_timeout")
        assert refusal["timeout_s"] == timeout_s
        assert elapsed < timeout_s + 1.0
        assert entered.read_text(encoding="utf-8") == check_pid.read_text(encoding="utf-8")
        with pytest.raises(ProcessLookupError):
            os.kill(int(check_pid.read_text(encoding="utf-8")), 0)
        if phase == "collision":
            assert refusal["cheap"]["coverage"] == "covered"
            assert refusal["cheap"]["round_trip"] == "round_trip_identical"

    recovered = check_setup(
        layout, store, "s-op1", **check_kwargs(), timeout_s=20.0, simulate=False
    )
    assert recovered.collision is not None
    assert recovered.collision.verdict == "no_collision_at_samples_in_declared_scene"
    assert not any(item["reason"] == "cam_sim_timeout" for item in recovered.refusals)


def test_whole_check_timeout_cannot_publish_late(
    bench_copy: tuple[Any, Any], tmp_path: Path
) -> None:
    from hephaestus.core import cam_check
    from hephaestus.core.project_store.publication import Publisher

    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    check_pid = tmp_path / "publication-check.pid"
    entered = tmp_path / "publication-entered.pid"
    started = time.monotonic()
    statuses, partial = cam_check.check_program(
        layout,
        store,
        timeout_s=5.0,
        fault={
            "null_boolean": True,
            "check_pid_file": str(check_pid),
            "slow_publication_native_s": 30.0,
            "publication_entered_file": str(entered),
        },
    )
    elapsed = time.monotonic() - started
    assert not partial
    assert elapsed < 6.0
    timeout = next(item for item in statuses[-1].refusals if item["reason"] == "cam_sim_timeout")
    assert timeout["lost"] == ["publication", "return_authority"]
    assert statuses[-1].collision is not None
    assert statuses[-1].collision.verdict == "no_collision_at_samples_in_declared_scene"
    assert entered.read_text(encoding="utf-8") == check_pid.read_text(encoding="utf-8")
    with pytest.raises(ProcessLookupError):
        os.kill(int(check_pid.read_text(encoding="utf-8")), 0)
    assert Publisher(layout, store).projections.state().program is None


# -- clause 16: two processes, one record; the sidecar names the world ------


def _run_document(root: Path) -> str:
    completed = subprocess.run(
        [sys.executable, str(HERE / "_g14c_run.py"), str(root)],
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")[-2000:]
    return completed.stdout.decode("utf-8")


def test_two_processes_give_identical_moves_grids_and_simulation_records(
    ref_root: Path,
) -> None:
    first = _run_document(ref_root)
    second = _run_document(ref_root)
    assert first == second, "two fresh interpreters disagree on the same setup"
    document = json.loads(first)
    assert document["moves"] > 0 and len(document["grid"]) > 0
    assert document["simulation"]["verdict"] == "matches_at_samples"


def test_the_goldens_sidecar_names_the_image_and_occt_and_matches_or_pins(
    ref_root: Path,
) -> None:
    """The golden binds to a (container image, OCCT version) pair (§8): its
    sidecar is asserted against the running provenance. A mismatched pair
    fails by name, never skips: required CI must not pass without evidence."""
    sidecar = json.loads(SIDECAR.read_text(encoding="utf-8"))
    running = simulation_provenance()
    assert set(sidecar) == {"container_image", "occt_version"}
    assert sidecar == running, (
        f"simulation golden is pinned to {sidecar} and this run is {running}; "
        "the golden binds only inside its pinned image (CAM.md §8)"
    )
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    fresh = json.loads(_run_document(ref_root))["simulation"]
    assert fresh == golden, "the pinned-image simulation record drifted from its golden"
