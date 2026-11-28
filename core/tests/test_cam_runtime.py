"""Ownership, qualification, cleanup, and staged-output tests for Stage R."""

# pyright: reportPrivateUsage=false, reportPrivateImportUsage=false
# pyright: reportUnknownLambdaType=false, reportUnknownArgumentType=false

from __future__ import annotations

import ast
import hashlib
import json
import os
import signal
import socket
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from hephaestus.core.executor.sandbox import cam_runtime
from hephaestus.core.executor.sandbox.cam_runtime import (
    CAM_RESOURCE_V1,
    CamCleanupOracle,
    CamInputSourceV1,
    CamProfileV1,
    CamProtocolError,
    CamQualificationReceiptV1,
    CamRequestManifestV1,
    CamUnavailableError,
    ExactChildWait,
    QualificationCache,
    build_cam_bwrap_argv,
    canonical_json_bytes,
    collect_qualification_key,
    launch_cam,
    parse_manifest,
    profile_digest,
    protocol_digest,
    qualification_key_digest,
    sealed_manifest_fd,
    validate_staged_outputs,
)

ROOT = Path(__file__).resolve().parents[2]
SANDBOX = ROOT / "core/src/hephaestus/core/executor/sandbox"


def _profile_and_manifest(tmp_path: Path) -> tuple[CamProfileV1, CamRequestManifestV1]:
    files: dict[str, Path] = {}
    for name in ("bwrap", "python", "bootstrap", "runtime"):
        path = tmp_path / name
        path.write_bytes((name + "\n").encode())
        files[name] = path
    config = tmp_path / "config"
    registries = tmp_path / "registries"
    config.write_bytes(b"synthetic-config-v1")
    registries.write_bytes(b"synthetic-registries-v1")
    capture = tmp_path / "capture"
    capture.write_bytes(
        canonical_json_bytes(
            {
                "audit_revision": 0,
                "input_refs": {
                    "config": "sha256:" + hashlib.sha256(config.read_bytes()).hexdigest(),
                    "config_path": "/synthetic/hephaestus.toml",
                    "declarations": {
                        "fixture": None,
                        "operation": None,
                        "setup": None,
                        "stock": None,
                        "wcs": None,
                    },
                    "parts": {"empty-part": {}},
                    "pointers": {
                        "fixture": "cam-fixtures-state",
                        "operation": "cam-operations-state",
                        "setup": "cam-setups-state",
                        "stock": "cam-stock-state",
                        "wcs": "cam-wcs-state",
                    },
                    "registries": "sha256:" + hashlib.sha256(registries.read_bytes()).hexdigest(),
                },
                "kind": "cam-capture",
                "operation_generation": 0,
                "ordered_census": [],
                "schema": 2,
                "setup_generation": 0,
            }
        )
    )
    capture_digest = hashlib.sha256(capture.read_bytes()).hexdigest()
    profile = CamProfileV1(
        bwrap_path=files["bwrap"],
        python_path=files["python"],
        bootstrap_path=files["bootstrap"],
        runtime_path=files["runtime"],
        input_sources=(
            CamInputSourceV1("cam.capture.v2", capture),
            CamInputSourceV1("config", config),
            CamInputSourceV1("registries", registries),
        ),
        bwrap_provenance="test:bwrap",
        python_provenance="test:python",
        kernel_provenance="test:kernel",
    )
    manifest = parse_manifest(
        canonical_json_bytes(
            {
                "audit_revision": 0,
                "boot_id": "11111111-2222-3333-4444-555555555555",
                "capture_digest": capture_digest,
                "deadline_monotonic_ns": 2,
                "generation": 1,
                "input_refs": [
                    {
                        "logical_name": "cam.capture.v2",
                        "readonly_mount": "/inputs/cam.capture.v2",
                        "sha256": capture_digest,
                        "size": len(capture.read_bytes()),
                    },
                    {
                        "logical_name": "config",
                        "readonly_mount": "/inputs/config",
                        "sha256": hashlib.sha256(config.read_bytes()).hexdigest(),
                        "size": len(config.read_bytes()),
                    },
                    {
                        "logical_name": "registries",
                        "readonly_mount": "/inputs/registries",
                        "sha256": hashlib.sha256(registries.read_bytes()).hexdigest(),
                        "size": len(registries.read_bytes()),
                    },
                ],
                "mode": "full",
                "operation_generation": 0,
                "ordered_census": [],
                "profile_digest": "a" * 64,
                "protocol_digest": "b" * 64,
                "qualification_key_digest": "c" * 64,
                "record": False,
                "request_id": "0" * 32,
                "request_start_monotonic_ns": 1,
                "resource_profile": "cam-resource-v1",
                "setup_generation": 0,
                "version": 1,
                "worker_closure_digest": "d" * 64,
            }
        )
    )
    return profile, manifest


