"""Deterministic protocol tests for the inactive CAM runtime."""

from __future__ import annotations

import contextlib
import hashlib
import os
import socket
import struct
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from hephaestus.core.executor.sandbox import cam_runtime
from hephaestus.core.executor.sandbox.cam_runtime import (
    CAM_CONTROL_MAX_BYTES,
    CAM_MANIFEST_MAX_BYTES,
    CamProtocolError,
    ProcIdentity,
    canonical_json_bytes,
    configure_control_receiver,
    parse_manifest,
    parse_runtime_status,
    pidfd_get_info,
    pidfd_terminal,
    recv_ready,
    release_packet,
    verify_manifest_inputs,
)

_CONFIG = b"synthetic-config-v1"
_REGISTRIES = b"synthetic-registries-v1"


def _capture() -> bytes:
    return canonical_json_bytes(
        {
            "audit_revision": 3,
            "input_refs": {
                "config": "sha256:" + hashlib.sha256(_CONFIG).hexdigest(),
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
                "registries": "sha256:" + hashlib.sha256(_REGISTRIES).hexdigest(),
            },
            "kind": "cam-capture",
            "operation_generation": 2,
            "ordered_census": ["setup-a"],
            "schema": 2,
            "setup_generation": 1,
        }
    )


def _manifest(capture: bytes | None = None) -> dict[str, object]:
    capture = _capture() if capture is None else capture
    digest = hashlib.sha256(capture).hexdigest()
    return {
        "audit_revision": 3,
        "boot_id": "11111111-2222-3333-4444-555555555555",
        "capture_digest": digest,
        "deadline_monotonic_ns": 200,
        "generation": 7,
        "input_refs": [
            {
                "logical_name": "cam.capture.v2",
                "readonly_mount": "/inputs/cam.capture.v2",
                "sha256": digest,
                "size": len(capture),
            },
            {
                "logical_name": "config",
                "readonly_mount": "/inputs/config",
                "sha256": hashlib.sha256(_CONFIG).hexdigest(),
                "size": len(_CONFIG),
            },
            {
                "logical_name": "registries",
                "readonly_mount": "/inputs/registries",
                "sha256": hashlib.sha256(_REGISTRIES).hexdigest(),
                "size": len(_REGISTRIES),
            },
        ],
        "mode": "full",
        "operation_generation": 2,
        "ordered_census": ["setup-a"],
        "profile_digest": "a" * 64,
        "protocol_digest": "b" * 64,
        "qualification_key_digest": "c" * 64,
        "record": True,
        "request_id": "0123456789abcdef0123456789abcdef",
        "request_start_monotonic_ns": 100,
        "resource_profile": "cam-resource-v1",
        "setup_generation": 1,
        "version": 1,
        "worker_closure_digest": "d" * 64,
    }


def test_canonical_manifest_and_sealed_input_identity(tmp_path: Path) -> None:
    capture = _capture()
    manifest = parse_manifest(canonical_json_bytes(_manifest(capture)))
    payloads = {"cam.capture.v2": capture, "config": _CONFIG, "registries": _REGISTRIES}
    fds: dict[str, int] = {}
    try:
        for name, payload in payloads.items():
            source = tmp_path / name
            source.write_bytes(payload)
            fds[name] = os.open(source, os.O_RDONLY | os.O_CLOEXEC)
        verify_manifest_inputs(manifest, fds)
    finally:
        for fd in fds.values():
            os.close(fd)
    assert manifest.capture_digest == hashlib.sha256(capture).hexdigest()


_MANIFEST_MUTATORS: tuple[Callable[[bytes], bytes], ...] = (
    lambda raw: raw + b"\n",
    lambda raw: raw.replace(b'"version":1', b'"version":1,"version":1'),
    lambda raw: raw.replace(b'"mode":"full"', b'"mode":"other"'),
    lambda raw: raw.replace(b'"readonly_mount":"/inputs/', b'"readonly_mount":"/etc/'),
    lambda raw: b"{" + b"x" * CAM_MANIFEST_MAX_BYTES + b"}",
)


@pytest.mark.parametrize("mutator", _MANIFEST_MUTATORS)
def test_manifest_rejects_noncanonical_duplicate_invalid_or_oversize(
    mutator: Callable[[bytes], bytes],
) -> None:
    raw = canonical_json_bytes(_manifest())
    with pytest.raises(CamProtocolError):
        parse_manifest(mutator(raw))


