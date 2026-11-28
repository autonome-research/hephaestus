"""No-work bootstrap and framing tests for the inactive CAM runtime."""

from __future__ import annotations

import hashlib
import os
import socket
import struct
from pathlib import Path

import pytest
from hephaestus.core.executor.sandbox.cam_bootstrap import (
    RELEASE_EXIT,
    append_progress_frame,
    await_release,
    write_candidate,
)
from hephaestus.core.executor.sandbox.cam_runtime import (
    CamProtocolError,
    canonical_json_bytes,
    parse_progress,
    release_packet,
)


def test_eof_before_release_does_no_work() -> None:
    host, bootstrap = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    host.close()
    try:
        nonce = bytes(range(32))
        assert await_release(bootstrap, nonce, timeout_s=0.2) is False
    finally:
        bootstrap.close()


@pytest.mark.parametrize(
    "packet",
    [b"", b"CAM1 RELEASE\0" + b"x" * 31, b"CAM1 RELEASE\0" + b"x" * 33, b"wrong"],
)
def test_wrong_release_is_rejected(packet: bytes) -> None:
    host, bootstrap = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    try:
        host.send(packet)
        assert await_release(bootstrap, bytes(range(32)), timeout_s=0.2) is False
    finally:
        host.close()
        bootstrap.close()


def test_release_remains_valid_when_host_closes_after_complete_packet() -> None:
    host, bootstrap = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    nonce = bytes(range(32))
    host.send(release_packet(nonce))
    host.close()
    try:
        assert await_release(bootstrap, nonce, timeout_s=0.2) is True
    finally:
        bootstrap.close()


def test_exact_release_is_only_positive_lane() -> None:
    host, bootstrap = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    try:
        nonce = bytes(range(32))
        host.send(release_packet(nonce))
        assert await_release(bootstrap, nonce, timeout_s=0.2) is True
    finally:
        host.close()
        bootstrap.close()
    assert RELEASE_EXIT == 125


def test_candidate_atomic_name_and_progress_frames(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    progress = tmp_path / "progress"
    candidate.mkdir()
    progress.mkdir()
    candidate_fd = os.open(candidate, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    progress_fd = os.open(progress, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        payload = canonical_json_bytes({"rows": [], "version": 1})
        write_candidate(candidate_fd, "ab" * 32, payload)
        append_progress_frame(progress_fd, canonical_json_bytes({"event": 1, "sequence": 0}))
        append_progress_frame(progress_fd, canonical_json_bytes({"event": 2, "sequence": 1}))
    finally:
        os.close(candidate_fd)
        os.close(progress_fd)
    assert sorted(p.name for p in candidate.iterdir()) == ["candidate.v1"]
    frames = parse_progress((progress / "progress.v1").read_bytes())
    assert frames == ({"event": 1, "sequence": 0}, {"event": 2, "sequence": 1})
    assert hashlib.sha256(payload).hexdigest()


def test_progress_duplicate_or_out_of_order_sequence_rejected() -> None:
    payloads = [
        canonical_json_bytes({"event": "a", "sequence": 0}),
        canonical_json_bytes({"event": "b", "sequence": 0}),
    ]
    raw = b"".join(
        struct.pack(">I", len(payload)) + payload + hashlib.sha256(payload).digest()
        for payload in payloads
    )
    with pytest.raises(CamProtocolError, match="out of order"):
        parse_progress(raw)


def test_progress_partial_or_corrupt_frame_rejected() -> None:
    payload = canonical_json_bytes({"event": 1, "sequence": 0})
    frame = struct.pack(">I", len(payload)) + payload + hashlib.sha256(payload).digest()
    for broken in (frame[:-1], frame[:-32] + b"x" * 32, struct.pack(">I", 256 * 1024 + 1)):
        with pytest.raises(CamProtocolError):
            parse_progress(broken)