def test_fd_bound_argv_has_fixed_profile_and_no_broad_import_mount(tmp_path: Path) -> None:
    profile, manifest = _profile_and_manifest(tmp_path)
    argv = build_cam_bwrap_argv(
        profile,
        manifest,
        executable_fd=91,
        status_fd=92,
        control_fd=93,
        manifest_fd=94,
        nonce=b"n" * 32,
    )
    assert argv[0] == "/proc/self/fd/91"
    for flag in (
        "--die-with-parent",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-net",
        "--unshare-ipc",
        "--unshare-uts",
        "--new-session",
        "--clearenv",
        "--remount-ro",
        "--json-status-fd",
    ):
        assert flag in argv
    assert "/runtime/cam_bootstrap.py" in argv
    assert "/runtime/cam_runtime.py" in argv
    assert "/inputs/cam.capture.v2" in argv
    assert str(ROOT) not in argv
    assert str(Path.home()) not in argv


def test_qualification_key_changes_with_exact_closure_bytes(tmp_path: Path) -> None:
    profile, _ = _profile_and_manifest(tmp_path)
    first = collect_qualification_key(profile)
    profile.runtime_path.write_bytes(b"changed-runtime\n")
    second = collect_qualification_key(profile)
    assert first.digest != second.digest
    assert first.record["boot_id"] == second.record["boot_id"]


def test_qualification_key_excludes_per_request_sealed_bytes(tmp_path: Path) -> None:
    profile, _ = _profile_and_manifest(tmp_path)
    first = collect_qualification_key(profile)
    replacement = tmp_path / "other-config"
    replacement.write_bytes(b"different request bytes")
    changed_request = replace(
        profile,
        input_sources=(CamInputSourceV1("other", replacement),),
    )
    second = collect_qualification_key(changed_request)
    assert second.digest == first.digest
    assert profile_digest(changed_request) == profile_digest(profile)


def test_resource_profile_values_are_package_owned() -> None:
    r = CAM_RESOURCE_V1
    assert r.candidate_bytes == 48 * 1024**2
    assert r.candidate_inodes == 8
    assert r.progress_bytes == 8 * 1024**2
    assert r.progress_inodes == 4
    assert r.scratch_bytes == 2 * 1024**3
    assert r.scratch_inodes == 16_384
    assert r.address_space_bytes == 6 * 1024**3
    assert r.nproc == 4096
    assert r.nofile == 256
    assert (r.cpu_soft_seconds, r.cpu_hard_seconds) == (300, 301)
    assert r.diagnostics_bytes == 1024**2
    assert r.pipe_bytes == 64 * 1024


def test_cleanup_requires_both_edges_in_either_order() -> None:
    first = CamCleanupOracle()
    assert not first.observe_launcher_reap(0, 10).cleanup_confirmed
    receipt = first.observe_pid1_terminal(11)
    assert receipt.cleanup_confirmed and receipt.linearization_ns == 11

    second = CamCleanupOracle()
    assert not second.observe_pid1_terminal(20).cleanup_confirmed
    receipt = second.observe_launcher_reap(0, 21)
    assert receipt.cleanup_confirmed and receipt.linearization_ns == 21


def test_missing_pid1_or_rescue_never_confirms_cleanup() -> None:
    missing = CamCleanupOracle(pid1_proved=False)
    assert not missing.observe_launcher_reap(0, 1).cleanup_confirmed
    rescued = CamCleanupOracle()
    rescued.mark_rescue_used()
    rescued.observe_pid1_terminal(1)
    assert not rescued.observe_launcher_reap(0, 2).cleanup_confirmed