def test_manifest_rejects_deadline_above_package_maximum() -> None:
    record = _manifest()
    record["request_start_monotonic_ns"] = 1
    record["deadline_monotonic_ns"] = 300_000_000_002
    with pytest.raises(CamProtocolError, match="300"):
        parse_manifest(canonical_json_bytes(record))


def test_manifest_rejects_duplicate_logical_names() -> None:
    record = _manifest()
    refs_value = cast(list[object], record["input_refs"])
    assert refs_value and isinstance(refs_value[0], dict)
    first = cast(dict[str, object], refs_value[0])
    refs: list[object] = list(refs_value)
    refs.append(dict(first))
    record["input_refs"] = refs
    with pytest.raises(CamProtocolError, match="duplicate input logical_name"):
        parse_manifest(canonical_json_bytes(record))


def test_capture_requires_exact_ledgers_and_bundle_result_artifact_binding(tmp_path: Path) -> None:
    artifact = b"synthetic-artifact"
    artifact_digest = hashlib.sha256(artifact).hexdigest()
    artifact_ref = f"artifact:brep:sha256:{artifact_digest}"
    bundle = canonical_json_bytes(
        {
            "artifact_ref": artifact_ref,
            "kind": "build_bundle",
            "result": {"artifact_ref": "artifact:brep:sha256:" + "f" * 64},
        }
    )
    bundle_digest = hashlib.sha256(bundle).hexdigest()
    pointers = {
        "fixture": "cam-fixtures-state",
        "operation": "cam-operations-state",
        "setup": "cam-setups-state",
        "stock": "cam-stock-state",
        "wcs": "cam-wcs-state",
    }
    capture = canonical_json_bytes(
        {
            "audit_revision": 3,
            "input_refs": {
                "config": "sha256:" + hashlib.sha256(_CONFIG).hexdigest(),
                "config_path": "/synthetic/hephaestus.toml",
                "declarations": {kind: None for kind in pointers},
                "parts": {
                    "empty-part": {},
                    "built-part": {
                        "artifact_ref": artifact_ref,
                        "bundle_ref": "sha256:" + bundle_digest,
                    },
                },
                "pointers": pointers,
                "registries": "sha256:" + hashlib.sha256(_REGISTRIES).hexdigest(),
            },
            "kind": "cam-capture",
            "operation_generation": 2,
            "ordered_census": ["setup-a"],
            "schema": 2,
            "setup_generation": 1,
        }
    )
    values = {
        "cam.capture.v2": capture,
        "config": _CONFIG,
        "registries": _REGISTRIES,
        "artifact": artifact,
        "bundle": bundle,
    }
    record = _manifest(capture)
    record["input_refs"] = [
        {
            "logical_name": name,
            "readonly_mount": f"/inputs/{name}",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "size": len(payload),
        }
        for name, payload in values.items()
    ]
    manifest = parse_manifest(canonical_json_bytes(record))
    fds: dict[str, int] = {}
    try:
        for name, payload in values.items():
            source = tmp_path / name
            source.write_bytes(payload)
            fds[name] = os.open(source, os.O_RDONLY | os.O_CLOEXEC)
        with pytest.raises(CamProtocolError, match="bundle"):
            verify_manifest_inputs(manifest, fds)
    finally:
        for fd in fds.values():
            os.close(fd)


def test_input_verification_detects_changed_bytes(tmp_path: Path) -> None:
    manifest = parse_manifest(canonical_json_bytes(_manifest()))
    payloads = {"cam.capture.v2": b"changed", "config": _CONFIG, "registries": _REGISTRIES}
    fds: dict[str, int] = {}
    try:
        for name, payload in payloads.items():
            source = tmp_path / name
            source.write_bytes(payload)
            fds[name] = os.open(source, os.O_RDONLY | os.O_CLOEXEC)
        with pytest.raises(CamProtocolError, match="input identity"):
            verify_manifest_inputs(manifest, fds)
    finally:
        for fd in fds.values():
            os.close(fd)


def test_status_requires_one_child_pid_and_bounds() -> None:
    assert parse_runtime_status(b'{"child-pid":42}\n') == (42, None)
    assert parse_runtime_status(b'{"ignored":true}\n{"child-pid":42}\n{"exit-code":0}\n') == (
        42,
        0,
    )
    for raw in (
        b'{"exit-code":0}\n',
        b'{"child-pid":1}\n{"child-pid":2}\n',
        b'{"child-pid":true}\n',
        b'{"child-pid":1,"child-pid":1}\n',
        b'{"child-pid":1}',
        b"x" * (64 * 1024 + 1),
        b"{" + b"x" * (16 * 1024) + b"}\n",
    ):
        with pytest.raises(CamProtocolError):
            parse_runtime_status(raw)


