"""R1/R2: a captured dependency pointer or resolver is not current authority."""

import json
import math
from contextlib import ExitStack, contextmanager
from typing import Any

import pytest
from hephaestus.agent_bridge.review import TerminationReviewService, run_review_ladder
from hephaestus.core import cam_check
from hephaestus.core.cam_epoch import current_programs
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.registry._pins import write_pins
from test_epoch_storage import unavailable
from test_live_epoch import Reviewer, assert_measured, prepare, review


def measured(row: Any) -> None:
    assert_measured(row)
    sim = row["simulation"]
    assert sim["common_mm3"] == pytest.approx(3600 - math.pi * 2.5**2 * 4, abs=1e-6)
    for key in ("a_only_mm3", "b_only_mm3", "max_deviation_mm"):
        assert sim[key] == pytest.approx(0, abs=1e-6)
    assert row["coverage"]["verdict"] == "covered"
    assert row["collision"]["samples_evaluated"] > 0
    assert row["collision"]["scene"]


@contextmanager
def damaged(store: Any, blob: str, mode: str) -> Any:
    if mode != "corrupt":
        with unavailable(store, f"artifact:cam_dependency:{blob}", mode):
            yield
    else:
        path = store.blobs.path_for(blob)
        before = path.read_bytes()
        # Valid JSON but wrong content-addressed bytes, not just a parser error.
        path.write_bytes(before + b"\n")
        try:
            yield
        finally:
            path.write_bytes(before)
            assert path.read_bytes() == before


CASES = [
    (kind, mode, "review")
    for kind in ("setup", "stock", "fixture", "wcs", "operation", "config", "registries")
    for mode in ("missing", "unreadable", "corrupt")
] + [
    (kind, "missing", boundary)
    for kind in ("setup", "operation")
    for boundary in ("publication", "return", "setup", "bridge", "json", "human", "ladder")
]


@pytest.mark.parametrize("kind,mode,boundary", CASES)
def test_required_dependency_blocks_current_decision(
    bench_copy: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    kind: str,
    mode: str,
    boundary: str,
) -> None:
    from hephaestus.core.cli import main
    from hephaestus.core.project_store.projections import STATE_POINTER

    layout, store, cad = prepare(bench_copy)
    with ExitStack() as held:

        def damage() -> None:
            if kind in ("config", "registries"):
                refs = Publisher(layout, store).projections.state().program.input_refs
                blob = refs[kind]
            else:
                ledger = next(x for x in CamState(layout, store).ledgers() if kind == x.KIND_LABEL)
                blob = ledger.state().blob
            held.enter_context(damaged(store, blob, mode))

        if boundary in ("publication", "return"):
            original = cam_check._project

            def publish(*args: Any, **kwargs: Any) -> Any:
                if boundary == "publication":
                    damage()
                result = original(*args, **kwargs)
                if boundary == "return":
                    damage()
                return result

            monkeypatch.setattr(cam_check, "_project", publish)
            statuses, _ = cam_check.check_program(layout, store)
            assert statuses[0].blocking()
            row = statuses[0].to_json()
            raw = json.loads(store.blobs.get(store.blobs.read_pointer(STATE_POINTER)))
            history = store.blobs.get(raw["program"]["statuses_blob"])
            archived = json.loads(history)[0]
            measured(archived)
            assert archived["stale"] == []
            if boundary == "publication":
                assert raw["program"]["stale"]
            assert store.blobs.get(raw["program"]["statuses_blob"]) == history
        elif boundary == "setup":
            original = cam_check.current_statuses

            def final(*args: Any, **kwargs: Any) -> Any:
                damage()
                return original(*args, **kwargs)

            monkeypatch.setattr(cam_check, "current_statuses", final)
            status = cam_check.check_setup(layout, store, "s-op1")
            assert status.blocking()
            row = status.to_json()
        elif boundary in ("bridge", "json", "human"):
            original = cam_check.check_program

            def check(*args: Any, **kwargs: Any) -> Any:
                result = original(*args, **kwargs)
                assert not result[0][0].blocking()
                damage()
                return result

            monkeypatch.setattr(cam_check, "check_program", check)
            if boundary == "bridge":
                row = cad.check_program()["programs"][0]
            else:
                monkeypatch.chdir(layout.root)
                assert main(["cam", "check", *(["--json"] if boundary == "json" else [])]) == 1
                text = capsys.readouterr().out
                if boundary == "human":
                    assert "stale inputs:" in text and "historical measurements only" in text
                    return
                row = json.loads(text)["programs"][0]
        elif boundary == "review":
            report = review(cad, Reviewer(damage))
            assert not report.green and report.error is None
            row = report.programs[0]
        else:
            service = TerminationReviewService(cad, Reviewer())
            original = service.review

            def terminal(**kwargs: Any) -> Any:
                report = original(**kwargs)
                assert report.green and report.error is None
                measured(report.programs[0])
                damage()
                return report

            monkeypatch.setattr(service, "review", terminal)

            class Agent:
                def deliver(self, payload: Any) -> str:
                    return "completed"

            outcome = run_review_ladder(
                service,
                Agent(),
                request="Synthetic block",
                run_id="dependency-ladder",
                cad=cad,
                parts=("simpart",),
                max_cycles=1,
            )
            assert not outcome.green and outcome.terminal.unresolved
            return
        measured(row)
        assert row["stale"], row


