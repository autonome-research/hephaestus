"""F11: historical measurements cannot authorize a different live input epoch."""

import json
import shutil
import threading
import time
from contextlib import contextmanager
from typing import Any

import pytest
from _g14c import REGISTRIES, build_part, declare_drill_setup
from hephaestus.agent_bridge.cad_ops import CadOps
from hephaestus.agent_bridge.review import (
    ReviewerResponse,
    TerminationReviewService,
    program_review_findings,
    run_review_ladder,
)
from hephaestus.core import cam_check
from hephaestus.core.executor.sandbox.unsafe import UnsafeLocalBackend
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.registry import merkle_digest
from hephaestus.core.registry._pins import RegistryPin, read_pins, write_pins
from hephaestus.testing.ledger import seed_minimal_ledger


class Reviewer:
    def __init__(self, mutate: Any = None) -> None:
        self.mutate = mutate

    def call(self, request: Any) -> ReviewerResponse:
        if self.mutate:
            self.mutate()
        return ReviewerResponse(
            findings=tuple(
                {"id": r["id"], "verdict": "pass", "channel": "numeric", "evidence": "claim"}
                for r in request.context.requirements
            )
        )


def prepare(bench_copy: Any) -> tuple[Any, Any, Any]:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    cad = CadOps(layout, store, backend=UnsafeLocalBackend())
    seed_minimal_ledger(cad)
    return layout, store, cad


def review(cad: Any, reviewer: Any) -> Any:
    return TerminationReviewService(cad, reviewer).review(
        request="Synthetic block", run_id="epoch-review", parts=("simpart",)
    )


@contextmanager
def phase_mutation(layout: Any, phase: str, mutate: Any) -> Any:
    entered = layout.store_root / f"test-{phase}-entered"
    release = layout.store_root / f"test-{phase}-release"
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            deadline = time.monotonic() + 15.0
            while not entered.exists() and time.monotonic() < deadline:
                time.sleep(0.005)
            assert entered.exists(), f"CAM worker never reached {phase} gate"
            mutate()
            release.write_text("release", encoding="utf-8")
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        yield {
            f"{phase}_entered_file": str(entered),
            f"{phase}_release_file": str(release),
        }
    finally:
        thread.join(20.0)
        assert not thread.is_alive(), f"{phase} mutator did not terminate"
        assert not errors


def assert_measured(row: Any) -> None:
    assert row["simulation"]["verdict"] == "matches_at_samples"
    assert row["simulation"]["samples_evaluated"] > 0
    assert row["records"]["tools"][0]["registry_digest"]