def test_receiver_options_are_enabled_before_use() -> None:
    host, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    try:
        configure_control_receiver(host)
        assert host.getsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED) == 1
        assert host.getsockopt(socket.SOL_SOCKET, 76) == 1
    finally:
        host.close()
        child.close()


def test_ready_receiver_uses_kernel_pidfd_and_only_two_supplied_dirfds(tmp_path: Path) -> None:
    host, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    candidate = tmp_path / "candidate"
    progress = tmp_path / "progress"
    candidate.mkdir()
    progress.mkdir()
    cfd = os.open(candidate, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    pfd = os.open(progress, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    received = None
    try:
        configure_control_receiver(host)
        ns: dict[str, int] = {}
        for name in ("pid", "user", "net", "mnt"):
            fd = os.open(f"/proc/self/ns/{name}", os.O_PATH | os.O_CLOEXEC)
            try:
                ns[name] = os.fstat(fd).st_ino
            finally:
                os.close(fd)
        body = {
            "bootstrap_digest": "d" * 64,
            "candidate_mount": "/stage/candidate",
            "mntns_inode": ns["mnt"],
            "netns_inode": ns["net"],
            "nonce_hex": "e" * 64,
            "pidns_inode": ns["pid"],
            "profile_digest": "a" * 64,
            "progress_mount": "/stage/progress",
            "request_manifest_sha256": "b" * 64,
            "resource_profile": "cam-resource-v1",
            "scratch_mount": "/scratch",
            "sender_nspid": os.getpid(),
            "userns_inode": ns["user"],
            "version": 1,
        }
        child.sendmsg(
            [b"CAM1 READY\n" + canonical_json_bytes(body)],
            [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("2i", cfd, pfd))],
        )
        received = recv_ready(host)
        info = pidfd_get_info(received.sender_pidfd)
        assert info.pid == info.tgid == os.getpid()
        assert info.ruid == os.getuid()
        assert os.fstat(received.candidate_dirfd).st_ino == candidate.stat().st_ino
        assert os.fstat(received.progress_dirfd).st_ino == progress.stat().st_ino
    finally:
        if received is not None:
            received.close()
        os.close(cfd)
        os.close(pfd)
        host.close()
        child.close()


class _FakeReceiver:
    def __init__(self, ancdata: list[tuple[int, int, bytes]], flags: int) -> None:
        self.ancdata = ancdata
        self.flags = flags

    def recvmsg(self, *args: object) -> tuple[bytes, list[tuple[int, int, bytes]], int, None]:
        return b"bad", self.ancdata, self.flags, None


def _assert_closed(fd: int) -> None:
    with pytest.raises(OSError):
        os.fstat(fd)


def test_truncated_ready_disposes_every_returned_ancillary_fd() -> None:
    first_r, first_w = os.pipe2(os.O_CLOEXEC)
    second_r, second_w = os.pipe2(os.O_CLOEXEC)
    try:
        receiver = _FakeReceiver(
            [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("2i", first_r, second_r))],
            socket.MSG_CTRUNC,
        )
        with pytest.raises(CamProtocolError, match="truncated"):
            recv_ready(cast(socket.socket, receiver))
        _assert_closed(first_r)
        _assert_closed(second_r)
    finally:
        os.close(first_w)
        os.close(second_w)
        for fd in (first_r, second_r):
            with contextlib.suppress(OSError):
                os.close(fd)


def test_earlier_invalid_ancillary_still_disposes_later_rights() -> None:
    received_r, received_w = os.pipe2(os.O_CLOEXEC)
    try:
        receiver = _FakeReceiver(
            [
                (999, 999, b""),
                (socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("i", received_r)),
            ],
            0,
        )
        with pytest.raises(CamProtocolError, match="ancillary"):
            recv_ready(cast(socket.socket, receiver))
        _assert_closed(received_r)
    finally:
        os.close(received_w)
        with contextlib.suppress(OSError):
            os.close(received_r)


def test_incremental_status_suffix_and_duplicate_ready_are_rejected() -> None:
    cam_runtime._validate_status_prefix(  # pyright: ignore[reportPrivateUsage]
        b'{"child-pid":7}\n{"ignored":1}\npartial', 7
    )
    with pytest.raises(CamProtocolError, match="duplicate child-pid"):
        cam_runtime._validate_status_prefix(  # pyright: ignore[reportPrivateUsage]
            b'{"child-pid":7}\n{"child-pid":7}\n', 7
        )
    host, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    try:
        child.send(b"second-ready")
        with pytest.raises(CamProtocolError, match="duplicate READY"):
            cam_runtime._reject_duplicate_ready(  # pyright: ignore[reportPrivateUsage]
                host
            )
    finally:
        host.close()
        child.close()