def test_exact_child_reaps_once_even_without_launcher_pidfd() -> None:
    calls: list[int] = []

    def waitpid(pid: int, options: int) -> tuple[int, int]:
        calls.append(pid)
        assert options == 0
        return pid, 7 << 8

    child = ExactChildWait(pid=4242, pidfd=None, waitpid=waitpid)
    assert child.reap() == 7 << 8
    assert calls == [4242]
    with pytest.raises(RuntimeError, match="already reaped"):
        child.reap()


def test_exact_child_signals_only_a_proved_pidfd_before_reap() -> None:
    events: list[tuple[str, int]] = []

    def waitpid(pid: int, options: int) -> tuple[int, int]:
        events.append(("wait", pid))
        return pid, 0

    def send(fd: int, sig: int) -> None:
        events.append(("signal", fd))
        assert sig == signal.SIGKILL

    child = ExactChildWait(pid=9, pidfd=31, waitpid=waitpid, pidfd_signal=send)
    child.signal(signal.SIGKILL)
    child.reap()
    assert events == [("signal", 31), ("wait", 9)]


def _manifest_bound_to_current_profile(
    profile: CamProfileV1, manifest: CamRequestManifestV1
) -> tuple[CamRequestManifestV1, int, CamQualificationReceiptV1]:
    key = collect_qualification_key(profile)
    value = json.loads(manifest.canonical_bytes)
    now = time.monotonic_ns()
    value.update(
        boot_id=key.record["boot_id"],
        request_start_monotonic_ns=now,
        deadline_monotonic_ns=now + 20_000_000_000,
        qualification_key_digest=key.digest,
        profile_digest=profile_digest(profile),
        protocol_digest=protocol_digest(),
    )
    bound = parse_manifest(canonical_json_bytes(value))
    fd = sealed_manifest_fd(bound.canonical_bytes)
    fabricated = CamQualificationReceiptV1(
        qualification_key_digest=key.digest,
        profile_digest=profile_digest(profile),
        protocol_digest=protocol_digest(),
        passed=True,
        events=(),
        rescue_used=False,
    )
    return bound, fd, fabricated


def test_public_launch_rejects_caller_constructed_passing_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile, manifest = _profile_and_manifest(tmp_path)
    _, manifest_fd, fabricated = _manifest_bound_to_current_profile(profile, manifest)
    popen_called = False

    def forbidden_popen(*args: object, **kwargs: object) -> object:
        nonlocal popen_called
        popen_called = True
        raise AssertionError("fabricated qualification reached Popen")

    monkeypatch.setattr(cam_runtime.subprocess, "Popen", forbidden_popen)
    try:
        with pytest.raises(CamUnavailableError, match="qualification"):
            launch_cam(manifest_fd, fabricated, profile)
    finally:
        os.close(manifest_fd)
    assert not popen_called


def test_post_popen_launcher_bind_failure_reaps_before_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile, manifest = _profile_and_manifest(tmp_path)
    _, manifest_fd, fabricated = _manifest_bound_to_current_profile(profile, manifest)
    # This test reaches the private producer lane only to isolate post-Popen
    # ownership; public fabricated-receipt rejection is covered separately.
    monkeypatch.setattr(
        cam_runtime, "_qualification_authorized", lambda receipt: True, raising=False
    )
    fake_process = SimpleNamespace(pid=424242, stdout=None, stderr=None)
    monkeypatch.setattr(cam_runtime.subprocess, "Popen", lambda *a, **kw: fake_process)
    monkeypatch.setattr(
        cam_runtime,
        "bind_process",
        lambda *a, **kw: (_ for _ in ()).throw(CamProtocolError("injected L bind failure")),
    )
    reaped: list[int] = []

    def record_reap(self: ExactChildWait) -> int:
        reaped.append(self.pid)
        self._reaped = True
        self._status = 125 << 8
        return self._status

    monkeypatch.setattr(ExactChildWait, "reap", record_reap)
    try:
        with pytest.raises(CamProtocolError, match="L bind failure"):
            launch_cam(manifest_fd, fabricated, profile)
    finally:
        os.close(manifest_fd)
    assert reaped == [424242]


