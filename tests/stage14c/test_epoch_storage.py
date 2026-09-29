"""F11 reviewer residuals: measured facts need available, unmixed live inputs."""

import json
from contextlib import contextmanager
from typing import Any

import pytest
from hephaestus.agent_bridge.review import TerminationReviewService, run_review_ladder
from hephaestus.core import cam_check
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.store import blob_hash_of_ref
from hephaestus.core.registry import RegistrySet
from hephaestus.core.registry._pins import read_pins, write_pins
from test_live_epoch import Reviewer, assert_measured, prepare, review


@contextmanager
def unavailable(store: Any, ref: str, mode: str) -> Any:
    """Park rather than delete evidence; restore exact bytes and permissions."""
    path = store.blobs.path_for(blob_hash_of_ref(ref))
    before = path.read_bytes()
    permissions = path.stat().st_mode
    parked = path.with_name(path.name + ".parked")
    if mode == "missing":
        path.rename(parked)
    else:
        path.chmod(0)
    try:
        yield
    finally:
        if mode == "missing":
            parked.rename(path)
        else:
            path.chmod(permissions)
        assert path.read_bytes() == before


@pytest.mark.parametrize("identity", ["artifact", "bundle"])
@pytest.mark.parametrize("part", ["simpart", "clampbar"])
@pytest.mark.parametrize("mode", ["missing", "unreadable"])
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
    with ExitStack() as parked:

        def remove() -> None:
            parked.enter_context(unavailable(store, ref, mode))

        if boundary in ("publication", "return"):
            original = cam_check._project

            def project(*args: Any, **kwargs: Any) -> Any:
                if boundary == "publication":
                    remove()
                result = original(*args, **kwargs)
                if boundary == "return":
                    remove()
                return result

            monkeypatch.setattr(cam_check, "_project", project)
            statuses, _ = cam_check.check_program(layout, store)
            row = statuses[0].to_json()
            assert statuses[0].blocking()
            raw = json.loads(store.blobs.get(store.blobs.read_pointer(STATE_POINTER)))
            historical_bytes = store.blobs.get(raw["program"]["statuses_blob"])
            historical = json.loads(historical_bytes)[0]
            assert_measured(historical)
            assert historical["stale"] == []
            if boundary == "publication":
                assert f"{identity}_unavailable:{part}" in raw["program"]["stale"]
            assert store.blobs.get(raw["program"]["statuses_blob"]) == historical_bytes
        elif boundary == "setup":
            original = cam_check.current_statuses

            def standalone(*args: Any, **kwargs: Any) -> Any:
                remove()
                return original(*args, **kwargs)

            monkeypatch.setattr(cam_check, "current_statuses", standalone)
            status = cam_check.check_setup(layout, store, "s-op1")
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
                    assert f"{identity}_unavailable:{part}" in text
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
        assert f"{identity}_unavailable:{part}" in row["stale"]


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