def test_identical_numeric_replacement_cannot_revive_original_message_handle() -> None:
    original = ProcIdentity(
        pid=4242,
        start_ticks=100,
        nspid=(4242, 2),
        namespaces={"pid": (5, 10)},
        executable=(1, 2, 3, "a" * 64),
        ppid=1,
        pgrp=4242,
        session=4242,
        tty_nr=0,
    )
    indistinguishable_replacement = replace(original)
    assert indistinguishable_replacement == original
    assert indistinguishable_replacement is not original
    assert not cam_runtime._same_message_identity_live(  # pyright: ignore[reportPrivateUsage]
        original,
        indistinguishable_replacement,
        handle_terminal=True,
    )
    assert cam_runtime._same_message_identity_live(  # pyright: ignore[reportPrivateUsage]
        original,
        indistinguishable_replacement,
        handle_terminal=False,
    )


def test_queued_reaped_sender_same_message_pidfd_is_terminal(tmp_path: Path) -> None:
    host, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    candidate = tmp_path / "candidate"
    progress = tmp_path / "progress"
    candidate.mkdir()
    progress.mkdir()
    cfd = os.open(candidate, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    pfd = os.open(progress, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    configure_control_receiver(host)
    sender = os.fork()
    if sender == 0:
        try:
            host.close()
            ns: dict[str, int] = {}
            for name in ("pid", "user", "net", "mnt"):
                nsfd = os.open(f"/proc/self/ns/{name}", os.O_PATH | os.O_CLOEXEC)
                try:
                    ns[name] = os.fstat(nsfd).st_ino
                finally:
                    os.close(nsfd)
            body = {
                "bootstrap_digest": "d" * 64,
                "candidate_mount": "/stage/candidate",
                "mntns_inode": ns["mnt"],
                "netns_inode": ns["net"],
                "nonce_hex": "e" * 64,
                "pidns_inode": ns["pid"],
                "profile_digest": "a" * 64,
                "progress_mount": "/stage/progress",
                "request_manifest_sha256": "b" * 64,
                "resource_profile": "cam-resource-v1",
                "scratch_mount": "/scratch",
                "sender_nspid": os.getpid(),
                "userns_inode": ns["user"],
                "version": 1,
            }
            child.sendmsg(
                [b"CAM1 READY\n" + canonical_json_bytes(body)],
                [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("2i", cfd, pfd))],
            )
        finally:
            child.close()
            os._exit(0)
    child.close()
    waited, status = os.waitpid(sender, 0)
    assert waited == sender and status == 0
    received = None
    try:
        received = recv_ready(host)
        assert received.credential_pid == sender
        assert pidfd_terminal(received.sender_pidfd)
    finally:
        if received is not None:
            received.close()
        os.close(cfd)
        os.close(pfd)
        host.close()


def test_release_packet_is_exact_and_bounded() -> None:
    nonce = bytes(range(32))
    assert release_packet(nonce) == b"CAM1 RELEASE\0" + nonce
    with pytest.raises(ValueError):
        release_packet(b"short")
    assert CAM_CONTROL_MAX_BYTES == 65_536


def test_kernel_attaches_credentials_and_pidfd_to_same_message() -> None:
    host, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    received: list[int] = []
    try:
        configure_control_receiver(host)
        child.sendmsg([b"probe"])
        data, anc, flags, _ = host.recvmsg(
            64,
            socket.CMSG_SPACE(struct.calcsize("3i")) + socket.CMSG_SPACE(struct.calcsize("i")),
            socket.MSG_CMSG_CLOEXEC,
        )
        assert data == b"probe"
        assert flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) == 0
        kinds: list[tuple[int, int]] = []
        for level, kind, payload in anc:
            kinds.append((level, kind))
            if level == socket.SOL_SOCKET and kind == 4:
                received.append(struct.unpack("i", payload[:4])[0])
        assert (socket.SOL_SOCKET, socket.SCM_CREDENTIALS) in kinds
        assert (socket.SOL_SOCKET, 4) in kinds
        assert len(received) == 1
        assert os.get_inheritable(received[0]) is False
    finally:
        for fd in received:
            os.close(fd)
        host.close()
        child.close()