def test_ready_rejection_structurally_reaps_without_second_api_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile, manifest = _profile_and_manifest(tmp_path)
    child = ExactChildWait(pid=31337, pidfd=None, waitpid=lambda pid, options: (pid, 125 << 8))
    host, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    status_r, status_w = os.pipe2(os.O_CLOEXEC)
    launcher_fd = os.open(profile.bwrap_path, os.O_RDONLY | os.O_CLOEXEC)
    launch = cam_runtime.CamLaunch(
        profile=profile,
        manifest=manifest,
        qualification=CamQualificationReceiptV1("c" * 64, "a" * 64, "b" * 64, True, (), False),
        process=cast(
            cam_runtime.subprocess.Popen[bytes], SimpleNamespace(stdout=None, stderr=None)
        ),
        exact_child=child,
        control=host,
        status_fd=status_r,
        launcher_fd=launcher_fd,
        launcher_identity=cam_runtime._file_identity(profile.bwrap_path, "test:bwrap"),
        nonce=b"n" * 32,
        launcher_binding=None,
        input_bindings={},
    )
    monkeypatch.setattr(
        cam_runtime,
        "_read_child_status",
        lambda *a, **kw: (_ for _ in ()).throw(CamProtocolError("injected status rejection")),
    )
    try:
        with pytest.raises(CamProtocolError, match="status rejection"):
            launch.await_ready_and_release()
        assert child._reaped is True
    finally:
        peer.close()
        os.close(status_w)
        launch._close_handles()


def test_producer_receipt_rejects_incomplete_copy_stale_and_fork_inheritance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "a" * 64
    incomplete = CamQualificationReceiptV1(
        key, "b" * 64, "c" * 64, True, (), False, os.getpid(), "nonce"
    )
    cam_runtime._QUALIFICATION_RECEIPTS[key] = incomplete
    assert not cam_runtime._qualification_authorized(incomplete)
    events = tuple(
        {"probe": probe, "oracle_passed": True, "raw": {"observed": probe}}
        for probe in cam_runtime.CAM_MANDATORY_QUALIFICATION_PROBES
    )
    receipt = replace(incomplete, events=events)
    cam_runtime._QUALIFICATION_RECEIPTS[key] = receipt
    assert cam_runtime._qualification_authorized(receipt)
    assert not cam_runtime._qualification_authorized(replace(receipt))
    altered = replace(receipt, events=events[:-1])
    cam_runtime._QUALIFICATION_RECEIPTS[key] = altered
    assert not cam_runtime._qualification_authorized(altered)
    cam_runtime._QUALIFICATION_RECEIPTS[key] = receipt
    monkeypatch.setattr(cam_runtime.os, "getpid", lambda: receipt.producer_pid + 1)
    assert not cam_runtime._qualification_authorized(receipt)
    assert cam_runtime._QUALIFICATION_RECEIPTS == {}
    cam_runtime._qualification_process = receipt.producer_pid


def test_real_fork_cannot_inherit_a_passing_qualification_receipt() -> None:
    key = "f" * 64
    events = tuple(
        {"probe": probe, "oracle_passed": True, "raw": {"observed": probe}}
        for probe in cam_runtime.CAM_MANDATORY_QUALIFICATION_PROBES
    )
    receipt = CamQualificationReceiptV1(
        key, "b" * 64, "c" * 64, True, events, False, os.getpid(), "nonce"
    )
    cam_runtime._QUALIFICATION_RECEIPTS[key] = receipt
    assert cam_runtime._qualification_authorized(receipt)
    read_fd, write_fd = os.pipe2(os.O_CLOEXEC)
    child = os.fork()
    if child == 0:
        os.close(read_fd)
        authorized = cam_runtime._qualification_authorized(receipt)
        os.write(write_fd, b"1" if authorized else b"0")
        os.close(write_fd)
        os._exit(0)
    os.close(write_fd)
    try:
        assert os.read(read_fd, 1) == b"0"
        waited, status = os.waitpid(child, 0)
        assert waited == child and status == 0
    finally:
        os.close(read_fd)
        cam_runtime._QUALIFICATION_RECEIPTS.pop(key, None)


