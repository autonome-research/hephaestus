"""F11 reviewer residuals: measured facts need available, unmixed live inputs."""

import json
import threading
import time
from contextlib import contextmanager
from typing import Any

import pytest
from hephaestus.agent_bridge.review import TerminationReviewService, run_review_ladder
from hephaestus.core import cam_check
from hephaestus.core.cam_epoch import native_integrity, stale_epoch
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.store import blob_hash_of_ref
from hephaestus.core.registry import RegistrySet
from hephaestus.core.registry._pins import read_pins, write_pins
from test_live_epoch import Reviewer, assert_measured, prepare, review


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


@contextmanager
def unavailable(store: Any, ref: str, mode: str) -> Any:
    """Park rather than delete evidence; restore exact bytes and permissions."""
    path = store.blobs.path_for(blob_hash_of_ref(ref))
    before = path.read_bytes()
    permissions = path.stat().st_mode
    parked = path.with_name(path.name + ".parked")
    if mode == "missing":
        path.rename(parked)
    elif mode == "unreadable":
        path.chmod(0)
    else:
        assert mode == "corrupt"
        path.write_bytes(b"nonempty-corrupt-native-dependency\n")
    try:
        yield
    finally:
        if mode == "missing":
            parked.rename(path)
        elif mode == "unreadable":
            path.chmod(permissions)
        else:
            path.write_bytes(before)
        assert path.read_bytes() == before


@pytest.mark.parametrize("identity", ["artifact", "bundle"])
@pytest.mark.parametrize("part", ["simpart", "clampbar"])
@pytest.mark.parametrize("mode", ["missing", "unreadable", "corrupt"])
@pytest.mark.parametrize(
    "boundary", ["publication", "return", "setup", "bridge", "json", "human", "review", "ladder"]
)
def test_unavailable_geometry_blocks_every_live_boundary(
    bench_copy: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    part: str,
    mode: str,
    boundary: str,
    identity: str,
) -> None:
    from contextlib import ExitStack

    from hephaestus.core.cli import main
    from hephaestus.core.project_store.projections import STATE_POINTER

    layout, store, cad = prepare(bench_copy)
    publisher = Publisher(layout, store)
    ref = publisher.current_bundle(part)["artifact_ref"]
    if identity == "bundle":
        ref = publisher.bundle_ref_for_artifact(part, ref)
    expected = f"{identity}_{'mismatched' if mode == 'corrupt' else 'unavailable'}:{part}"
    with ExitStack() as parked:

        def remove() -> None:
            parked.enter_context(unavailable(store, ref, mode))

        if boundary in ("publication", "return"):
            with phase_mutation(layout, boundary, remove) as fault:
                statuses, _ = cam_check.check_program(layout, store, fault=fault)
            row = statuses[0].to_json()
            assert statuses[0].blocking()
            raw = json.loads(store.blobs.get(store.blobs.read_pointer(STATE_POINTER)))
            historical_bytes = store.blobs.get(raw["program"]["statuses_blob"])
            historical = json.loads(historical_bytes)[0]
            assert_measured(historical)
            assert historical["stale"] == []
            if boundary == "publication":
                assert expected in raw["program"]["stale"]
            assert store.blobs.get(raw["program"]["statuses_blob"]) == historical_bytes
        elif boundary == "setup":
            with phase_mutation(layout, "setup_return", remove) as fault:
                status = cam_check.check_setup(layout, store, "s-op1", fault=fault)
            assert status.blocking()
            row = status.to_json()
        elif boundary in ("bridge", "json", "human"):
            original = cam_check.check_program

            def check(*args: Any, **kwargs: Any) -> Any:
                result = original(*args, **kwargs)
                assert not result[0][0].blocking()
                remove()
                return result

            monkeypatch.setattr(cam_check, "check_program", check)
            if boundary == "bridge":
                row = cad.check_program()["programs"][0]
            else:
                monkeypatch.chdir(layout.root)
                assert main(["cam", "check", *(["--json"] if boundary == "json" else [])]) == 1
                text = capsys.readouterr().out
                if boundary == "human":
                    assert expected in text
                    return
                row = json.loads(text)["programs"][0]
        elif boundary == "review":
            report = review(cad, Reviewer(remove))
            assert not report.green and report.error is None
            row = report.programs[0]
        else:
            service = TerminationReviewService(cad, Reviewer())
            original = service.review

            def final(**kwargs: Any) -> Any:
                report = original(**kwargs)
                assert report.green
                remove()
                return report

            monkeypatch.setattr(service, "review", final)

            class Agent:
                def deliver(self, payload: Any) -> str:
                    return "completed"

            outcome = run_review_ladder(
                service,
                Agent(),
                request="Synthetic block",
                run_id="artifact-ladder",
                cad=cad,
                parts=("simpart",),
                max_cycles=1,
            )
            assert not outcome.green and outcome.terminal.unresolved
            return
        assert_measured(row)
        assert expected in row["stale"]