def test_supplied_capture_is_live_but_snapshot_replay_is_historical(bench_copy: Any) -> None:
    layout, store, _ = prepare(bench_copy)
    states, resolver, _, registries = cam_check._capture(layout, store, layout.store_root)
    snapshot = Publisher(layout, store).projections.assemble_snapshot(layout.part_names())
    historical = cam_check.SnapshotProgramContext(
        layout,
        store,
        snapshot_ref=snapshot.ref,
        scratch=layout.store_root,
        tools=registries.tools,
    )
    before = historical.program("s-op1")
    measured(before)
    assert before["stale"] == []
    write_pins(layout.root, {})
    status = cam_check.check_setup(layout, store, "s-op1", states=states, resolver=resolver)
    measured(status.to_json())
    assert status.blocking() and "config" in status.stale
    replay = cam_check.SnapshotProgramContext(
        layout,
        store,
        snapshot_ref=snapshot.ref,
        scratch=layout.store_root,
        tools=registries.tools,
    ).program("s-op1")
    assert replay == before
    with current_programs(layout, store, (replay,)) as current:
        assert "config" in current[0]["stale"]
    assert historical.program("s-op1") == before


@pytest.mark.parametrize(
    "kind", ["setup", "stock", "fixture", "wcs", "operation", "config", "registries"]
)
@pytest.mark.parametrize("mode", ["missing", "unreadable", "corrupt"])
def test_historical_dependency_damage_is_a_typed_refusal(
    bench_copy: Any,
    kind: str,
    mode: str,
) -> None:
    from hephaestus.core.project_store.store import blob_hash_of_ref
    from hephaestus.core.registry import RegistrySet

    layout, store, _ = prepare(bench_copy)
    snapshot = Publisher(layout, store).projections.assemble_snapshot(layout.part_names())
    manifest = json.loads(store.blobs.get(blob_hash_of_ref(snapshot.ref)))
    refs = manifest["cam_inputs"]
    blob = refs[kind] if kind in ("config", "registries") else refs["declarations"][kind]
    tools = RegistrySet.open(layout.root).tools
    with damaged(store, blob, mode):
        row = cam_check.SnapshotProgramContext(
            layout,
            store,
            snapshot_ref=snapshot.ref,
            scratch=layout.store_root,
            tools=tools,
        ).program("s-op1")
        assert row["state"] == "unresolvable"
        assert row["reason"] == "incomplete_cam_snapshot"
        assert row["simulation"] is None


def test_missing_current_census_cannot_make_empty_review_green(bench_copy: Any) -> None:
    layout, store, _ = prepare(bench_copy)
    blob = CamState(layout, store).setups.state().blob
    with (
        damaged(store, blob, "missing"),
        current_programs(layout, store, (), complete=True) as rows,
    ):
        assert len(rows) == 1
        assert rows[0]["state"] == "unresolvable"
        assert rows[0]["reason"] == "input_epoch_changed"
        assert rows[0]["stale"] == ["declarations:setup:unavailable"]