def test_actual_review_positive_and_midrun_pin_removal(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, store, cad = prepare(bench_copy)
    control = review(cad, Reviewer())
    assert control.green and control.error is None
    assert_measured(control.programs[0])
    with phase_mutation(layout, "generation", lambda: write_pins(layout.root, {})) as fault:
        original = cam_check.check_program

        def checked(*args: Any, **kwargs: Any) -> Any:
            return original(*args, **kwargs, fault=fault)

        monkeypatch.setattr(cam_check, "check_program", checked)
        result = review(cad, Reviewer())
    assert_measured(result.programs[0])
    assert not result.green and result.error is None
    assert "config" in result.programs[0]["stale"]
    assert program_review_findings(result.programs)
    assert program_review_findings(cam_check.projected_statuses(store))
    assert "config" not in control.programs[0].get("stale", [])
    # The stored simulation is a historical fact, not rewritten into a refusal.
    projection = Publisher(layout, store).projections.state().program
    historical = json.loads(store.blobs.get(projection.statuses_blob))
    assert_measured(historical[0])


def mutation(layout: Any, store: Any, kind: str) -> Any:
    cam = CamState(layout, store)
    if kind in ("setup", "stock", "fixture", "wcs", "operation"):
        ledger = next(x for x in cam.ledgers() if kind == x.KIND_LABEL)
        entry = ledger.state().active[0]
        return lambda: ledger.update(entry.id, {"note": "epoch changed"}, reason="F11 mutation")
    if kind == "pins":
        return lambda: write_pins(layout.root, {})
    if kind == "config":
        path = layout.root / "hephaestus.toml"
        return lambda: path.write_text(path.read_text() + "\n# changed config epoch\n")
    if kind in ("registry", "materials"):
        registry = "tools" if kind == "registry" else "materials"
        local = layout.root / f"local-{registry}"
        shutil.copytree(REGISTRIES / registry, local)
        pins = read_pins(layout.root)
        pins[registry] = RegistryPin(registry, f"local-{registry}", merkle_digest(local))
        write_pins(layout.root, pins)
        path = next(local.rglob("*.json"))
        return lambda: path.write_text(path.read_text() + "\n")
    path = layout.part_path("simpart")
    if kind == "source":
        return lambda: path.write_text(path.read_text() + "\n# source changed\n")
    assert kind == "artifact"

    def rebuild() -> None:
        before = Publisher(layout, store).current_bundle("simpart")["artifact_ref"]
        path.write_text(path.read_text().replace("30.0", "31.0"))
        build_part(layout, store, "simpart")
        assert Publisher(layout, store).current_bundle("simpart")["artifact_ref"] != before

    return rebuild


@pytest.mark.parametrize(
    "kind",
    [
        "setup",
        "stock",
        "fixture",
        "wcs",
        "operation",
        "pins",
        "config",
        "registry",
        "materials",
        "artifact",
        "source",
    ],
)
def test_final_reviewer_boundary_rechecks_actual_inputs(bench_copy: Any, kind: str) -> None:
    layout, store, cad = prepare(bench_copy)
    mutate = mutation(layout, store, kind)
    report = review(cad, Reviewer(mutate))
    assert_measured(report.programs[0])
    assert not report.green and report.error is None
    assert report.programs[0]["stale"]
    assert program_review_findings(report.programs)


@pytest.mark.parametrize("boundary", ["publication", "return", "subset", "setup", "recordless"])
def test_live_return_and_publication_do_not_promote_old_epoch(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    layout, store, _cad = prepare(bench_copy)
    phase = boundary if boundary in ("publication", "return") else "generation"
    with phase_mutation(layout, phase, lambda: write_pins(layout.root, {})) as fault:
        if boundary == "setup":
            statuses = (cam_check.check_setup(layout, store, "s-op1", fault=fault),)
        else:
            statuses, _ = cam_check.check_program(
                layout,
                store,
                ["s-op1"] if boundary == "subset" else None,
                record=boundary != "recordless",
                fault=fault,
            )
    assert_measured(statuses[0].to_json())
    assert statuses[0].blocking()
    assert "config" in statuses[0].to_json()["stale"]
    if boundary == "publication":
        # Persisted projection authority itself must be stale at publication,
        # not only lazily annotated on a later read.
        from hephaestus.core.project_store.projections import STATE_POINTER

        raw = json.loads(store.blobs.get(store.blobs.read_pointer(STATE_POINTER)))
        assert "config" in raw["program"]["stale"]


def test_ladder_rechecks_after_review_before_terminal(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, _store, cad = prepare(bench_copy)
    service = TerminationReviewService(cad, Reviewer())
    original = service.review

    def mutate(**kwargs: Any) -> Any:
        report = original(**kwargs)
        assert report.green
        write_pins(layout.root, {})
        return report

    monkeypatch.setattr(service, "review", mutate)

    class Agent:
        def deliver(self, payload: Any) -> str:
            return "completed"

    outcome = run_review_ladder(
        service,
        Agent(),
        request="Synthetic block",
        run_id="epoch-ladder",
        cad=cad,
        parts=("simpart",),
        max_cycles=1,
    )
    assert not outcome.green
    assert outcome.terminal.unresolved


def test_setup_added_during_review_of_empty_census_blocks(bench_copy: Any) -> None:
    layout, store = bench_copy
    cad = CadOps(layout, store, backend=UnsafeLocalBackend())
    seed_minimal_ledger(cad)
    result = review(cad, Reviewer(lambda: declare_drill_setup(CamState(layout, store))))
    assert not result.green
    assert program_review_findings(result.programs)


@pytest.mark.parametrize("surface", ["bridge", "json", "human"])
def test_surface_rechecks_after_engine_return(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any, surface: str
) -> None:
    from hephaestus.core.cli import main

    layout, _store, cad = prepare(bench_copy)
    original = cam_check.check_program

    def mutate(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        assert not result[0][0].blocking()  # real positive at engine return
        write_pins(layout.root, {})
        return result

    monkeypatch.setattr(cam_check, "check_program", mutate)
    if surface == "bridge":
        row = cad.check_program()["programs"][0]
        assert_measured(row)
        assert program_review_findings((row,))
    else:
        monkeypatch.chdir(layout.root)
        assert main(["cam", "check", *(["--json"] if surface == "json" else [])]) == 1
        text = capsys.readouterr().out
        if surface == "json":
            row = json.loads(text)["programs"][0]
            assert_measured(row)
            assert "config" in row["stale"]
        else:
            assert "stale inputs:" in text and "config" in text
            assert "historical measurements only" in text


@pytest.mark.parametrize(
    "kind", ["setup", "stock", "fixture", "wcs", "operation", "config", "registry", "artifact"]
)
def test_publication_validates_full_epoch(
    bench_copy: Any, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from hephaestus.core.project_store.projections import STATE_POINTER

    layout, store, _cad = prepare(bench_copy)
    change = mutation(layout, store, kind)
    with phase_mutation(layout, "publication", change) as fault:
        statuses, _ = cam_check.check_program(layout, store, fault=fault)
    assert_measured(statuses[0].to_json())
    assert statuses[0].blocking()
    raw = json.loads(store.blobs.get(store.blobs.read_pointer(STATE_POINTER)))
    assert raw["program"]["stale"]
    historical = json.loads(store.blobs.get(raw["program"]["statuses_blob"]))
    assert_measured(historical[0])
    assert historical[0]["stale"] == []


def test_guard_excludes_cooperating_writer_and_releases_on_exception(bench_copy: Any) -> None:
    import threading

    from hephaestus.core.cam_epoch import current_programs
    from hephaestus.core.project_store.layout import open_store
    from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager, part_lock

    from opstore import LeaseHeldError

    layout, store, cad = prepare(bench_copy)
    programs = cad.check_program()["programs"]
    assert not program_review_findings(programs)
    contended = threading.Event()
    release_writer = threading.Event()
    failures = []

    def writer() -> None:
        try:
            with open_store(layout) as other:
                # A positive rejected-acquisition edge, not a sleep asserting
                # that the writer probably has not run yet.
                for ref in (PROJECT_CONFIG_LOCK, part_lock("simpart")):
                    with pytest.raises(LeaseHeldError):
                        LockManager(other, timeout_s=0).acquire(ref)
                contended.set()
                assert release_writer.wait(10), "guard-release hang detector"
                CamState(layout, other).operations.update(
                    "op-drill", {"depth_mm": 5.0}, reason="concurrent edit"
                )
        except BaseException as exc:
            failures.append(exc)
            contended.set()

    thread = threading.Thread(target=writer)
    with (
        pytest.raises(RuntimeError, match="decision interrupted"),
        current_programs(layout, store, programs) as current,
    ):
        thread.start()
        assert contended.wait(10), "writer-contention hang detector"
        assert not failures
        assert not program_review_findings(current)
        raise RuntimeError("decision interrupted")
    release_writer.set()
    thread.join(10)
    assert not thread.is_alive(), "writer deadlocked after decision lock release"
    assert not failures
    with current_programs(layout, store, programs) as current:
        assert program_review_findings(current)
        assert "declarations:operation" in current[0]["stale"]


def test_historical_replay_is_unchanged_but_cannot_be_promoted(
    bench_copy: Any, tmp_path: Any
) -> None:
    from _g14c import check_kwargs
    from hephaestus.core.cam_epoch import current_programs

    layout, store, _cad = prepare(bench_copy)
    snapshot = Publisher(layout, store).projections.assemble_snapshot(layout.part_names())
    before = cam_check.SnapshotProgramContext(
        layout, store, snapshot_ref=snapshot.ref, scratch=tmp_path, **check_kwargs()
    ).program("s-op1")
    write_pins(layout.root, {})
    after = cam_check.SnapshotProgramContext(
        layout, store, snapshot_ref=snapshot.ref, scratch=tmp_path, **check_kwargs()
    ).program("s-op1")
    assert before == after
    assert_measured(after)
    assert after["stale"] == []
    with current_programs(layout, store, (after,)) as current:
        assert "config" in current[0]["stale"]
        assert program_review_findings(current)
    assert before == after


def test_registry_pin_commit_rejects_moved_config(bench_copy: Any) -> None:
    from hephaestus.core.cli_registry import _commit_pins
    from hephaestus.core.errors import ValidationError

    layout, _store = bench_copy
    path = layout.root / "hephaestus.toml"
    before = path.read_text()
    pins = read_pins(layout.root)
    # Outside the registry sections: write_pins intentionally rewrites those
    # sections, including their comments, while preserving unrelated content.
    changed = "# another writer\n" + before
    path.write_text(changed)
    with pytest.raises(ValidationError, match="config changed"):
        _commit_pins(layout.root, pins, before)
    assert path.read_text() == changed
    _commit_pins(layout.root, pins, path.read_text())
    assert "# another writer" in path.read_text()


def test_reviewer_does_not_hold_writer_locks(bench_copy: Any) -> None:
    import threading

    from hephaestus.core.project_store.layout import open_store

    layout, _store, cad = prepare(bench_copy)
    errors = []

    def mutate() -> None:
        def writer() -> None:
            try:
                with open_store(layout) as store:
                    CamState(layout, store).operations.update(
                        "op-drill", {"depth_mm": 5.0}, reason="writer during reviewer"
                    )
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=writer)
        thread.start()
        thread.join(10)  # hang detector, not a CAM performance allowance
        assert not thread.is_alive(), "reviewer held writer locks"
        assert not errors

    result = review(cad, Reviewer(mutate))
    assert_measured(result.programs[0])
    assert not result.green
    assert "declarations:operation" in result.programs[0]["stale"]


def test_newer_projection_cannot_launder_older_review(bench_copy: Any) -> None:
    layout, store, cad = prepare(bench_copy)
    newer = []

    def mutate() -> None:
        CamState(layout, store).operations.update(
            "op-drill", {"note": "new epoch same geometry"}, reason="another check"
        )
        rows = cad.check_program()["programs"]
        assert_measured(rows[0])
        assert not program_review_findings(rows)
        newer.extend(rows)

    result = review(cad, Reviewer(mutate))
    assert not result.green
    assert_measured(result.programs[0])
    assert "declarations:operation" in result.programs[0]["stale"]
    assert result.programs[0]["records"]["input_refs"] != newer[0]["records"]["input_refs"]
    assert not program_review_findings(cam_check.projected_statuses(store))