def test_qualification_cache_is_process_local_exact_key_and_invalidates_failure() -> None:
    cache = QualificationCache()
    key_a = qualification_key_digest({"boot_id": "a", "runtime": "x"})
    key_b = qualification_key_digest({"boot_id": "b", "runtime": "x"})
    receipt = {"qualification_key_digest": key_a, "passed": True}
    cache.put(key_a, receipt)
    assert cache.get(key_a) == receipt
    assert cache.get(key_b) is None
    cache.invalidate(key_a)
    assert cache.get(key_a) is None


def test_running_cancel_wakes_active_ordinary_wait_and_joins_single_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile, original = _profile_and_manifest(tmp_path)
    manifest_value = json.loads(original.canonical_bytes)
    now = time.monotonic_ns()
    manifest_value.update(
        request_start_monotonic_ns=now,
        deadline_monotonic_ns=now + 30_000_000_000,
    )
    manifest = parse_manifest(canonical_json_bytes(manifest_value))
    child = ExactChildWait(pid=31337, pidfd=98, waitpid=lambda pid, options: (pid, 0))
    host, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    status_r, status_w = os.pipe2(os.O_CLOEXEC)
    launcher_fd = os.open(profile.bwrap_path, os.O_RDONLY | os.O_CLOEXEC)
    launch = cam_runtime.CamLaunch(
        profile=profile,
        manifest=manifest,
        qualification=CamQualificationReceiptV1("c" * 64, "a" * 64, "b" * 64, True, (), False),
        process=cast(
            cam_runtime.subprocess.Popen[bytes], SimpleNamespace(stdout=None, stderr=None)
        ),
        exact_child=child,
        control=host,
        status_fd=status_r,
        launcher_fd=launcher_fd,
        launcher_identity=cam_runtime._file_identity(profile.bwrap_path, "test:bwrap"),
        nonce=b"n" * 32,
        launcher_binding=None,
        input_bindings={},
        pid1_pidfd=99,
        release_monotonic_ns=now,
    )
    terminal = False
    teardown_calls: list[str] = []

    monkeypatch.setattr(cam_runtime, "pidfd_terminal", lambda fd: terminal)
    monkeypatch.setattr(
        cam_runtime.select,
        "select",
        lambda readers, writers, errors, timeout: (
            (launch._terminal_event.wait(timeout) and readers) or [],
            [],
            [],
        ),
    )

    def abort() -> None:
        nonlocal terminal
        teardown_calls.append("abort")
        terminal = True
        launch._event("pidfd-signal-term", target="pid1")

    def cleanup() -> tuple[CamCleanupOracle, int]:
        teardown_calls.append("cleanup")
        child._reaped = True
        child._status = 0
        oracle = CamCleanupOracle()
        oracle.observe_pid1_terminal(time.monotonic_ns())
        oracle.observe_launcher_reap(0, time.monotonic_ns())
        return oracle, 0

    monkeypatch.setattr(launch, "_abort_before_reap", abort)
    monkeypatch.setattr(launch, "_await_cleanup_edges", cleanup)
    monkeypatch.setattr(launch, "_finish_diagnostics", lambda: {"combined_length": 0})
    monkeypatch.setattr(
        launch,
        "_finish_status_record",
        lambda: {"terminal_eof": True, "length": 0, "sha256": hashlib.sha256(b"").hexdigest()},
    )
    monkeypatch.setattr(launch, "_close_handles", lambda: None)

    ordinary_result: list[object] = []
    waiter = threading.Thread(target=lambda: ordinary_result.append(launch.stop_and_receipt()))
    waiter.start()
    assert launch._ordinary_wait_active.wait(2), "positive ordinary-wait barrier absent"
    cancel_called_ns = time.monotonic_ns()
    cancelled = launch.cancel()
    waiter.join(2)
    try:
        assert not waiter.is_alive()
        assert ordinary_result == [cancelled]
        assert teardown_calls == ["abort", "cleanup"]
        cancellation = next(e for e in cancelled.events if e["event"] == "cancellation-observed")
        signal_event = next(e for e in cancelled.events if e["event"] == "pidfd-signal-term")
        cancellation_ns = cancellation["monotonic_ns"]
        signal_ns = signal_event["monotonic_ns"]
        assert isinstance(cancellation_ns, int)
        assert isinstance(signal_ns, int)
        assert cancellation_ns >= cancel_called_ns
        assert signal_ns >= cancellation_ns
        assert cancellation["accepted_reason"] == "cam_cancelled"
        assert cancelled.cleanup_confirmed
    finally:
        peer.close()
        os.close(status_w)
        launch._close_handles()