@pytest.mark.parametrize("supplied", ["tools", "materials", "both"])
@pytest.mark.parametrize("entry", ["setup", "program", "captured"])
def test_live_index_injection_cannot_restore_removed_pin_authority(
    bench_copy: Any,
    supplied: str,
    entry: str,
) -> None:
    layout, store, _ = prepare(bench_copy)
    old = RegistrySet.open(layout.root)
    pins = read_pins(layout.root)
    names = ("tools", "materials") if supplied == "both" else (supplied,)
    kwargs = {name: getattr(old, name) for name in names}
    for name in names:
        pins.pop(name)
    write_pins(layout.root, pins)
    if entry == "captured":
        states, resolver, _, _ = cam_check._capture(layout, store, layout.store_root)
        kwargs.update(states=states, resolver=resolver)
    status = (
        cam_check.check_setup(layout, store, "s-op1", **kwargs)
        if entry in ("setup", "captured")
        else cam_check.check_program(layout, store, **kwargs)[0][0]
    )
    assert status.blocking()
    assert status.reason == "registry_unpinned"


@pytest.mark.parametrize("supplied", ["tools", "materials", "both"])
def test_live_indexes_consume_repinned_bytes_not_explicit_old_indexes(
    bench_copy: Any,
    supplied: str,
) -> None:
    import shutil

    from _g14c import REGISTRIES
    from hephaestus.core.registry import merkle_digest
    from hephaestus.core.registry._pins import RegistryPin

    layout, store, _ = prepare(bench_copy)
    old = RegistrySet.open(layout.root)
    pins = read_pins(layout.root)
    names = ("tools", "materials") if supplied == "both" else (supplied,)
    kwargs = {name: getattr(old, name) for name in names}
    for name in names:
        local = layout.root / name
        shutil.copytree(REGISTRIES / name, local)
        # Byte-different, same geometry: the digest in the actually consumed
        # tool/material records must be that of this captured tree, not old.
        path = next(local.rglob("*.json"))
        path.write_text(path.read_text() + "\n")
        pins[name] = RegistryPin(name, str(local), merkle_digest(local))
    write_pins(layout.root, pins)
    statuses, _ = cam_check.check_program(layout, store, **kwargs)
    row = statuses[0].to_json()
    assert_measured(row)
    assert not statuses[0].blocking()
    for name in names:
        record = row["records"]["tools"][0] if name == "tools" else row["records"]["material"]
        assert record["registry_digest"] == pins[name].digest
    assert not cam_check.projected_statuses(store)[0]["stale"]


def test_final_authority_guard_rejects_native_replacement_after_hashing(
    bench_copy: Any,
) -> None:
    layout, store, _cad = prepare(bench_copy)
    _states, resolver, _captures, _registries = cam_check._capture(layout, store, layout.store_root)
    refs = resolver.input_refs
    checked = native_integrity(store, refs)
    artifact_ref = refs["parts"]["simpart"]["artifact_ref"]
    artifact = store.blobs.path_for(blob_hash_of_ref(artifact_ref))
    before = artifact.read_bytes()
    artifact.write_bytes(bytes([before[0] ^ 1]) + before[1:])
    try:
        stale = stale_epoch(layout, store, refs, native=checked)
        assert "artifact_unavailable:simpart" in stale
    finally:
        artifact.write_bytes(before)


@pytest.mark.parametrize("identity", ["artifact", "bundle"])
def test_corrupt_present_native_bytes_block_real_review_and_restore_exactly(
    bench_copy: Any,
    identity: str,
) -> None:
    """F11-NATIVE: real measurements survive; live authority does not."""
    from contextlib import ExitStack

    layout, store, cad = prepare(bench_copy)
    control = review(cad, Reviewer())
    assert control.green and control.error is None
    assert_measured(control.programs[0])
    publisher = Publisher(layout, store)
    projection = publisher.projections.state().program
    history = store.blobs.get(projection.statuses_blob)
    artifact = publisher.current_bundle("simpart")["artifact_ref"]
    ref = (
        artifact
        if identity == "artifact"
        else publisher.bundle_ref_for_artifact("simpart", artifact)
    )
    path = store.blobs.path_for(blob_hash_of_ref(ref))
    exact = path.read_bytes()

    with ExitStack() as held:

        def corrupt() -> None:
            held.enter_context(unavailable(store, ref, "corrupt"))

        result = review(cad, Reviewer(corrupt))
        assert not result.green and result.error is None
        assert_measured(result.programs[0])
        assert f"{identity}_mismatched:simpart" in result.programs[0]["stale"]
        assert store.blobs.get(projection.statuses_blob) == history
        assert path.read_bytes() != exact

    assert path.read_bytes() == exact
    restored = review(cad, Reviewer())
    assert restored.green and restored.error is None
    assert_measured(restored.programs[0])
    assert store.blobs.get(projection.statuses_blob) == history