def test_staged_validation_accepts_exact_files(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    progress = tmp_path / "progress"
    candidate.mkdir(mode=0o700)
    progress.mkdir(mode=0o700)
    candidate_bytes = b'{"generation":7,"version":1}'
    (candidate / "candidate.v1").write_bytes(candidate_bytes)
    (candidate / "candidate.v1").chmod(0o600)
    progress_payload = b'{"event":1,"sequence":0}'
    frame = (
        len(progress_payload).to_bytes(4, "big")
        + progress_payload
        + hashlib.sha256(progress_payload).digest()
    )
    (progress / "progress.v1").write_bytes(frame)
    (progress / "progress.v1").chmod(0o600)
    cfd = os.open(candidate, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    pfd = os.open(progress, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        result = validate_staged_outputs(cfd, pfd, expected_uid=os.getuid())
    finally:
        os.close(cfd)
        os.close(pfd)
    assert result.candidate_sha256 == hashlib.sha256(candidate_bytes).hexdigest()
    assert result.progress_frames == 1


@pytest.mark.parametrize("extra", ["unknown", ".candidate.dead"])
def test_staged_validation_rejects_unknown_names(tmp_path: Path, extra: str) -> None:
    candidate = tmp_path / "candidate"
    progress = tmp_path / "progress"
    candidate.mkdir(mode=0o700)
    progress.mkdir(mode=0o700)
    (candidate / "candidate.v1").write_text("{}")
    (candidate / extra).write_text("x")
    cfd = os.open(candidate, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    pfd = os.open(progress, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with pytest.raises(CamProtocolError, match="unexpected stage entry"):
            validate_staged_outputs(cfd, pfd, expected_uid=os.getuid())
    finally:
        os.close(cfd)
        os.close(pfd)


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
def test_staged_validation_rejects_symlink_and_fifo_without_blocking(
    tmp_path: Path, kind: str
) -> None:
    candidate = tmp_path / "candidate"
    progress = tmp_path / "progress"
    candidate.mkdir(mode=0o700)
    progress.mkdir(mode=0o700)
    target = candidate / "candidate.v1"
    if kind == "symlink":
        target.symlink_to("outside")
    else:
        os.mkfifo(target, mode=0o600)
    cfd = os.open(candidate, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    pfd = os.open(progress, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with pytest.raises(CamProtocolError):
            validate_staged_outputs(cfd, pfd, expected_uid=os.getuid())
    finally:
        os.close(cfd)
        os.close(pfd)


def test_staged_validation_rejects_wrong_exact_file_mode(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    progress = tmp_path / "progress"
    candidate.mkdir(mode=0o700)
    progress.mkdir(mode=0o700)
    target = candidate / "candidate.v1"
    target.write_text("{}")
    target.chmod(0o640)
    cfd = os.open(candidate, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    pfd = os.open(progress, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with pytest.raises(CamProtocolError, match="mode"):
            validate_staged_outputs(cfd, pfd, expected_uid=os.getuid())
    finally:
        os.close(cfd)
        os.close(pfd)


def test_staged_validation_rejects_links_and_sparse_candidate(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    progress = tmp_path / "progress"
    candidate.mkdir(mode=0o700)
    progress.mkdir(mode=0o700)
    target = candidate / "candidate.v1"
    target.write_text("{}")
    os.link(target, tmp_path / "outside-hardlink")
    cfd = os.open(candidate, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    pfd = os.open(progress, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with pytest.raises(CamProtocolError):
            validate_staged_outputs(cfd, pfd, expected_uid=os.getuid())
    finally:
        os.close(cfd)
        os.close(pfd)


def test_staged_validation_rejects_sparse_candidate(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    progress = tmp_path / "progress"
    candidate.mkdir(mode=0o700)
    progress.mkdir(mode=0o700)
    target = candidate / "candidate.v1"
    with target.open("wb") as stream:
        stream.seek(1024 * 1024)
        stream.write(b"}")
    target.chmod(0o600)
    cfd = os.open(candidate, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    pfd = os.open(progress, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with pytest.raises(CamProtocolError, match="sparse"):
            validate_staged_outputs(cfd, pfd, expected_uid=os.getuid())
    finally:
        os.close(cfd)
        os.close(pfd)


def test_static_runtime_has_no_forbidden_process_owners_or_publication_imports() -> None:
    runtime = (SANDBOX / "cam_runtime.py").read_text()
    bootstrap = (SANDBOX / "cam_bootstrap.py").read_text()
    combined = runtime + bootstrap
    for forbidden in (
        "killpg(",
        "os.kill(",
        "waitpid(-1",
        "PR_SET_CHILD_SUBREAPER",
        "project_store",
        "opstore",
        "cam_check",
    ):
        assert forbidden not in combined
    tree = ast.parse(runtime)
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "socket" in imported


def test_profile_uses_mapped_root_and_distinct_builtin_pid1(tmp_path: Path) -> None:
    profile, manifest = _profile_and_manifest(tmp_path)
    argv = build_cam_bwrap_argv(
        profile,
        manifest,
        executable_fd=91,
        status_fd=92,
        control_fd=93,
        manifest_fd=94,
        nonce=b"n" * 32,
    )
    assert "--as-pid-1" not in argv
    assert argv[argv.index("--uid") + 1] == "0"
    assert argv[argv.index("--gid") + 1] == "0"
    cap_values = [argv[index + 1] for index, value in enumerate(argv) if value == "--cap-add"]
    assert cap_values == ["CAP_SYS_ADMIN", "CAP_SETPCAP"]


def test_runtime_source_has_complete_status_and_correct_nspid_relation() -> None:
    source = (SANDBOX / "cam_runtime.py").read_text()
    assert "tuple(first.nspid[:-1]) != tuple(self.pid1_identity.nspid[:-1])" not in source
    assert "parse_runtime_status(self._status_bytes)" in source
    assert "duplicate READY" in source


def test_bootstrap_source_closes_namespace_and_modern_mount_routes() -> None:
    source = (SANDBOX / "cam_bootstrap.py").read_text()
    assert "_enter_mount_owner_namespace" not in source
    for syscall in (
        'b"clone"',
        'b"clone3"',
        'b"open_tree"',
        'b"move_mount"',
        'b"fsopen"',
        'b"fsconfig"',
        'b"fsmount"',
        'b"fspick"',
        'b"mount_setattr"',
    ):
        assert syscall in source


def test_existing_generic_consumers_and_owners_are_not_changed() -> None:
    expected = {
        "core/src/hephaestus/core/executor/bounded_pass.py": (
            "fb4a670a7b682efb7941905801d2327be0002d7026f5e52f68197fe733dd3b50"
        ),
        "core/src/hephaestus/core/executor/sandbox/base.py": (
            "5d812c2ff69cbd8f04c4fd0986deb92259e999c90af095a6692dba4f69cbedbe"
        ),
        "core/src/hephaestus/core/executor/sandbox/bwrap.py": (
            "bceeda4fbf1bf7f4b2ac494b4c17e684a41ab44e767d98f0aef898d02985e207"
        ),
        "core/src/hephaestus/core/executor/sandbox/probe.py": (
            "50bffc3aa7c68c9bc2c79e55c8522ee580a44049f269e8ab0eca93e7b45d7169"
        ),
    }
    for rel, digest in expected.items():
        assert hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() == digest
    call_sites: list[str] = []
    for path in (ROOT / "core/src/hephaestus/core").rglob("*.py"):
        if path.name == "bounded_pass.py":
            continue
        count = path.read_text().count("run_bounded_pass(")
        if count:
            call_sites.extend([path.relative_to(ROOT).as_posix()] * count)
    assert len(call_sites) == 7
    assert len(set(call_sites)) == 6
