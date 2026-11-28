# pyright: reportPrivateUsage=false
"""Inactive, compute-only CAM runtime primitives.

This module deliberately has no production caller.  It owns the Stage R wire
format, Linux identity primitives, exact direct-child wait anchor, fixed
resource profile, and post-cleanup stage reader.  It does not import project,
store, geometry, server, or publication code.

The live launcher is fail closed: Linux-only facilities which are part of the
profile are requirements, not optional accelerators.  In particular, a READY
sender is identified only by the kernel ``SCM_PIDFD`` attached to that READY
packet after ``SO_PASSPIDFD`` was enabled on the receiver.  Its credential PID
is never reopened as a pidfd.
"""

from __future__ import annotations

import array
import contextlib
import errno
import fcntl
import hashlib
import hmac
import json
import os
import re
import resource
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Final

CAM_MANIFEST_MAX_BYTES: Final = 1024 * 1024
CAM_STATUS_LINE_MAX_BYTES: Final = 16 * 1024
CAM_STATUS_MAX_BYTES: Final = 64 * 1024
CAM_CONTROL_MAX_BYTES: Final = 65_536
CAM_PROGRESS_FRAME_MAX_BYTES: Final = 256 * 1024
CAM_PROGRESS_MAX_BYTES: Final = 7 * 1024**2
CAM_CANDIDATE_MAX_BYTES: Final = 40 * 1024**2
CAM_RELEASE_PREFIX: Final = b"CAM1 RELEASE\0"
CAM_READY_PREFIX: Final = b"CAM1 READY\n"
SO_PASSPIDFD: Final = 76
SCM_PIDFD: Final = 4
PIDFD_INFO_PID: Final = 1 << 0
PIDFD_INFO_CREDS: Final = 1 << 1
PIDFD_INFO_SUPPORTED_MASK: Final = 1 << 5
# _IOWR(0xff, 11, struct pidfd_info), where the current structure is 88 bytes.
PIDFD_GET_INFO: Final = 0xC058FF0B
RESOLVE_NO_SYMLINKS: Final = 0x04
RESOLVE_BENEATH: Final = 0x08
RESOLVE_NO_MAGICLINKS: Final = 0x02
_OPENAT2_NR_X86_64: Final = 437
_F_ADD_SEALS: Final = getattr(fcntl, "F_ADD_SEALS", 1033)
_F_GET_SEALS: Final = getattr(fcntl, "F_GET_SEALS", 1034)
_F_SEAL_SEAL: Final = getattr(fcntl, "F_SEAL_SEAL", 0x0001)
_F_SEAL_SHRINK: Final = getattr(fcntl, "F_SEAL_SHRINK", 0x0002)
_F_SEAL_GROW: Final = getattr(fcntl, "F_SEAL_GROW", 0x0004)
_F_SEAL_WRITE: Final = getattr(fcntl, "F_SEAL_WRITE", 0x0008)
_REQUIRED_MANIFEST_SEALS: Final = _F_SEAL_WRITE | _F_SEAL_GROW | _F_SEAL_SHRINK | _F_SEAL_SEAL
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
_REQUEST_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
_LOGICAL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_ARTIFACT_REF_RE = re.compile(r"artifact:([A-Za-z0-9_][A-Za-z0-9_.-]*):sha256:([0-9a-f]{64})\Z")
_CAM_LEDGER_POINTERS: Final = {
    "fixture": "cam-fixtures-state",
    "operation": "cam-operations-state",
    "setup": "cam-setups-state",
    "stock": "cam-stock-state",
    "wcs": "cam-wcs-state",
}


class CamRuntimeError(RuntimeError):
    """Base fail-closed Stage R error carrying a private classification."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class CamProtocolError(CamRuntimeError):
    """Malformed or cross-bound Stage R bytes."""

    def __init__(self, message: str) -> None:
        super().__init__("cam_protocol_invalid", message)


class CamUnavailableError(CamRuntimeError):
    """Required secure-Linux capability is absent or unproved."""

    def __init__(self, message: str) -> None:
        super().__init__("sandbox_unavailable", message)


class CamOutputLimitError(CamRuntimeError):
    """One of the package-owned output limits was exceeded."""

    def __init__(self, message: str) -> None:
        super().__init__("cam_output_limit", message)


@dataclass(frozen=True)
class CamResourceV1:
    """The immutable numerical ``cam-resource-v1`` profile."""

    name: str = "cam-resource-v1"
    deadline_max_seconds: int = 300
    candidate_bytes: int = 48 * 1024**2
    candidate_inodes: int = 8
    progress_bytes: int = 8 * 1024**2
    progress_inodes: int = 4
    scratch_bytes: int = 2 * 1024**3
    scratch_inodes: int = 16_384
    address_space_bytes: int = 6 * 1024**3
    nproc: int = 4096
    nofile: int = 256
    cpu_soft_seconds: int = 300
    cpu_hard_seconds: int = 301
    diagnostics_bytes: int = 1024**2
    pipe_bytes: int = 64 * 1024


CAM_RESOURCE_V1: Final = CamResourceV1()


def _reject_constant(value: str) -> None:
    raise CamProtocolError(f"non-finite JSON number {value!r}")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise CamProtocolError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def canonical_json_bytes(value: object) -> bytes:
    """Return strict UTF-8 canonical JSON without a trailing newline."""
    try:
        text = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise CamProtocolError("value is not canonical-JSON encodable") from exc
    return text.encode("utf-8")


def _parse_canonical(raw: bytes, *, maximum: int, label: str) -> object:
    if len(raw) > maximum:
        raise CamProtocolError(f"{label} exceeds {maximum} bytes")
    if not raw:
        raise CamProtocolError(f"empty {label}")
    try:
        text = raw.decode("utf-8", errors="strict")
        value = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CamProtocolError(f"malformed {label}") from exc
    if canonical_json_bytes(value) != raw:
        raise CamProtocolError(f"noncanonical {label}")
    return value


def _parse_bounded_json(raw: bytes, *, maximum: int, label: str) -> object:
    """Decode bounded strict JSON where the external producer is not canonical."""
    if len(raw) > maximum or not raw:
        raise CamProtocolError(f"invalid bounded {label}")
    try:
        return json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CamProtocolError(f"malformed {label}") from exc


def _exact_keys(record: Mapping[str, object], expected: frozenset[str], label: str) -> None:
    actual = frozenset(record)
    if actual != expected:
        raise CamProtocolError(
            f"{label} fields differ: missing={sorted(expected - actual)!r}, "
            f"unknown={sorted(actual - expected)!r}"
        )


def _integer(value: object, label: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise CamProtocolError(f"{label} must be an integer >= {minimum}")
    return value


def _string(value: object, label: str, *, maximum: int = 4096) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > maximum:
        raise CamProtocolError(f"{label} must be a bounded nonempty string")
    return value


def _digest(value: object, label: str) -> str:
    result = _string(value, label, maximum=64)
    if _DIGEST_RE.fullmatch(result) is None:
        raise CamProtocolError(f"{label} must be 64 lowercase hexadecimal characters")
    return result


@dataclass(frozen=True)
class CamInputRefV1:
    logical_name: str
    sha256: str
    size: int
    readonly_mount: str


@dataclass(frozen=True)
class CamRequestManifestV1:
    version: int
    request_id: str
    generation: int
    mode: str
    record: bool
    ordered_census: tuple[str, ...]
    request_start_monotonic_ns: int
    deadline_monotonic_ns: int
    boot_id: str
    capture_digest: str
    input_refs: tuple[CamInputRefV1, ...]
    setup_generation: int
    operation_generation: int
    audit_revision: int
    worker_closure_digest: str
    protocol_digest: str
    qualification_key_digest: str
    profile_digest: str
    resource_profile: str
    canonical_bytes: bytes = field(repr=False, compare=False)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


_MANIFEST_FIELDS = frozenset(
    {
        "version",
        "request_id",
        "generation",
        "mode",
        "record",
        "ordered_census",
        "request_start_monotonic_ns",
        "deadline_monotonic_ns",
        "boot_id",
        "capture_digest",
        "input_refs",
        "setup_generation",
        "operation_generation",
        "audit_revision",
        "worker_closure_digest",
        "protocol_digest",
        "qualification_key_digest",
        "profile_digest",
        "resource_profile",
    }
)
_INPUT_FIELDS = frozenset({"logical_name", "sha256", "size", "readonly_mount"})


def parse_manifest(raw: bytes) -> CamRequestManifestV1:
    """Strictly decode one canonical ``CamRequestManifestV1``."""
    value = _parse_canonical(raw, maximum=CAM_MANIFEST_MAX_BYTES, label="request manifest")
    if not isinstance(value, dict):
        raise CamProtocolError("request manifest must be an object")
    record: dict[str, object] = value
    _exact_keys(record, _MANIFEST_FIELDS, "request manifest")
    if _integer(record["version"], "version", minimum=1) != 1:
        raise CamProtocolError("unsupported request manifest version")
    request_id = _string(record["request_id"], "request_id", maximum=32)
    if _REQUEST_ID_RE.fullmatch(request_id) is None:
        raise CamProtocolError("request_id must encode exactly 128 random bits")
    mode = _string(record["mode"], "mode", maximum=8)
    if mode not in {"full", "selected"}:
        raise CamProtocolError("mode must be full or selected")
    record_flag = record["record"]
    if not isinstance(record_flag, bool):
        raise CamProtocolError("record must be boolean")
    census_value = record["ordered_census"]
    if not isinstance(census_value, list) or len(census_value) > 100_000:
        raise CamProtocolError("ordered_census must be a bounded array")
    census: list[str] = []
    for item in census_value:
        census.append(_string(item, "setup id", maximum=1024))
    if len(census) != len(set(census)):
        raise CamProtocolError("ordered_census contains a duplicate setup id")
    refs_value = record["input_refs"]
    if not isinstance(refs_value, list) or len(refs_value) > 4096:
        raise CamProtocolError("input_refs must be a bounded array")
    refs: list[CamInputRefV1] = []
    seen: set[str] = set()
    for item in refs_value:
        if not isinstance(item, dict):
            raise CamProtocolError("input_ref must be an object")
        ref_record: dict[str, object] = item
        _exact_keys(ref_record, _INPUT_FIELDS, "input_ref")
        logical = _string(ref_record["logical_name"], "logical_name", maximum=128)
        if _LOGICAL_RE.fullmatch(logical) is None:
            raise CamProtocolError("invalid input logical_name")
        if logical in seen:
            raise CamProtocolError("duplicate input logical_name")
        seen.add(logical)
        mount = _string(ref_record["readonly_mount"], "readonly_mount", maximum=512)
        if mount != f"/inputs/{logical}":
            raise CamProtocolError("readonly_mount is outside the fixed /inputs allowlist")
        refs.append(
            CamInputRefV1(
                logical_name=logical,
                sha256=_digest(ref_record["sha256"], "input sha256"),
                size=_integer(ref_record["size"], "input size"),
                readonly_mount=mount,
            )
        )
    capture_digest = _digest(record["capture_digest"], "capture_digest")
    captures = [ref for ref in refs if ref.logical_name == "cam.capture.v2"]
    if len(captures) != 1 or captures[0].sha256 != capture_digest:
        raise CamProtocolError("sealed cam.capture.v2 input must equal capture_digest")
    start = _integer(record["request_start_monotonic_ns"], "request start", minimum=1)
    deadline = _integer(record["deadline_monotonic_ns"], "deadline", minimum=1)
    if deadline <= start:
        raise CamProtocolError("deadline must be later than request start")
    if deadline - start > CAM_RESOURCE_V1.deadline_max_seconds * 1_000_000_000:
        raise CamProtocolError("deadline interval exceeds 300 seconds")
    if record["resource_profile"] != CAM_RESOURCE_V1.name:
        raise CamProtocolError("unsupported resource profile")
    return CamRequestManifestV1(
        version=1,
        request_id=request_id,
        generation=_integer(record["generation"], "generation", minimum=1),
        mode=mode,
        record=record_flag,
        ordered_census=tuple(census),
        request_start_monotonic_ns=start,
        deadline_monotonic_ns=deadline,
        boot_id=_string(record["boot_id"], "boot_id", maximum=64),
        capture_digest=capture_digest,
        input_refs=tuple(refs),
        setup_generation=_integer(record["setup_generation"], "setup_generation"),
        operation_generation=_integer(record["operation_generation"], "operation_generation"),
        audit_revision=_integer(record["audit_revision"], "audit_revision"),
        worker_closure_digest=_digest(record["worker_closure_digest"], "worker closure"),
        protocol_digest=_digest(record["protocol_digest"], "protocol digest"),
        qualification_key_digest=_digest(
            record["qualification_key_digest"], "qualification key digest"
        ),
        profile_digest=_digest(record["profile_digest"], "profile digest"),
        resource_profile=CAM_RESOURCE_V1.name,
        canonical_bytes=raw,
    )


def _hash_fd(fd: int, *, maximum: int | None = None) -> tuple[int, str]:
    hasher = hashlib.sha256()
    total = 0
    position = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        while True:
            chunk = os.read(fd, 128 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if maximum is not None and total > maximum:
                raise CamOutputLimitError(f"file exceeds {maximum} bytes")
            hasher.update(chunk)
    finally:
        os.lseek(fd, position, os.SEEK_SET)
    return total, hasher.hexdigest()


def _capture_hash(value: object, label: str) -> str:
    text = _string(value, label, maximum=71)
    if not text.startswith("sha256:") or _DIGEST_RE.fullmatch(text[7:]) is None:
        raise CamProtocolError(f"{label} must be an exact sha256: reference")
    return text[7:]


@dataclass(frozen=True)
class _CaptureClosure:
    dependencies: frozenset[str]
    bundle_artifacts: tuple[tuple[str, str], ...]


def _validate_capture_descriptor(manifest: CamRequestManifestV1, raw: bytes) -> _CaptureClosure:
    value = _parse_canonical(raw, maximum=CAM_MANIFEST_MAX_BYTES, label="cam.capture.v2")
    if not isinstance(value, dict):
        raise CamProtocolError("cam.capture.v2 must be an object")
    _exact_keys(
        value,
        frozenset(
            {
                "schema",
                "kind",
                "ordered_census",
                "setup_generation",
                "operation_generation",
                "audit_revision",
                "input_refs",
            }
        ),
        "cam.capture.v2",
    )
    if (
        value["schema"] != 2
        or value["kind"] != "cam-capture"
        or value["ordered_census"] != list(manifest.ordered_census)
        or value["setup_generation"] != manifest.setup_generation
        or value["operation_generation"] != manifest.operation_generation
        or value["audit_revision"] != manifest.audit_revision
    ):
        raise CamProtocolError("capture preimage differs from manifest census/generations")
    refs = value["input_refs"]
    if not isinstance(refs, dict):
        raise CamProtocolError("capture input_refs must be an object")
    _exact_keys(
        refs,
        frozenset({"config", "config_path", "pointers", "declarations", "registries", "parts"}),
        "capture input_refs",
    )
    dependencies = {
        _capture_hash(refs["config"], "capture config"),
        _capture_hash(refs["registries"], "capture registries"),
    }
    config_path = _string(refs["config_path"], "capture config_path")
    if not config_path.startswith("/") or ".." in Path(config_path).parts:
        raise CamProtocolError("capture config_path is not canonical absolute")
    pointers = refs["pointers"]
    declarations = refs["declarations"]
    parts = refs["parts"]
    if not isinstance(pointers, dict) or not isinstance(declarations, dict):
        raise CamProtocolError("capture ledger maps must be objects")
    if pointers != _CAM_LEDGER_POINTERS or set(declarations) != set(_CAM_LEDGER_POINTERS):
        raise CamProtocolError("capture ledger kinds or exact pointer names differ")
    for kind, pointer in pointers.items():
        _string(kind, "ledger kind", maximum=128)
        _string(pointer, "ledger pointer", maximum=512)
        declaration = declarations[kind]
        if declaration is not None:
            dependencies.add(_capture_hash(declaration, "ledger declaration"))
    if not isinstance(parts, dict) or len(parts) > 100_000:
        raise CamProtocolError("capture parts must be a bounded full map")
    bundle_artifacts: list[tuple[str, str]] = []
    for name, captured in parts.items():
        _string(name, "captured part name", maximum=1024)
        if not isinstance(captured, dict):
            raise CamProtocolError("captured part fact must be an object")
        if not captured:
            continue
        _exact_keys(captured, frozenset({"artifact_ref", "bundle_ref"}), "captured part")
        artifact = _string(captured["artifact_ref"], "artifact_ref")
        match = _ARTIFACT_REF_RE.fullmatch(artifact)
        if match is None:
            raise CamProtocolError("artifact_ref is not an exact typed artifact hash")
        dependencies.add(match.group(2))
        bundle = captured["bundle_ref"]
        if bundle is not None:
            bundle_digest = _capture_hash(bundle, "bundle_ref")
            dependencies.add(bundle_digest)
            bundle_artifacts.append((bundle_digest, artifact))
    return _CaptureClosure(frozenset(dependencies), tuple(bundle_artifacts))


def verify_manifest_inputs(manifest: CamRequestManifestV1, input_fds: Mapping[str, int]) -> None:
    """Verify exact bytes and the full S-30 capture transport closure."""
    expected = {ref.logical_name for ref in manifest.input_refs}
    if set(input_fds) != expected:
        raise CamProtocolError("input descriptor set differs from sealed manifest")
    for ref in manifest.input_refs:
        fd = input_fds[ref.logical_name]
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise CamProtocolError("manifest input is not a regular file")
        size, digest = _hash_fd(fd, maximum=CAM_MANIFEST_MAX_BYTES * 1024)
        after = os.fstat(fd)
        identity_before = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        identity_after = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        if identity_before != identity_after or size != ref.size or digest != ref.sha256:
            raise CamProtocolError(f"input identity mismatch for {ref.logical_name}")
    capture_fd = input_fds["cam.capture.v2"]
    position = os.lseek(capture_fd, 0, os.SEEK_CUR)
    try:
        os.lseek(capture_fd, 0, os.SEEK_SET)
        capture_raw = os.read(capture_fd, CAM_MANIFEST_MAX_BYTES + 1)
    finally:
        os.lseek(capture_fd, position, os.SEEK_SET)
    closure = _validate_capture_descriptor(manifest, capture_raw)
    transported_refs = [ref for ref in manifest.input_refs if ref.logical_name != "cam.capture.v2"]
    transported = frozenset(ref.sha256 for ref in transported_refs)
    if transported != closure.dependencies or len(transported) != len(transported_refs):
        raise CamProtocolError("capture dependency transport closure is not exact")
    fd_by_digest = {ref.sha256: input_fds[ref.logical_name] for ref in transported_refs}
    for bundle_digest, artifact_ref in closure.bundle_artifacts:
        bundle_fd = fd_by_digest[bundle_digest]
        position = os.lseek(bundle_fd, 0, os.SEEK_CUR)
        try:
            os.lseek(bundle_fd, 0, os.SEEK_SET)
            bundle_raw = os.read(bundle_fd, CAM_MANIFEST_MAX_BYTES * 16 + 1)
        finally:
            os.lseek(bundle_fd, position, os.SEEK_SET)
        bundle = _parse_canonical(
            bundle_raw,
            maximum=CAM_MANIFEST_MAX_BYTES * 16,
            label="captured build bundle",
        )
        if not isinstance(bundle, dict) or bundle.get("kind") != "build_bundle":
            raise CamProtocolError("captured bundle is not a build_bundle")
        result = bundle.get("result")
        if (
            bundle.get("artifact_ref") != artifact_ref
            or not isinstance(result, dict)
            or result.get("artifact_ref") != artifact_ref
        ):
            raise CamProtocolError("captured bundle result does not name exact artifact")


def parse_runtime_status(raw: bytes) -> tuple[int, int | None]:
    """Parse the complete bounded bwrap JSON-lines status stream."""
    if len(raw) > CAM_STATUS_MAX_BYTES:
        raise CamProtocolError("runtime status stream exceeds 64 KiB")
    if not raw or not raw.endswith(b"\n"):
        raise CamProtocolError("runtime status is missing a final newline")
    child_pid: int | None = None
    exit_code: int | None = None
    for line in raw.splitlines(keepends=True):
        if len(line) > CAM_STATUS_LINE_MAX_BYTES:
            raise CamProtocolError("runtime status line exceeds 16 KiB")
        value = _parse_bounded_json(
            line[:-1], maximum=CAM_STATUS_LINE_MAX_BYTES, label="status line"
        )
        if not isinstance(value, dict):
            raise CamProtocolError("runtime status line must be an object")
        if "child-pid" in value:
            if child_pid is not None:
                raise CamProtocolError("duplicate child-pid status")
            child_pid = _integer(value["child-pid"], "child-pid", minimum=1)
        if "exit-code" in value:
            if exit_code is not None:
                raise CamProtocolError("duplicate exit-code status")
            candidate = value["exit-code"]
            if isinstance(candidate, bool) or not isinstance(candidate, int):
                raise CamProtocolError("exit-code must be integer")
            exit_code = candidate
    if child_pid is None:
        raise CamProtocolError("status stream contains no child-pid")
    return child_pid, exit_code


def configure_control_receiver(receiver: socket.socket) -> None:
    """Enable and read back kernel credentials/pidfd attachment before spawn."""
    if receiver.family != socket.AF_UNIX or receiver.type & 0xF != socket.SOCK_SEQPACKET:
        raise CamUnavailableError("control receiver is not AF_UNIX SOCK_SEQPACKET")
    for option in (socket.SO_PASSCRED, SO_PASSPIDFD):
        try:
            receiver.setsockopt(socket.SOL_SOCKET, option, 1)
            enabled = receiver.getsockopt(socket.SOL_SOCKET, option)
        except OSError as exc:
            raise CamUnavailableError(f"required socket option {option} unavailable") from exc
        if enabled != 1:
            raise CamUnavailableError(f"required socket option {option} did not remain enabled")


def release_packet(nonce: bytes) -> bytes:
    if len(nonce) != 32:
        raise ValueError("release nonce must be exactly 32 bytes")
    return CAM_RELEASE_PREFIX + nonce


_READY_FIELDS = frozenset(
    {
        "version",
        "nonce_hex",
        "request_manifest_sha256",
        "profile_digest",
        "bootstrap_digest",
        "resource_profile",
        "sender_nspid",
        "pidns_inode",
        "userns_inode",
        "netns_inode",
        "mntns_inode",
        "candidate_mount",
        "progress_mount",
        "scratch_mount",
    }
)


@dataclass(frozen=True)
class ReadyMessageV1:
    body: Mapping[str, object]
    credential_pid: int
    credential_uid: int
    credential_gid: int
    sender_pidfd: int
    candidate_dirfd: int
    progress_dirfd: int

    @property
    def nonce(self) -> bytes:
        return bytes.fromhex(str(self.body["nonce_hex"]))

    def close(self) -> None:
        for fd in (self.sender_pidfd, self.candidate_dirfd, self.progress_dirfd):
            with contextlib.suppress(OSError):
                os.close(fd)


def _received_ints(payload: bytes) -> list[int]:
    width = struct.calcsize("i")
    if len(payload) % width:
        raise CamProtocolError("ancillary descriptor payload has trailing bytes")
    values = array.array("i")
    values.frombytes(payload)
    return list(values)


def recv_ready(receiver: socket.socket) -> ReadyMessageV1:
    """Receive exactly one READY and its fixed same-message ancillary set."""
    ancillary_size = (
        socket.CMSG_SPACE(struct.calcsize("3i"))
        + socket.CMSG_SPACE(struct.calcsize("i"))
        + socket.CMSG_SPACE(struct.calcsize("2i"))
    )
    owned: list[int] = []
    try:
        data, ancdata, flags, address = receiver.recvmsg(
            CAM_CONTROL_MAX_BYTES,
            ancillary_size,
            socket.MSG_CMSG_CLOEXEC,
        )
        del address
        # The kernel may return complete descriptor-bearing cmsgs alongside a
        # truncation flag or after an earlier invalid cmsg.  Take ownership of
        # every complete integer first so every rejection path can close it.
        descriptor_records: dict[int, list[list[int]]] = {SCM_PIDFD: [], socket.SCM_RIGHTS: []}
        for level, kind, payload in ancdata:
            if level == socket.SOL_SOCKET and kind in descriptor_records:
                width = struct.calcsize("i")
                complete = payload[: len(payload) - len(payload) % width]
                fds = _received_ints(complete) if complete else []
                owned.extend(fds)
                descriptor_records[kind].append(fds)
        if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
            raise CamProtocolError("truncated READY packet or ancillary data")
        if not data:
            raise CamProtocolError("control EOF before READY")
        credentials: list[tuple[int, int, int]] = []
        pidfds: list[int] = []
        rights: list[int] = []
        pidfd_index = 0
        rights_index = 0
        for level, kind, payload in ancdata:
            if level != socket.SOL_SOCKET:
                raise CamProtocolError("unexpected ancillary level")
            if kind == socket.SCM_CREDENTIALS:
                if len(payload) != struct.calcsize("3i"):
                    raise CamProtocolError("malformed SCM_CREDENTIALS")
                credentials.append(struct.unpack("3i", payload))
            elif kind == SCM_PIDFD:
                if len(payload) % struct.calcsize("i"):
                    raise CamProtocolError("ancillary descriptor payload has trailing bytes")
                pidfds.extend(descriptor_records[kind][pidfd_index])
                pidfd_index += 1
            elif kind == socket.SCM_RIGHTS:
                if len(payload) % struct.calcsize("i"):
                    raise CamProtocolError("ancillary descriptor payload has trailing bytes")
                rights.extend(descriptor_records[kind][rights_index])
                rights_index += 1
            else:
                raise CamProtocolError("unexpected ancillary type")
        if len(credentials) != 1 or len(pidfds) != 1 or len(rights) != 2:
            observed = [(level, kind, len(payload)) for level, kind, payload in ancdata]
            raise CamProtocolError(
                "READY ancillary set is not exactly credentials/pidfd/two dirfds "
                f"(credentials={len(credentials)},pidfds={len(pidfds)},"
                f"rights={len(rights)},records={observed!r})"
            )
        for fd in (*pidfds, *rights):
            if fd < 0 or fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC == 0:
                raise CamProtocolError("received descriptor is invalid or not close-on-exec")
        if not data.startswith(CAM_READY_PREFIX):
            raise CamProtocolError("READY prefix mismatch")
        value = _parse_canonical(
            data[len(CAM_READY_PREFIX) :],
            maximum=CAM_CONTROL_MAX_BYTES - len(CAM_READY_PREFIX),
            label="READY body",
        )
        if not isinstance(value, dict):
            raise CamProtocolError("READY body must be an object")
        body: dict[str, object] = value
        _exact_keys(body, _READY_FIELDS, "READY")
        if _integer(body["version"], "READY version", minimum=1) != 1:
            raise CamProtocolError("unsupported READY version")
        nonce_hex = _string(body["nonce_hex"], "READY nonce", maximum=64)
        if _DIGEST_RE.fullmatch(nonce_hex) is None:
            raise CamProtocolError("READY nonce is not 32 lowercase-hex bytes")
        for name in (
            "request_manifest_sha256",
            "profile_digest",
            "bootstrap_digest",
        ):
            _digest(body[name], name)
        if body["resource_profile"] != CAM_RESOURCE_V1.name:
            raise CamProtocolError("READY resource profile mismatch")
        _integer(body["sender_nspid"], "sender_nspid", minimum=1)
        for name in ("pidns_inode", "userns_inode", "netns_inode", "mntns_inode"):
            _integer(body[name], name, minimum=1)
        expected_mounts = {
            "candidate_mount": "/stage/candidate",
            "progress_mount": "/stage/progress",
            "scratch_mount": "/scratch",
        }
        for name, expected in expected_mounts.items():
            if body[name] != expected:
                raise CamProtocolError(f"READY {name} mismatch")
        pid, uid, gid = credentials[0]
        if pid <= 0:
            raise CamProtocolError("READY credential PID is not positive")
        message = ReadyMessageV1(
            body=body,
            credential_pid=pid,
            credential_uid=uid,
            credential_gid=gid,
            sender_pidfd=pidfds[0],
            candidate_dirfd=rights[0],
            progress_dirfd=rights[1],
        )
        owned.clear()
        return message
    except BaseException:
        for fd in owned:
            with contextlib.suppress(OSError):
                os.close(fd)
        raise


@dataclass(frozen=True)
class PidfdInfo:
    mask: int
    pid: int
    tgid: int
    ruid: int
    rgid: int


def pidfd_get_info(pidfd: int) -> PidfdInfo:
    """Require PIDFD_GET_INFO's handle-bound PID and credential fields."""
    buffer = bytearray(88)
    struct.pack_into("=Q", buffer, 0, PIDFD_INFO_PID | PIDFD_INFO_CREDS | PIDFD_INFO_SUPPORTED_MASK)
    try:
        fcntl.ioctl(pidfd, PIDFD_GET_INFO, buffer, True)
    except OSError as exc:
        raise CamUnavailableError("PIDFD_GET_INFO is unavailable for READY sender") from exc
    unpacked = struct.unpack("=QQ11Ii4IQ", buffer)
    mask = unpacked[0]
    # mask,cgroupid,pid,tgid,ppid,ruid,rgid,...
    if mask & (PIDFD_INFO_PID | PIDFD_INFO_CREDS) != PIDFD_INFO_PID | PIDFD_INFO_CREDS:
        raise CamUnavailableError("PIDFD_GET_INFO omitted PID or credential fields")
    return PidfdInfo(
        mask=mask,
        pid=unpacked[2],
        tgid=unpacked[3],
        ruid=unpacked[5],
        rgid=unpacked[6],
    )


def pidfd_terminal(pidfd: int) -> bool:
    poller = select.poll()
    poller.register(pidfd, select.POLLIN | select.POLLERR | select.POLLHUP)
    return bool(poller.poll(0))


@dataclass(frozen=True)
class ProcIdentity:
    pid: int
    start_ticks: int
    nspid: tuple[int, ...]
    namespaces: Mapping[str, tuple[int, int]]
    executable: tuple[int, int, int, str]
    ppid: int
    pgrp: int
    session: int
    tty_nr: int


def read_proc_identity(pid: int) -> ProcIdentity:
    """Read one complete process identity through fresh procfs opens."""
    if pid <= 0:
        raise CamProtocolError("process lookup key is not positive")
    root = f"/proc/{pid}"
    try:
        raw_stat = Path(root, "stat").read_text(encoding="ascii")
        close = raw_stat.rfind(")")
        fields = raw_stat[close + 2 :].split()
        if close < 0 or len(fields) < 20:
            raise ValueError("short stat")
        status = Path(root, "status").read_text(encoding="ascii")
        nspid_line = next(line for line in status.splitlines() if line.startswith("NSpid:"))
        nspid = tuple(int(part) for part in nspid_line.split()[1:])
        if not nspid or any(part <= 0 for part in nspid):
            raise ValueError("invalid NSpid")
        namespaces: dict[str, tuple[int, int]] = {}
        for name in ("pid", "user", "net", "mnt", "ipc", "uts"):
            nsfd = os.open(f"{root}/ns/{name}", os.O_PATH | os.O_CLOEXEC)
            try:
                nsstat = os.fstat(nsfd)
                namespaces[name] = (nsstat.st_dev, nsstat.st_ino)
            finally:
                os.close(nsfd)
        path_fd = os.open(f"{root}/exe", os.O_PATH | os.O_CLOEXEC)
        read_fd = os.open(f"{root}/exe", os.O_RDONLY | os.O_CLOEXEC)
        try:
            path_stat = os.fstat(path_fd)
            read_stat = os.fstat(read_fd)
            if (path_stat.st_dev, path_stat.st_ino) != (read_stat.st_dev, read_stat.st_ino):
                raise CamProtocolError("process executable changed between opens")
            _, digest = _hash_fd(read_fd)
            executable = (path_stat.st_dev, path_stat.st_ino, path_stat.st_size, digest)
        finally:
            os.close(path_fd)
            os.close(read_fd)
        return ProcIdentity(
            pid=pid,
            start_ticks=int(fields[19]),
            nspid=nspid,
            namespaces=namespaces,
            executable=executable,
            ppid=int(fields[1]),
            pgrp=int(fields[2]),
            session=int(fields[3]),
            tty_nr=int(fields[4]),
        )
    except (OSError, StopIteration, ValueError) as exc:
        raise CamProtocolError("process identity could not be read completely") from exc


def bind_process(
    pid: int,
    *,
    require_namespace_pid1: bool = False,
    require_child_wnowait: bool = False,
) -> tuple[int, ProcIdentity]:
    """Bracket a numeric proc lookup with a newly opened exact pidfd."""
    first = read_proc_identity(pid)
    try:
        pidfd = _pidfd_open(pid)
    except OSError as exc:
        raise CamProtocolError("pidfd_open failed inside process identity bracket") from exc
    try:
        second = read_proc_identity(pid)
        stable = (
            (
                first.pid,
                first.start_ticks,
                first.executable,
            )
            == (
                second.pid,
                second.start_ticks,
                second.executable,
            )
            if require_child_wnowait
            else first == second
        )
        if not stable or pidfd_terminal(pidfd):
            raise CamProtocolError("process changed or became terminal during identity bracket")
        if require_child_wnowait:
            observed = os.waitid(
                getattr(os, "P_PIDFD", 3),
                pidfd,
                os.WEXITED | os.WNOWAIT | os.WNOHANG,
            )
            if observed is not None:
                raise CamProtocolError("launcher became waitable during WNOWAIT bracket")
        if require_namespace_pid1 and second.nspid[-1] != 1:
            raise CamProtocolError("reported child is not PID 1 in its final namespace")
        return pidfd, second
    except BaseException:
        os.close(pidfd)
        raise


Waitpid = Callable[[int, int], tuple[int, int]]
PidfdSignal = Callable[[int, int], None]


def _pidfd_open(pid: int) -> int:
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid, 0)
    if os.uname().machine != "x86_64":
        raise CamUnavailableError("pidfd_open syscall is unbound on this architecture")
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    fd = int(libc.syscall(434, pid, 0))
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, "pidfd_open failed")
    return fd


def _default_pidfd_signal(pidfd: int, sig: int) -> None:
    if hasattr(signal, "pidfd_send_signal"):
        signal.pidfd_send_signal(pidfd, sig, None, 0)
        return
    if os.uname().machine != "x86_64":
        raise CamUnavailableError("pidfd_send_signal syscall is unbound on this architecture")
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    result = int(libc.syscall(424, pidfd, sig, 0, 0))
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, "pidfd_send_signal failed")


@dataclass
class ExactChildWait:
    """Permanent creating-parent ownership of one direct child ``L``."""

    pid: int
    pidfd: int | None
    waitpid: Waitpid = os.waitpid
    pidfd_signal: PidfdSignal = _default_pidfd_signal
    _reaped: bool = field(default=False, init=False)
    _status: int | None = field(default=None, init=False)

    def signal(self, sig: int) -> None:
        if self._reaped:
            raise RuntimeError("cannot signal after exact child reap")
        if self.pidfd is None:
            raise CamRuntimeError("cam_cleanup_indeterminate", "launcher pidfd was never proved")
        self.pidfd_signal(self.pidfd, sig)

    def reap(self) -> int:
        if self._reaped:
            raise RuntimeError("exact direct child already reaped")
        while True:
            try:
                waited, status = self.waitpid(self.pid, 0)
                break
            except InterruptedError:
                continue
        if waited != self.pid:
            raise CamRuntimeError("cam_cleanup_indeterminate", "waitpid returned a different child")
        self._reaped = True
        self._status = status
        return status


@dataclass(frozen=True)
class CleanupState:
    cleanup_confirmed: bool
    linearization_ns: int | None
    launcher_wait_status: int | None
    pid1_terminal_ns: int | None
    rescue_used: bool


class CamCleanupOracle:
    """The exact two-edge S-16 cleanup conjunction."""

    def __init__(self, *, pid1_proved: bool = True) -> None:
        self._pid1_proved = pid1_proved
        self._pid1_terminal_ns: int | None = None
        self._launcher_reap_ns: int | None = None
        self._launcher_status: int | None = None
        self._rescue = False

    def mark_rescue_used(self) -> CleanupState:
        self._rescue = True
        return self.state

    def observe_pid1_terminal(self, monotonic_ns: int) -> CleanupState:
        if not self._pid1_proved:
            raise CamRuntimeError("cam_cleanup_indeterminate", "PID1 was never proved")
        if self._pid1_terminal_ns is not None:
            raise RuntimeError("PID1 terminal edge already observed")
        self._pid1_terminal_ns = monotonic_ns
        return self.state

    def observe_launcher_reap(self, wait_status: int, monotonic_ns: int) -> CleanupState:
        if self._launcher_reap_ns is not None:
            raise RuntimeError("launcher reap edge already observed")
        self._launcher_status = wait_status
        self._launcher_reap_ns = monotonic_ns
        return self.state

    @property
    def state(self) -> CleanupState:
        confirmed = (
            self._pid1_proved
            and self._pid1_terminal_ns is not None
            and self._launcher_reap_ns is not None
            and not self._rescue
        )
        if confirmed:
            assert self._pid1_terminal_ns is not None
            assert self._launcher_reap_ns is not None
            linearization = max(self._pid1_terminal_ns, self._launcher_reap_ns)
        else:
            linearization = None
        return CleanupState(
            cleanup_confirmed=confirmed,
            linearization_ns=linearization,
            launcher_wait_status=self._launcher_status,
            pid1_terminal_ns=self._pid1_terminal_ns,
            rescue_used=self._rescue,
        )


def qualification_key_digest(fields: Mapping[str, object]) -> str:
    """Digest a caller-visible exact qualification-key record."""
    return hashlib.sha256(canonical_json_bytes(dict(fields))).hexdigest()


class QualificationCache:
    """Process-local, exact-key-only cache; failures must call ``invalidate``."""

    def __init__(self) -> None:
        self._pid = os.getpid()
        self._entries: dict[str, Mapping[str, object]] = {}

    def _check_process(self) -> None:
        if os.getpid() != self._pid:
            self._entries.clear()
            self._pid = os.getpid()

    def get(self, key: str) -> Mapping[str, object] | None:
        self._check_process()
        return self._entries.get(key)

    def put(self, key: str, receipt: Mapping[str, object]) -> None:
        self._check_process()
        if receipt.get("passed") is not True or receipt.get("qualification_key_digest") != key:
            raise ValueError("only an exact passing qualification receipt may be cached")
        self._entries[key] = dict(receipt)

    def invalidate(self, key: str) -> None:
        self._check_process()
        self._entries.pop(key, None)


@dataclass(frozen=True)
class StageValidation:
    candidate_length: int
    candidate_sha256: str
    progress_length: int
    progress_sha256: str
    progress_frames: int
    progress_events: tuple[Mapping[str, object], ...]


def parse_progress(raw: bytes) -> tuple[Mapping[str, object], ...]:
    if len(raw) > CAM_PROGRESS_MAX_BYTES:
        raise CamOutputLimitError("progress.v1 exceeds 7 MiB")
    frames: list[Mapping[str, object]] = []
    offset = 0
    while offset < len(raw):
        if len(raw) - offset < 4:
            raise CamProtocolError("partial progress frame length")
        size = struct.unpack_from(">I", raw, offset)[0]
        offset += 4
        if size > CAM_PROGRESS_FRAME_MAX_BYTES:
            raise CamProtocolError("progress frame exceeds 256 KiB")
        end = offset + size
        digest_end = end + 32
        if digest_end > len(raw):
            raise CamProtocolError("partial progress frame")
        payload = raw[offset:end]
        if not hmac.compare_digest(hashlib.sha256(payload).digest(), raw[end:digest_end]):
            raise CamProtocolError("progress frame digest mismatch")
        value = _parse_canonical(
            payload, maximum=CAM_PROGRESS_FRAME_MAX_BYTES, label="progress payload"
        )
        if not isinstance(value, dict):
            raise CamProtocolError("progress payload must be an object")
        sequence = value.get("sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence != len(frames):
            raise CamProtocolError("progress frames are duplicated or out of order")
        frames.append(value)
        offset = digest_end
    return tuple(frames)


def _openat2_flags(dirfd: int, name: str, flags: int) -> int:
    if os.uname().machine != "x86_64":
        raise CamUnavailableError("openat2 syscall number is unbound on this architecture")
    import ctypes

    class OpenHow(ctypes.Structure):
        _fields_ = [
            ("flags", ctypes.c_uint64),
            ("mode", ctypes.c_uint64),
            ("resolve", ctypes.c_uint64),
        ]

    libc = ctypes.CDLL(None, use_errno=True)
    how = OpenHow(
        flags=flags,
        mode=0,
        resolve=RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS,
    )
    fd = libc.syscall(
        _OPENAT2_NR_X86_64,
        dirfd,
        name.encode(),
        ctypes.byref(how),
        ctypes.sizeof(how),
    )
    if fd < 0:
        error = ctypes.get_errno()
        if error in {errno.ENOSYS, errno.EINVAL}:
            raise CamUnavailableError("required openat2 resolve semantics unavailable")
        raise CamProtocolError(f"stage file open rejected with errno {error}")
    return int(fd)


def _bounded_entries(dirfd: int, allowed: str) -> tuple[str, ...]:
    # O_PATH is the authority handle but cannot itself be consumed by getdents.
    # Open a directory reader for "." beneath that retained handle, then stop
    # after allowed-count+1 rather than collecting an attacker-sized listing.
    reader = _openat2_flags(
        dirfd,
        ".",
        os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
    )
    entries: list[str] = []
    try:
        with os.scandir(reader) as iterator:
            for entry in iterator:
                entries.append(entry.name)
                if len(entries) > 1:
                    raise CamProtocolError(f"unexpected stage entry beside {allowed}")
    finally:
        os.close(reader)
    if entries and entries[0] != allowed:
        raise CamProtocolError(f"unexpected stage entry {entries[0]!r}")
    return tuple(entries)


def _openat2(dirfd: int, name: str) -> int:
    return _openat2_flags(
        dirfd,
        name,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
    )


def _read_stable_regular(
    dirfd: int,
    name: str,
    *,
    maximum: int,
    expected_uid: int,
    required: bool,
) -> bytes | None:
    try:
        fd = _openat2(dirfd, name)
    except CamProtocolError:
        if not required:
            return None
        raise
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise CamProtocolError(f"{name} is not regular")
        if before.st_uid != expected_uid or before.st_nlink != 1:
            raise CamProtocolError(f"{name} owner or link count is invalid")
        if stat.S_IMODE(before.st_mode) != 0o600:
            raise CamProtocolError(f"{name} mode is not exactly 0600")
        if before.st_size > maximum:
            raise CamOutputLimitError(f"{name} exceeds its logical limit")
        if before.st_size and before.st_blocks * 512 < before.st_size:
            raise CamProtocolError(f"{name} is sparse")
        chunks: list[bytes] = []
        remaining = before.st_size
        while remaining:
            chunk = os.read(fd, min(remaining, 128 * 1024))
            if not chunk:
                raise CamProtocolError(f"{name} shortened while read")
            chunks.append(chunk)
            remaining -= len(chunk)
        if os.read(fd, 1):
            raise CamProtocolError(f"{name} grew while read")
        after = os.fstat(fd)
        before_id = (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_nlink,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        after_id = (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_nlink,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )
        if before_id != after_id:
            raise CamProtocolError(f"{name} changed while validated")
        return b"".join(chunks)
    finally:
        os.close(fd)


def validate_staged_outputs(
    candidate_dirfd: int,
    progress_dirfd: int,
    *,
    expected_uid: int,
    manifest: CamRequestManifestV1 | None = None,
) -> StageValidation:
    """Validate exact final names and bytes using retained dirfds only."""
    candidate_names = _bounded_entries(candidate_dirfd, "candidate.v1")
    progress_names = _bounded_entries(progress_dirfd, "progress.v1")
    if candidate_names != ("candidate.v1",):
        raise CamProtocolError("candidate.v1 is absent")
    candidate = _read_stable_regular(
        candidate_dirfd,
        "candidate.v1",
        maximum=CAM_CANDIDATE_MAX_BYTES,
        expected_uid=expected_uid,
        required=True,
    )
    assert candidate is not None
    candidate_value = _parse_canonical(
        candidate,
        maximum=CAM_CANDIDATE_MAX_BYTES,
        label="candidate.v1",
    )
    if not isinstance(candidate_value, dict):
        raise CamProtocolError("candidate.v1 must be an object")
    if manifest is not None:
        expected_fields = frozenset(
            {
                "capture_digest",
                "generation",
                "input_refs",
                "manifest_sha256",
                "ordered_census",
                "request_id",
                "rows",
                "version",
            }
        )
        _exact_keys(candidate_value, expected_fields, "candidate.v1")
        expected_refs = [
            {
                "logical_name": ref.logical_name,
                "sha256": ref.sha256,
                "size": ref.size,
            }
            for ref in manifest.input_refs
        ]
        if (
            candidate_value["version"] != 1
            or candidate_value["manifest_sha256"] != manifest.sha256
            or candidate_value["request_id"] != manifest.request_id
            or candidate_value["generation"] != manifest.generation
            or candidate_value["ordered_census"] != list(manifest.ordered_census)
            or candidate_value["capture_digest"] != manifest.capture_digest
            or candidate_value["input_refs"] != expected_refs
            or not isinstance(candidate_value["rows"], list)
        ):
            raise CamProtocolError("candidate.v1 identity binding mismatch")
    progress = b""
    if progress_names:
        loaded = _read_stable_regular(
            progress_dirfd,
            "progress.v1",
            maximum=CAM_PROGRESS_MAX_BYTES,
            expected_uid=expected_uid,
            required=True,
        )
        assert loaded is not None
        progress = loaded
    frames = parse_progress(progress)
    return StageValidation(
        candidate_length=len(candidate),
        candidate_sha256=hashlib.sha256(candidate).hexdigest(),
        progress_length=len(progress),
        progress_sha256=hashlib.sha256(progress).hexdigest(),
        progress_frames=len(frames),
        progress_events=frames,
    )


def sealed_manifest_fd(raw: bytes) -> int:
    """Create a read-only-by-seal manifest transport fd."""
    parse_manifest(raw)
    flags = getattr(os, "MFD_CLOEXEC", 0x0001) | getattr(os, "MFD_ALLOW_SEALING", 0x0002)
    if hasattr(os, "memfd_create"):
        fd = os.memfd_create("cam-manifest-v1", flags)
    else:
        if os.uname().machine != "x86_64":
            raise CamUnavailableError("memfd_create syscall is unbound on this architecture")
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        fd = int(libc.syscall(319, b"cam-manifest-v1", flags))
        if fd < 0:
            raise CamUnavailableError(f"memfd_create unavailable (errno {ctypes.get_errno()})")
    try:
        os.write(fd, raw)
        os.lseek(fd, 0, os.SEEK_SET)
        seals = _REQUIRED_MANIFEST_SEALS
        fcntl.fcntl(fd, _F_ADD_SEALS, seals)
        if fcntl.fcntl(fd, _F_GET_SEALS) != seals:
            raise CamUnavailableError("manifest seals were not retained")
        return fd
    except BaseException:
        os.close(fd)
        raise


def fixed_bootstrap_rlimits() -> Mapping[int, tuple[int, int]]:
    """Return the exact bootstrap-applied resource limits for profile checking."""
    r = CAM_RESOURCE_V1
    return {
        resource.RLIMIT_AS: (r.address_space_bytes, r.address_space_bytes),
        resource.RLIMIT_DATA: (r.address_space_bytes, r.address_space_bytes),
        resource.RLIMIT_NPROC: (r.nproc, r.nproc),
        resource.RLIMIT_NOFILE: (r.nofile, r.nofile),
        resource.RLIMIT_CORE: (0, 0),
        resource.RLIMIT_CPU: (r.cpu_soft_seconds, r.cpu_hard_seconds),
    }


@dataclass(frozen=True)
class FileIdentity:
    """Content/stat identity used by qualification and per-launch checks."""

    path: str
    realpath: str
    device: int
    inode: int
    mode: int
    size: int
    mtime_ns: int
    sha256: str
    provenance: str


@dataclass(frozen=True)
class CamInputSourceV1:
    logical_name: str
    host_path: Path


@dataclass(frozen=True)
class CamProfileV1:
    """Exact inactive secure-Linux profile; no project-derived overrides.

    ``input_sources`` are per-request sealed exports and deliberately do not
    participate in the version/profile qualification key.  Optional
    ``qualification_sources`` are immutable synthetic probe exports and do.
    ``python_closure_root`` names the product interpreter's complete readonly
    distribution when it is not supplied by the qualified system `/usr` tree.
    """

    bwrap_path: Path
    python_path: Path
    bootstrap_path: Path
    runtime_path: Path
    input_sources: tuple[CamInputSourceV1, ...]
    bwrap_provenance: str
    python_provenance: str
    kernel_provenance: str
    python_closure_root: Path | None = None
    qualification_sources: tuple[CamInputSourceV1, ...] = ()
    qualification_cases: tuple[tuple[CamInputSourceV1, ...], ...] = ()

    def __post_init__(self) -> None:
        for sources in (self.input_sources, self.qualification_sources, *self.qualification_cases):
            logical = [item.logical_name for item in sources]
            if len(logical) != len(set(logical)) or any(
                _LOGICAL_RE.fullmatch(item) is None for item in logical
            ):
                raise ValueError("profile input logical names are invalid or duplicated")
        if not self.bwrap_provenance or not self.python_provenance or not self.kernel_provenance:
            raise ValueError("qualification provenance strings are mandatory")


@dataclass(frozen=True)
class CamQualificationKey:
    digest: str
    record: Mapping[str, object]


CAM_MANDATORY_QUALIFICATION_PROBES: Final = (
    "normal-release-cleanup",
    "active-worker-resource-trace",
    "active-diagnostic-output-limit",
    "ready-eof-no-work",
    "duplicate-release-rejected",
    "launcher-death-L-first",
    "pid1-death-I-first",
    "queued-stale-ready-sender",
    "cancel-before-ready",
    "cancel-ready-before-release",
    "cancel-running-ordinary-wait",
    "deadline-running",
    "active-parent-death",
    "cpu-soft-hard",
)


@dataclass(frozen=True)
class CamQualificationReceiptV1:
    qualification_key_digest: str
    profile_digest: str
    protocol_digest: str
    passed: bool
    events: tuple[Mapping[str, object], ...]
    rescue_used: bool
    producer_pid: int = 0
    receipt_nonce: str = ""


_qualification_process = os.getpid()
_QUALIFICATION_RECEIPTS: dict[str, CamQualificationReceiptV1] = {}


def _qualification_authorized(receipt: CamQualificationReceiptV1) -> bool:
    global _qualification_process
    current = os.getpid()
    if current != _qualification_process:
        _QUALIFICATION_RECEIPTS.clear()
        _qualification_process = current
        return False
    probe_ids = tuple(item.get("probe") for item in receipt.events)
    return (
        receipt.passed
        and not receipt.rescue_used
        and receipt.producer_pid == current
        and bool(receipt.receipt_nonce)
        and probe_ids == CAM_MANDATORY_QUALIFICATION_PROBES
        and all(item.get("oracle_passed") is True and "raw" in item for item in receipt.events)
        and _QUALIFICATION_RECEIPTS.get(receipt.qualification_key_digest) is receipt
    )


@dataclass(frozen=True)
class CamLaunchReceiptV1:
    """Private immutable actual-job receipt; never a ProgramStatus field."""

    manifest_digest: str
    profile_digest: str
    qualification_key_digest: str
    qualification: Mapping[str, object]
    control_receiver: Mapping[str, object]
    launcher: Mapping[str, object]
    pid1: Mapping[str, object] | None
    ready_sender: Mapping[str, object] | None
    release_monotonic_ns: int | None
    events: tuple[Mapping[str, object], ...]
    launcher_wait_status: int | None
    pid1_terminal_ns: int | None
    diagnostics: Mapping[str, object]
    stage: Mapping[str, object] | None
    cleanup_confirmed: bool
    cleanup_classification: str
    runtime_status: Mapping[str, object]
    descriptor_disposition: Mapping[str, object]
    rescue_used: bool

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(asdict(self))


_POLICY_PATHS: Final = (
    "/proc/sys/user/max_user_namespaces",
    "/proc/sys/kernel/unprivileged_userns_clone",
    "/proc/sys/kernel/apparmor_restrict_unprivileged_userns",
    "/sys/kernel/security/lsm",
)


def _file_identity(path: Path, provenance: str) -> FileIdentity:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except OSError as exc:
        raise CamUnavailableError(
            f"required executable/closure path is unreadable: {path}"
        ) from exc
    try:
        before = os.fstat(fd)
        _, digest = _hash_fd(fd)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    before_key = (
        before.st_dev,
        before.st_ino,
        before.st_mode,
        before.st_size,
        before.st_mtime_ns,
    )
    after_key = (
        after.st_dev,
        after.st_ino,
        after.st_mode,
        after.st_size,
        after.st_mtime_ns,
    )
    if before_key != after_key or not stat.S_ISREG(before.st_mode):
        raise CamUnavailableError(f"required path changed or is not regular: {path}")
    return FileIdentity(
        path=str(path),
        realpath=str(path.resolve(strict=True)),
        device=before.st_dev,
        inode=before.st_ino,
        mode=stat.S_IMODE(before.st_mode),
        size=before.st_size,
        mtime_ns=before.st_mtime_ns,
        sha256=digest,
        provenance=provenance,
    )


def _tree_identity(root: Path) -> Mapping[str, object]:
    """Hash an audited readonly interpreter closure without writing caches."""
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise CamUnavailableError("python closure root is not a directory")
    hasher = hashlib.sha256()
    entries = 0
    total = 0
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        info = path.lstat()
        mode = stat.S_IFMT(info.st_mode) | stat.S_IMODE(info.st_mode)
        hasher.update(relative.encode("utf-8") + b"\0" + str(mode).encode("ascii") + b"\0")
        entries += 1
        if stat.S_ISLNK(info.st_mode):
            hasher.update(os.readlink(path).encode("utf-8") + b"\0")
        elif stat.S_ISREG(info.st_mode):
            identity = _file_identity(path, "python-closure")
            hasher.update(identity.sha256.encode("ascii") + b"\0")
            total += identity.size
        elif not stat.S_ISDIR(info.st_mode):
            raise CamUnavailableError(f"unsupported interpreter closure entry: {relative}")
    return {
        "root": str(root),
        "entries": entries,
        "regular_bytes": total,
        "sha256": hasher.hexdigest(),
    }


def _package_record(package: str) -> Mapping[str, object]:
    matches: list[Path] = []
    for candidate in Path("/var/lib/pacman/local").glob(f"{package}-*/desc"):
        try:
            fields = candidate.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise CamUnavailableError(f"package provenance is unreadable: {package}") from exc
        if any(
            fields[index] == "%NAME%" and fields[index + 1] == package
            for index in range(len(fields) - 1)
        ):
            matches.append(candidate)
    if len(matches) != 1:
        raise CamUnavailableError(f"package provenance is unavailable or ambiguous: {package}")
    identity = _file_identity(matches[0], f"pacman:{package}")
    return asdict(identity)


def _kernel_image_identity(release: str, provenance: str) -> FileIdentity:
    candidates = (
        Path(f"/usr/lib/modules/{release}/vmlinuz"),
        Path("/boot/vmlinuz-linux"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return _file_identity(candidate, provenance)
    raise CamUnavailableError("kernel image is not readable for qualification")


def _read_required_policy(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "absent"
    except OSError as exc:
        raise CamUnavailableError(f"required policy value is unreadable: {path}") from exc


def _profile_record(profile: CamProfileV1) -> dict[str, object]:
    """Canonical argv/mount/session/seccomp schema, excluding mutable identity."""
    return {
        "bootstrap_mount": "/runtime/cam_bootstrap.py",
        "clear_environment": {
            "HOME": "/tmp",
            "LANG": "C.UTF-8",
            "PATH": "/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": "/tmp",
        },
        "qualification_inputs": [item.logical_name for item in profile.qualification_sources],
        "qualification_cases": [
            [item.logical_name for item in case] for case in profile.qualification_cases
        ],
        "python_closure_mount": (
            "/runtime/python-root" if profile.python_closure_root is not None else "/usr"
        ),
        "mount_schema": {
            "candidate": "tmpfs:size=50331648,nr_inodes=8,mode=0700,nosuid,nodev,noexec",
            "progress": "tmpfs:size=8388608,nr_inodes=4,mode=0700,nosuid,nodev,noexec",
            "scratch": "tmpfs:size=2147483648,nr_inodes=16384,mode=0700,nosuid,nodev,noexec",
            "root": "readonly",
        },
        "namespaces": ["user", "ipc", "uts", "net", "pid", "mount"],
        "new_session": True,
        "pre_ready_mount_capability": "CAP_SYS_ADMIN-in-private-userns-then-drop",
        "no_new_privileges": True,
        "resource_profile": CAM_RESOURCE_V1.name,
        "seccomp": "cam-bootstrap-deny-v2-clone3-ENOSYS-other-EPERM",
        "version": 1,
    }


def profile_digest(profile: CamProfileV1) -> str:
    return hashlib.sha256(canonical_json_bytes(_profile_record(profile))).hexdigest()


def protocol_digest() -> str:
    record = {
        "control_max": CAM_CONTROL_MAX_BYTES,
        "manifest_max": CAM_MANIFEST_MAX_BYTES,
        "progress_frame_max": CAM_PROGRESS_FRAME_MAX_BYTES,
        "ready": "CAM1 READY\\n+canonical-json+ucred+kernel-pidfd+two-dirfds",
        "release": "CAM1 RELEASE\\0+nonce32",
        "status_line_max": CAM_STATUS_LINE_MAX_BYTES,
        "status_max": CAM_STATUS_MAX_BYTES,
        "version": 1,
    }
    return hashlib.sha256(canonical_json_bytes(record)).hexdigest()


def collect_qualification_key(profile: CamProfileV1) -> CamQualificationKey:
    """Read every approved observable; unreadable prerequisites fail closed."""
    if sys.platform != "linux":
        raise CamUnavailableError("CAM secure profile is Linux-only")
    release = os.uname().release
    files = {
        "bwrap": asdict(_file_identity(profile.bwrap_path, profile.bwrap_provenance)),
        "python": asdict(_file_identity(profile.python_path, profile.python_provenance)),
        "bootstrap": asdict(_file_identity(profile.bootstrap_path, "stage-r-closure")),
        "runtime": asdict(_file_identity(profile.runtime_path, "stage-r-closure")),
        "kernel_image": asdict(_kernel_image_identity(release, profile.kernel_provenance)),
    }
    native_paths = (
        Path("/usr/lib/libseccomp.so.2"),
        Path("/usr/lib/libcap.so.2"),
        Path("/usr/lib/libgcc_s.so.1"),
        Path("/usr/lib/libc.so.6"),
        Path("/usr/lib/libpthread.so.0"),
        Path("/usr/lib/libdl.so.2"),
        Path("/usr/lib/libutil.so.1"),
        Path("/usr/lib/librt.so.1"),
        Path("/usr/lib/libm.so.6"),
        Path("/usr/lib64/ld-linux-x86-64.so.2"),
    )
    files["native_closure"] = {
        str(path): asdict(_file_identity(path, "qualified-native-closure")) for path in native_paths
    }
    qualification_input_identities = {
        item.logical_name: asdict(_file_identity(item.host_path, "qualification-fixture"))
        for item in sorted(profile.qualification_sources, key=lambda item: item.logical_name)
    }
    qualification_case_identities = [
        {
            item.logical_name: asdict(_file_identity(item.host_path, "qualification-fixture"))
            for item in sorted(case, key=lambda item: item.logical_name)
        }
        for case in profile.qualification_cases
    ]
    python_closure = (
        _tree_identity(profile.python_closure_root)
        if profile.python_closure_root is not None
        else {"root": "/usr", "provenance": profile.python_provenance}
    )
    record: dict[str, object] = {
        "boot_id": _read_required_policy("/proc/sys/kernel/random/boot_id"),
        "effective_gid": os.getegid(),
        "effective_uid": os.geteuid(),
        "files": files,
        "groups": sorted(os.getgroups()),
        "qualification_case_identities": qualification_case_identities,
        "qualification_input_identities": qualification_input_identities,
        "python_closure": python_closure,
        "kernel_release": release,
        "packages": {
            package: _package_record(package)
            for package in ("bubblewrap", "gcc-libs", "glibc", "libcap", "libseccomp", "linux")
        },
        "policies": {path: _read_required_policy(path) for path in _POLICY_PATHS},
        "profile": _profile_record(profile),
        "profile_digest": profile_digest(profile),
        "protocol_digest": protocol_digest(),
        "resource_profile": asdict(CAM_RESOURCE_V1),
    }
    return CamQualificationKey(digest=qualification_key_digest(record), record=record)


def build_cam_bwrap_argv(
    profile: CamProfileV1,
    manifest: CamRequestManifestV1,
    *,
    executable_fd: int,
    status_fd: int,
    control_fd: int,
    manifest_fd: int,
    nonce: bytes,
    input_fds: Mapping[str, int] | None = None,
    closure_fds: Mapping[str, int] | None = None,
) -> tuple[str, ...]:
    """Build the fixed CAM-only bwrap profile; paths are already identity-bound."""
    source_by_name = {item.logical_name: item.host_path for item in profile.input_sources}
    if set(source_by_name) != {ref.logical_name for ref in manifest.input_refs}:
        raise CamProtocolError("profile input set differs from manifest")
    argv: list[str] = [
        f"/proc/self/fd/{executable_fd}",
        "--die-with-parent",
        "--unshare-user",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-net",
        "--unshare-pid",
        "--uid",
        "0",
        "--gid",
        "0",
        "--new-session",
        "--cap-add",
        "CAP_SYS_ADMIN",
        "--cap-add",
        "CAP_SETPCAP",
        "--clearenv",
    ]
    for key, value in _profile_record(profile)["clear_environment"].items():  # type: ignore[union-attr]
        argv += ["--setenv", str(key), str(value)]
    argv += [
        "--tmpfs",
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--dir",
        "/usr",
        "--ro-bind",
        "/usr",
        "/usr",
    ]
    for entry in ("/lib", "/lib64", "/bin", "/sbin"):
        if os.path.islink(entry):
            argv += ["--symlink", os.readlink(entry), entry]
        elif os.path.isdir(entry):
            argv += ["--ro-bind", entry, entry]
    argv += [
        "--dir",
        "/runtime",
        "--ro-bind",
        (
            f"/proc/self/fd/{closure_fds['bootstrap']}"
            if closure_fds is not None
            else str(profile.bootstrap_path)
        ),
        "/runtime/cam_bootstrap.py",
        "--ro-bind",
        (
            f"/proc/self/fd/{closure_fds['runtime']}"
            if closure_fds is not None
            else str(profile.runtime_path)
        ),
        "/runtime/cam_runtime.py",
    ]
    if profile.python_closure_root is not None:
        argv += [
            "--dir",
            "/runtime/python-root",
            "--ro-bind",
            (
                f"/proc/self/fd/{closure_fds['python_root']}"
                if closure_fds is not None
                else str(profile.python_closure_root)
            ),
            "/runtime/python-root",
        ]
        relative_python = profile.python_path.resolve(strict=True).relative_to(
            profile.python_closure_root.resolve(strict=True)
        )
        sandbox_python = f"/runtime/python-root/{relative_python.as_posix()}"
    else:
        argv += ["--ro-bind", str(profile.python_path), "/runtime/python"]
        sandbox_python = "/runtime/python"
    argv += ["--dir", "/inputs"]
    for ref in manifest.input_refs:
        source = (
            f"/proc/self/fd/{input_fds[ref.logical_name]}"
            if input_fds is not None
            else str(source_by_name[ref.logical_name])
        )
        argv += ["--ro-bind", source, ref.readonly_mount]
    argv += [
        "--dir",
        "/stage",
        "--dir",
        "/stage/candidate",
        "--dir",
        "/stage/progress",
        "--dir",
        "/scratch",
        "--dir",
        "/tmp",
        "--dir",
        "/run",
        "--remount-ro",
        "/",
        "--json-status-fd",
        str(status_fd),
        "--",
        sandbox_python,
        "-S",
        "-B",
        "/runtime/cam_bootstrap.py",
        str(control_fd),
        str(manifest_fd),
        manifest.profile_digest,
        _file_identity(profile.bootstrap_path, "stage-r-closure").sha256,
        nonce.hex(),
    ]
    return tuple(argv)


def _fd_identity_key(fd: int) -> tuple[int, int, int, int, int, str]:
    before = os.fstat(fd)
    _, digest = _hash_fd(fd)
    after = os.fstat(fd)
    first = (
        before.st_dev,
        before.st_ino,
        stat.S_IMODE(before.st_mode),
        before.st_size,
        before.st_mtime_ns,
        digest,
    )
    second = (
        after.st_dev,
        after.st_ino,
        stat.S_IMODE(after.st_mode),
        after.st_size,
        after.st_mtime_ns,
        digest,
    )
    if first != second:
        raise CamUnavailableError("pre-opened launcher fd changed during final revalidation")
    return first


def _identity_key(identity: FileIdentity) -> tuple[int, int, int, int, int, str]:
    return (
        identity.device,
        identity.inode,
        identity.mode,
        identity.size,
        identity.mtime_ns,
        identity.sha256,
    )


def _private_namespaces(identity: ProcIdentity) -> None:
    host: dict[str, tuple[int, int]] = {}
    for name in ("pid", "user", "net", "mnt", "ipc", "uts"):
        fd = os.open(f"/proc/self/ns/{name}", os.O_PATH | os.O_CLOEXEC)
        try:
            item = os.fstat(fd)
            host[name] = (item.st_dev, item.st_ino)
        finally:
            os.close(fd)
    if any(identity.namespaces[name] == host[name] for name in host):
        raise CamProtocolError("sandbox namespace is not private")


def _proc_security(pid: int) -> Mapping[str, str]:
    fields: dict[str, str] = {}
    for line in Path(f"/proc/{pid}/status").read_text(encoding="ascii").splitlines():
        key, separator, value = line.partition(":")
        if separator and key in {
            "CapInh",
            "CapPrm",
            "CapEff",
            "CapBnd",
            "CapAmb",
            "NoNewPrivs",
            "Seccomp",
        }:
            fields[key] = value.strip()
    return fields


def _verify_mount_profile(
    pid: int,
    ready: ReadyMessageV1,
    manifest: CamRequestManifestV1,
    input_bindings: Mapping[str, tuple[int, int, int, str]],
) -> None:
    records: dict[str, tuple[set[str], str, set[str], tuple[int, int], int]] = {}
    try:
        lines = Path(f"/proc/{pid}/mountinfo").read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise CamProtocolError("final mountinfo is unreadable") from exc
    for line in lines:
        left, separator, right = line.partition(" - ")
        if not separator:
            raise CamProtocolError("malformed final mountinfo")
        fields = left.split()
        tail = right.split()
        if len(fields) < 6 or len(tail) < 3:
            raise CamProtocolError("short final mountinfo record")
        mountpoint = fields[4].replace("\\040", " ")
        try:
            major, minor = (int(item) for item in fields[2].split(":"))
        except ValueError as exc:
            raise CamProtocolError("invalid mount device identity") from exc
        records[mountpoint] = (
            set(fields[5].split(",")),
            tail[0],
            set(tail[2].split(",")),
            (major, minor),
            int(fields[0]),
        )
    root = records.get("/")
    if root is None or "ro" not in root[0]:
        raise CamProtocolError("sandbox root is not read-only")
    declared = {
        "/",
        "/proc",
        "/dev",
        "/dev/pts",
        "/dev/shm",
        "/dev/null",
        "/dev/zero",
        "/dev/full",
        "/dev/random",
        "/dev/urandom",
        "/dev/tty",
        "/usr",
        "/runtime/cam_bootstrap.py",
        "/runtime/cam_runtime.py",
        "/stage/candidate",
        "/stage/progress",
        "/scratch",
        "/tmp",
        "/run",
    }
    # Exactly one interpreter closure spelling is present in the fixed argv.
    declared.add("/runtime/python-root" if "/runtime/python-root" in records else "/runtime/python")
    declared.update(ref.readonly_mount for ref in manifest.input_refs)
    unknown = set(records) - declared
    if unknown:
        raise CamProtocolError(f"undeclared final mounts: {sorted(unknown)!r}")
    for mountpoint, record in records.items():
        writable = "rw" in record[0]
        if writable and mountpoint not in {
            "/dev/pts",
            "/dev/null",
            "/dev/zero",
            "/dev/full",
            "/dev/random",
            "/dev/urandom",
            "/dev/tty",
            "/stage/candidate",
            "/stage/progress",
            "/scratch",
            "/tmp",
            "/run",
            "/dev/shm",
        }:
            raise CamProtocolError(f"writable path is outside bounded mounts: {mountpoint}")
    for mountpoint, record in records.items():
        if mountpoint.startswith("/inputs/") and "ro" not in record[0]:
            raise CamProtocolError(f"input mount is not read-only: {mountpoint}")
    for ref in manifest.input_refs:
        mounted_fd = os.open(
            f"/proc/{pid}/root{ref.readonly_mount}", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
        )
        try:
            mounted_stat = os.fstat(mounted_fd)
            mounted_size, mounted_hash = _hash_fd(mounted_fd)
        finally:
            os.close(mounted_fd)
        if (
            input_bindings.get(ref.logical_name)
            != (mounted_stat.st_dev, mounted_stat.st_ino, mounted_size, mounted_hash)
            or mounted_size != ref.size
            or mounted_hash != ref.sha256
        ):
            raise CamProtocolError(f"readonly input mount identity differs: {ref.logical_name}")
    required_tmpfs = {
        "/stage/candidate": (CAM_RESOURCE_V1.candidate_bytes, CAM_RESOURCE_V1.candidate_inodes),
        "/stage/progress": (CAM_RESOURCE_V1.progress_bytes, CAM_RESOURCE_V1.progress_inodes),
        "/scratch": (CAM_RESOURCE_V1.scratch_bytes, CAM_RESOURCE_V1.scratch_inodes),
    }
    for mountpoint, (size, inodes) in required_tmpfs.items():
        record = records.get(mountpoint)
        if record is None or record[1] != "tmpfs":
            raise CamProtocolError(f"required tmpfs mount absent: {mountpoint}")
        options, _, super_options, _device, _mount_id = record
        combined = options | super_options
        if not {"rw", "nosuid", "nodev", "noexec"}.issubset(combined):
            raise CamProtocolError(f"tmpfs flags mismatch: {mountpoint}")
        if f"size={size // 1024}k" not in combined or f"nr_inodes={inodes}" not in combined:
            raise CamProtocolError(f"tmpfs numerical profile mismatch: {mountpoint}")
    scratch_record = records["/scratch"]
    for mountpoint in ("/tmp", "/run", "/dev/shm"):
        record = records.get(mountpoint)
        if (
            record is None
            or not {"rw", "nosuid", "nodev", "noexec"}.issubset(record[0] | record[2])
            or record[3] != scratch_record[3]
        ):
            raise CamProtocolError(f"scratch bind profile mismatch: {mountpoint}")
    dev = records.get("/dev")
    if dev is None or "ro" not in dev[0]:
        raise CamProtocolError("/dev does not forbid regular-file creation")
    for fd, size, inodes in (
        (ready.candidate_dirfd, CAM_RESOURCE_V1.candidate_bytes, CAM_RESOURCE_V1.candidate_inodes),
        (ready.progress_dirfd, CAM_RESOURCE_V1.progress_bytes, CAM_RESOURCE_V1.progress_inodes),
    ):
        counters = os.fstatvfs(fd)
        mountpoint = (
            "/stage/candidate" if size == CAM_RESOURCE_V1.candidate_bytes else "/stage/progress"
        )
        fd_stat = os.fstat(fd)
        device = (os.major(fd_stat.st_dev), os.minor(fd_stat.st_dev))
        remote = os.stat(f"/proc/{pid}/root{mountpoint}")
        fdinfo = Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="ascii")
        mount_id = int(
            next(
                line.split(":", 1)[1] for line in fdinfo.splitlines() if line.startswith("mnt_id:")
            )
        )
        if (
            records[mountpoint][3] != device
            or records[mountpoint][4] != mount_id
            or (fd_stat.st_dev, fd_stat.st_ino) != (remote.st_dev, remote.st_ino)
            or not stat.S_ISDIR(fd_stat.st_mode)
            or stat.S_IMODE(fd_stat.st_mode) != 0o700
            or fd_stat.st_uid != os.geteuid()
            or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_PATH == 0
        ):
            raise CamProtocolError("exported stage dirfd is not the declared mount root")
        if counters.f_blocks * counters.f_frsize != size or counters.f_files != inodes:
            raise CamProtocolError("exported stage dirfd counters differ from profile")
    scratch_stat = os.stat(f"/proc/{pid}/root/scratch")
    scratch_counters = os.statvfs(f"/proc/{pid}/root/scratch")
    if (
        not stat.S_ISDIR(scratch_stat.st_mode)
        or stat.S_IMODE(scratch_stat.st_mode) != 0o700
        or scratch_stat.st_uid != os.geteuid()
        or scratch_counters.f_blocks * scratch_counters.f_frsize != CAM_RESOURCE_V1.scratch_bytes
        or scratch_counters.f_files != CAM_RESOURCE_V1.scratch_inodes
    ):
        raise CamProtocolError("scratch root identity or counters differ from profile")


def _verify_final_profile(
    sender: ProcIdentity,
    pid1: ProcIdentity,
    ready: ReadyMessageV1,
    manifest: CamRequestManifestV1,
    input_bindings: Mapping[str, tuple[int, int, int, str]],
) -> None:
    if sender.namespaces != pid1.namespaces:
        raise CamProtocolError("READY sender and PID1 namespaces differ")
    _private_namespaces(sender)
    if (
        sender.tty_nr != 0
        or pid1.tty_nr != 0
        or pid1.session != pid1.pid
        or sender.session != sender.pid
        or sender.ppid != pid1.pid
    ):
        raise CamProtocolError("READY sender session/tty profile mismatch")
    security = _proc_security(sender.pid)
    for name in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        if int(security.get(name, "-1"), 16) != 0:
            raise CamProtocolError("READY sender retained capabilities")
    if security.get("NoNewPrivs") != "1" or security.get("Seccomp") != "2":
        raise CamProtocolError("READY sender security state mismatch")
    _verify_mount_profile(sender.pid, ready, manifest, input_bindings)
    limits = Path(f"/proc/{sender.pid}/limits").read_text(encoding="ascii")
    required_fragments = (
        "Max cpu time              300                  301",
        "Max data size             6442450944           6442450944",
        "Max address space         6442450944           6442450944",
        "Max processes             4096                 4096",
        "Max open files            256                  256",
        "Max core file size        0                    0",
    )
    if any(fragment not in limits for fragment in required_fragments):
        raise CamProtocolError("READY sender resource limits mismatch")


def _same_message_identity_live(
    *observations: ProcIdentity,
    handle_terminal: bool,
    info_stable: bool = True,
) -> bool:
    """Reject a terminal original handle even if replacement attributes match."""
    return (
        not handle_terminal
        and info_stable
        and bool(observations)
        and all(item == observations[0] for item in observations[1:])
    )


def _wait_ready_queued(
    control: socket.socket,
    deadline_ns: int,
    terminal_event: threading.Event | None = None,
) -> None:
    """Wait for READY without consuming identity, interruptible by cancellation."""
    poller = select.poll()
    poller.register(control.fileno(), select.POLLIN | select.POLLHUP | select.POLLERR)
    while time.monotonic_ns() < deadline_ns:
        if terminal_event is not None and terminal_event.is_set():
            raise CamRuntimeError("cam_cancelled", "terminal cause accepted before READY")
        timeout_ms = max(1, min(50, (deadline_ns - time.monotonic_ns()) // 1_000_000))
        events = poller.poll(timeout_ms)
        if not events:
            continue
        mask = events[0][1]
        if mask & select.POLLIN:
            if control.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT):
                return
            raise CamProtocolError("control EOF before READY was queued")
        raise CamProtocolError("control closed before READY was queued")
    raise CamRuntimeError("cam_sim_timeout", "deadline before queued READY")


def _read_status_available(fd: int, initial: bytes) -> tuple[bytes, bool]:
    data = bytearray(initial)
    eof = False
    while True:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            break
        if not chunk:
            eof = True
            break
        data.extend(chunk)
        if len(data) > CAM_STATUS_MAX_BYTES:
            raise CamProtocolError("runtime status stream exceeds 64 KiB")
    return bytes(data), eof


def _validate_status_prefix(raw: bytes, expected_child_pid: int) -> None:
    last_newline = raw.rfind(b"\n")
    if last_newline < 0:
        return
    child_pid, _ = parse_runtime_status(raw[: last_newline + 1])
    if child_pid != expected_child_pid:
        raise CamProtocolError("runtime child-pid changed in status suffix")


def _reject_duplicate_ready(control: socket.socket) -> None:
    events = select.poll()
    events.register(control.fileno(), select.POLLIN | select.POLLERR | select.POLLHUP)
    if not events.poll(0):
        return
    try:
        queued = control.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
    except BlockingIOError:
        return
    if queued:
        raise CamProtocolError("duplicate READY or unexpected control packet")
    raise CamProtocolError("control EOF before RELEASE")


def _read_child_status(
    fd: int,
    deadline_ns: int,
    terminal_event: threading.Event | None = None,
) -> tuple[int, bytes]:
    os.set_blocking(fd, False)
    poller = select.poll()
    poller.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
    data = bytearray()
    while time.monotonic_ns() < deadline_ns:
        if terminal_event is not None and terminal_event.is_set():
            raise CamRuntimeError("cam_cancelled", "terminal cause accepted before status")
        timeout_ms = max(1, min(50, (deadline_ns - time.monotonic_ns()) // 1_000_000))
        if not poller.poll(timeout_ms):
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            raise CamProtocolError("runtime status EOF before child-pid")
        data.extend(chunk)
        if len(data) > CAM_STATUS_MAX_BYTES:
            raise CamProtocolError("runtime status stream exceeds 64 KiB")
        lines = bytes(data).splitlines(keepends=True)
        complete = b"".join(line for line in lines if line.endswith(b"\n"))
        if complete:
            try:
                child_pid, _ = parse_runtime_status(complete)
            except CamProtocolError as exc:
                if "contains no child-pid" not in str(exc):
                    raise
            else:
                return child_pid, bytes(data)
    raise CamRuntimeError("cam_sim_timeout", "deadline before child-pid status")


@dataclass
class CamLaunch:
    """One inactive CAM launch retaining every exact ownership handle."""

    profile: CamProfileV1
    manifest: CamRequestManifestV1
    qualification: CamQualificationReceiptV1
    process: subprocess.Popen[bytes]
    exact_child: ExactChildWait
    control: socket.socket
    status_fd: int
    launcher_fd: int
    launcher_identity: FileIdentity
    nonce: bytes
    launcher_binding: ProcIdentity | None
    input_bindings: Mapping[str, tuple[int, int, int, str]]
    pid1_pidfd: int | None = None
    pid1_identity: ProcIdentity | None = None
    ready: ReadyMessageV1 | None = None
    release_monotonic_ns: int | None = None
    _events: list[Mapping[str, object]] = field(default_factory=list)
    _status_bytes: bytes = b""
    _status_eof: bool = False
    _diagnostic_data: dict[str, bytearray] = field(
        default_factory=lambda: {"stdout": bytearray(), "stderr": bytearray()}
    )
    _diagnostic_overflow: bool = False
    _closed: bool = False
    _rejection_summary: Mapping[str, object] | None = None
    _ready_preterminal: Mapping[str, object] | None = None
    _terminal_reason: str | None = None
    _preobserved_pid1_terminal_ns: int | None = None
    _terminal_event: threading.Event = field(default_factory=threading.Event)
    _ordinary_wait_active: threading.Event = field(default_factory=threading.Event)
    _stop_condition: threading.Condition = field(default_factory=threading.Condition)
    _release_in_progress: bool = False
    _stop_in_progress: bool = False
    _stop_receipt: CamLaunchReceiptV1 | None = None
    _stop_error: BaseException | None = None

    def _event(self, name: str, **fields: object) -> None:
        with self._stop_condition:
            self._events.append({"event": name, "monotonic_ns": time.monotonic_ns(), **fields})
            self._stop_condition.notify_all()

    def await_ready_and_release(
        self,
        *,
        _qualification_no_release: bool = False,
        _qualification_duplicate_release: bool = False,
        _qualification_fault_target: str | None = None,
        _qualification_wait_hook: Callable[[CamLaunch], None] | None = None,
        _qualification_ready_hook: Callable[[CamLaunch], None] | None = None,
        _qualification_profile_mutation: bool = False,
        _qualification_stale_ready_sender: bool = False,
    ) -> None:
        """Bind I and same-message R, revalidate, then send the sole RELEASE."""
        with self._stop_condition:
            if self.release_monotonic_ns is not None:
                raise RuntimeError("RELEASE already sent")
            if self._closed:
                raise RuntimeError("launch already disposed")
            if self._terminal_event.is_set():
                raise CamRuntimeError(
                    self._terminal_reason or "cam_cancelled",
                    "terminal cause accepted before READY wait",
                )
            self._release_in_progress = True
        try:
            if _qualification_wait_hook is not None:
                _qualification_wait_hook(self)
            child_pid, self._status_bytes = _read_child_status(
                self.status_fd,
                self.manifest.deadline_monotonic_ns,
                self._terminal_event,
            )
            # Bootstrap is namespace PID1 and finishes its final nested
            # user/mount setup before queuing READY.  Polling preserves the
            # packet; bind I only after that positive edge and receive R after.
            _wait_ready_queued(
                self.control,
                self.manifest.deadline_monotonic_ns,
                self._terminal_event,
            )
            self.pid1_pidfd, self.pid1_identity = bind_process(
                child_pid, require_namespace_pid1=True
            )
            if (
                self.pid1_identity.pid != child_pid
                or self.pid1_identity.nspid[0] != child_pid
                or self.pid1_identity.ppid != self.exact_child.pid
                or self.pid1_identity.executable
                != (
                    self.launcher_identity.device,
                    self.launcher_identity.inode,
                    self.launcher_identity.size,
                    self.launcher_identity.sha256,
                )
            ):
                raise CamProtocolError("PID1 topology or executable binding mismatch")
            self._event("pid1-bound", pid=child_pid)
            if _qualification_stale_ready_sender:
                assert self.pid1_pidfd is not None
                _default_pidfd_signal(self.pid1_pidfd, signal.SIGKILL)
                self._event("qualification-pid1-killed-after-ready-queued")
                stale_deadline = time.monotonic() + 2.0
                while not pidfd_terminal(self.pid1_pidfd) and time.monotonic() < stale_deadline:
                    select.select([self.pid1_pidfd], [], [], 0.01)
                if not pidfd_terminal(self.pid1_pidfd):
                    raise CamRuntimeError(
                        "cam_cleanup_unconfirmed", "queued READY sender did not terminate"
                    )
                self._preobserved_pid1_terminal_ns = time.monotonic_ns()
            remaining = self.manifest.deadline_monotonic_ns - time.monotonic_ns()
            if remaining <= 0:
                raise CamRuntimeError("cam_sim_timeout", "deadline before READY")
            self.control.settimeout(remaining / 1_000_000_000)
            ready = recv_ready(self.control)
            self.ready = ready
            if pidfd_terminal(ready.sender_pidfd):
                raise CamProtocolError("READY sender handle is already terminal")
            info = pidfd_get_info(ready.sender_pidfd)
            if (
                info.pid != info.tgid
                or info.pid != ready.credential_pid
                or info.ruid != ready.credential_uid
                or info.rgid != ready.credential_gid
                or info.pid == os.getpid()
            ):
                raise CamProtocolError("READY sender PIDFD_GET_INFO/credentials mismatch")
            first = read_proc_identity(info.pid)
            second = read_proc_identity(info.pid)
            if not _same_message_identity_live(
                first,
                second,
                handle_terminal=pidfd_terminal(ready.sender_pidfd),
            ):
                raise CamProtocolError("READY sender changed during A/B observations")
            assert self.pid1_identity is not None
            interpreter = _file_identity(self.profile.python_path, self.profile.python_provenance)
            interpreter_key = (
                interpreter.device,
                interpreter.inode,
                interpreter.size,
                interpreter.sha256,
            )
            # Approved S-11 correction: NSpid contains each process's PIDs,
            # never namespace IDs.  Bind each vector to its own host/local PID,
            # equal observer depth and exact shared namespace handles.
            if (
                len(first.nspid) != len(self.pid1_identity.nspid)
                or any(value <= 0 for value in (*first.nspid, *self.pid1_identity.nspid))
                or first.nspid[0] != info.pid
                or self.pid1_identity.nspid[0] != self.pid1_identity.pid
                or self.pid1_identity.nspid[-1] != 1
                or first.nspid[-1] != ready.body["sender_nspid"]
                or first.nspid[-1] == 1
                or first.pid == self.pid1_identity.pid
                or first.ppid != self.pid1_identity.pid
                or first.namespaces != self.pid1_identity.namespaces
                or first.executable != interpreter_key
            ):
                raise CamProtocolError("READY sender A/B identity mismatch")
            if (
                ready.body["request_manifest_sha256"] != self.manifest.sha256
                or ready.body["profile_digest"] != self.qualification.profile_digest
                or ready.body["bootstrap_digest"]
                != _file_identity(self.profile.bootstrap_path, "stage-r-closure").sha256
                or ready.credential_uid != os.geteuid()
                or ready.credential_gid != os.getegid()
            ):
                raise CamProtocolError("READY digest or mapped credential mismatch")
            for name, field_name in (
                ("pid", "pidns_inode"),
                ("user", "userns_inode"),
                ("net", "netns_inode"),
                ("mnt", "mntns_inode"),
            ):
                if first.namespaces[name][1] != ready.body[field_name]:
                    raise CamProtocolError("READY namespace field mismatch")
            third = read_proc_identity(info.pid)
            repeat_info = pidfd_get_info(ready.sender_pidfd)
            if not _same_message_identity_live(
                second,
                third,
                handle_terminal=pidfd_terminal(ready.sender_pidfd),
                info_stable=repeat_info == info,
            ):
                raise CamProtocolError("READY sender changed during final C observation")
            if _qualification_profile_mutation:
                third = replace(third, tty_nr=1)
            _verify_final_profile(
                third, self.pid1_identity, ready, self.manifest, self.input_bindings
            )
            self._status_bytes, self._status_eof = _read_status_available(
                self.status_fd, self._status_bytes
            )
            _validate_status_prefix(self._status_bytes, child_pid)
            if self._status_eof:
                raise CamProtocolError("runtime status reached EOF before RELEASE")
            _reject_duplicate_ready(self.control)
            self._ready_preterminal = {
                "credentials": {
                    "pid": ready.credential_pid,
                    "uid": ready.credential_uid,
                    "gid": ready.credential_gid,
                },
                "pidfd_get_info": asdict(info),
                "pidfd_provenance": "same-message-kernel-SCM_PIDFD",
                "observations": {"A": asdict(first), "B": asdict(second), "C": asdict(third)},
                "nonterminal_checks": 4,
                "nonce_hex": ready.body["nonce_hex"],
            }
            if pidfd_terminal(self.pid1_pidfd):
                raise CamProtocolError("PID1 terminal before RELEASE")
            if self.exact_child.pidfd is not None and pidfd_terminal(self.exact_child.pidfd):
                raise CamProtocolError("launcher terminal before RELEASE")
            current_key = collect_qualification_key(self.profile)
            current_launcher = _file_identity(
                self.profile.bwrap_path, self.profile.bwrap_provenance
            )
            if (
                current_key.digest != self.qualification.qualification_key_digest
                or _identity_key(current_launcher) != _identity_key(self.launcher_identity)
                or _fd_identity_key(self.launcher_fd) != _identity_key(self.launcher_identity)
                or self.manifest.qualification_key_digest != current_key.digest
                or self.manifest.profile_digest != self.qualification.profile_digest
                or self.manifest.protocol_digest != self.qualification.protocol_digest
            ):
                raise CamUnavailableError("per-launch qualification identity changed")
            if time.monotonic_ns() >= self.manifest.deadline_monotonic_ns:
                raise CamRuntimeError("cam_sim_timeout", "deadline at RELEASE gate")
            if _qualification_ready_hook is not None:
                _qualification_ready_hook(self)
                self._event("qualification-ready-hook-complete")
            if self._terminal_event.is_set():
                raise CamRuntimeError(
                    self._terminal_reason or "cam_cancelled",
                    "terminal cause accepted before RELEASE",
                )
            if _qualification_fault_target is not None:
                if _qualification_fault_target not in {"launcher", "pid1"}:
                    raise ValueError("unknown qualification fault target")
                target = (
                    self.exact_child.pidfd
                    if _qualification_fault_target == "launcher"
                    else self.pid1_pidfd
                )
                assert target is not None
                _default_pidfd_signal(target, signal.SIGKILL)
                self._event("qualification-fault", target=_qualification_fault_target)
                target_deadline = time.monotonic() + 1.0
                while not pidfd_terminal(target) and time.monotonic() < target_deadline:
                    select.select([target], [], [], 0.01)
                if not pidfd_terminal(target):
                    raise CamRuntimeError(
                        "cam_cleanup_unconfirmed", "qualification fault target stayed live"
                    )
                if _qualification_fault_target == "pid1":
                    self._preobserved_pid1_terminal_ns = time.monotonic_ns()
                    self._event(
                        "pid1-terminal-preobserved",
                        cleanup_confirmed_after_observation=False,
                    )
                other = (
                    self.pid1_pidfd
                    if _qualification_fault_target == "launcher"
                    else self.exact_child.pidfd
                )
                self._event(
                    "qualification-fault-target-terminal",
                    target=_qualification_fault_target,
                    other_terminal=(other is not None and pidfd_terminal(other)),
                )
                self._reject_and_dispose()
                return
            if _qualification_no_release:
                self._event("qualification-no-release")
                self._reject_and_dispose()
                return
            self.control.sendall(release_packet(ready.nonce))
            self.release_monotonic_ns = time.monotonic_ns()
            self._event("release-sent")
            if _qualification_duplicate_release:
                self.control.sendall(release_packet(ready.nonce))
                self._event("qualification-duplicate-release-sent")
            self.control.close()
        except BaseException as exc:
            self._event("release-forbidden")
            if self._terminal_event.is_set():
                self.stop_and_receipt()
            else:
                self._reject_and_dispose()
            excerpts = {
                name: bytes(data[:256]).decode("ascii", errors="replace")
                for name, data in self._diagnostic_data.items()
                if data
            }
            if excerpts:
                exc.add_note(f"bounded bootstrap diagnostics: {excerpts!r}")
            raise
        finally:
            with self._stop_condition:
                self._release_in_progress = False
                self._stop_condition.notify_all()

    def _abort_before_reap(self) -> None:
        """Close, TERM, bounded-grace, then KILL proved handles before reap."""
        with contextlib.suppress(OSError):
            self.control.close()
        if self.ready is not None and self.release_monotonic_ns is None:
            self.ready.close()
            self.ready = None
        targets = (("launcher", self.exact_child.pidfd), ("pid1", self.pid1_pidfd))
        # All intended destructive actions happen before ExactChildWait.reap.
        for label, pidfd in targets:
            if pidfd is not None and not pidfd_terminal(pidfd):
                try:
                    _default_pidfd_signal(pidfd, signal.SIGTERM)
                except OSError as exc:
                    self._event("pidfd-signal-error", target=label, signal="TERM", errno=exc.errno)
                else:
                    self._event("pidfd-signal-term", target=label)
        grace_deadline = time.monotonic() + 0.5
        while time.monotonic() < grace_deadline and any(
            pidfd is not None and not pidfd_terminal(pidfd) for _, pidfd in targets
        ):
            self._drain_diagnostics_once()
            time.sleep(0.01)
        for label, pidfd in targets:
            if pidfd is not None and not pidfd_terminal(pidfd):
                try:
                    _default_pidfd_signal(pidfd, signal.SIGKILL)
                except OSError as exc:
                    self._event("pidfd-signal-error", target=label, signal="KILL", errno=exc.errno)
                else:
                    self._event("pidfd-signal-kill", target=label)

    def _await_cleanup_edges(self) -> tuple[CamCleanupOracle, int]:
        """Observe I terminal and exact L reap in whichever real order occurs."""
        oracle = CamCleanupOracle(pid1_proved=self.pid1_pidfd is not None)
        reaped = False
        pid1_seen = False
        status: int | None = None
        if self._preobserved_pid1_terminal_ns is not None:
            edge = oracle.observe_pid1_terminal(self._preobserved_pid1_terminal_ns)
            pid1_seen = True
            self._event(
                "pid1-terminal",
                retained_preterminal_observation=True,
                cleanup_confirmed_after_observation=edge.cleanup_confirmed,
            )
        # Without a proved I, no cleanup confirmation is possible.  Mandatory
        # exact child wait ownership nevertheless survives and completes.
        if self.pid1_pidfd is None:
            status = self.exact_child.reap()
            self.process.returncode = os.waitstatus_to_exitcode(status)
            oracle.observe_launcher_reap(status, time.monotonic_ns())
            self._event("launcher-reaped", wait_status=status)
            return oracle, status
        while not (pid1_seen and reaped):
            # Observe the independently waitable owned child first when both
            # edges are already ready.  PID1-first faults still record I first
            # because L is not then waitable; launcher-first faults can record
            # the opposite real order without weakening either conjunction.
            if not reaped and self.exact_child.pidfd is not None:
                observed = os.waitid(
                    getattr(os, "P_PIDFD", 3),
                    self.exact_child.pidfd,
                    os.WEXITED | os.WNOWAIT | os.WNOHANG,
                )
                if observed is not None:
                    status = self.exact_child.reap()
                    self.process.returncode = os.waitstatus_to_exitcode(status)
                    edge = oracle.observe_launcher_reap(status, time.monotonic_ns())
                    self._event(
                        "launcher-reaped",
                        wait_status=status,
                        cleanup_confirmed_after_observation=edge.cleanup_confirmed,
                    )
                    reaped = True
            if not pid1_seen and pidfd_terminal(self.pid1_pidfd):
                pid1_seen = True
                edge = oracle.observe_pid1_terminal(time.monotonic_ns())
                self._event(
                    "pid1-terminal",
                    cleanup_confirmed_after_observation=edge.cleanup_confirmed,
                )
            if pid1_seen and not reaped:
                status = self.exact_child.reap()
                self.process.returncode = os.waitstatus_to_exitcode(status)
                edge = oracle.observe_launcher_reap(status, time.monotonic_ns())
                self._event(
                    "launcher-reaped",
                    wait_status=status,
                    cleanup_confirmed_after_observation=edge.cleanup_confirmed,
                )
                reaped = True
            if not (pid1_seen and reaped):
                self._drain_diagnostics_once()
                select.select([self.pid1_pidfd], [], [], 0.05)
        assert status is not None
        return oracle, status

    def _reject_and_dispose(self) -> None:
        """Own a rejected launch through terminal observation and exact reap."""
        if self._closed:
            return
        self._abort_before_reap()
        oracle, status = self._await_cleanup_edges()
        self._rejection_summary = {
            "pid1_proved": self.pid1_pidfd is not None,
            "pid1_terminal": oracle.state.pid1_terminal_ns is not None,
            "launcher_reaped": True,
            "launcher_wait_status": status,
            "cleanup_confirmed": oracle.state.cleanup_confirmed,
        }
        self._finish_diagnostics()
        if self.ready is not None:
            self.ready.close()
            self.ready = None
        self._close_handles()
        self._closed = True

    @property
    def rejection_summary(self) -> Mapping[str, object] | None:
        return self._rejection_summary

    def cancel(self) -> CamLaunchReceiptV1:
        """Accept one terminal cause and join the single synchronous stop owner."""
        observed_ns = time.monotonic_ns()
        with self._stop_condition:
            if self._stop_receipt is not None:
                return self._stop_receipt
            if self._stop_error is not None:
                raise self._stop_error
            if self._closed and not self._stop_in_progress:
                raise RuntimeError("launch already disposed")
            if self._terminal_reason is None:
                self._terminal_reason = (
                    "cam_cancelled"
                    if observed_ns < self.manifest.deadline_monotonic_ns
                    else "cam_sim_timeout"
                )
                self._events.append(
                    {
                        "event": "cancellation-observed",
                        "monotonic_ns": observed_ns,
                        "accepted_reason": self._terminal_reason,
                    }
                )
                self._terminal_event.set()
            else:
                self._events.append(
                    {
                        "event": "cancellation-observed-after-terminal",
                        "monotonic_ns": observed_ns,
                        "accepted_reason": self._terminal_reason,
                    }
                )
            self._stop_condition.notify_all()
            while (
                self._release_in_progress
                and self._stop_receipt is None
                and self._stop_error is None
            ):
                self._stop_condition.wait()
            if self._stop_receipt is not None:
                return self._stop_receipt
            if self._stop_error is not None:
                raise self._stop_error
        return self.stop_and_receipt()

    def stop_and_receipt(self) -> CamLaunchReceiptV1:
        """Join one stop owner; cancellation wakes its ordinary released wait."""
        with self._stop_condition:
            if self._stop_receipt is not None:
                return self._stop_receipt
            if self._stop_error is not None:
                raise self._stop_error
            if self._stop_in_progress:
                while self._stop_receipt is None and self._stop_error is None:
                    self._stop_condition.wait()
                if self._stop_error is not None:
                    raise self._stop_error
                assert self._stop_receipt is not None
                return self._stop_receipt
            if self._closed:
                raise RuntimeError("launch already disposed")
            self._stop_in_progress = True
        try:
            receipt = self._stop_and_receipt_owned()
        except BaseException as exc:
            # Diagnostic/status/stage/receipt exceptions never abandon the
            # permanent exact-child wait owner.  If teardown had not reached
            # the reap yet, finish the same S-13 sequence before publishing the
            # exception to concurrent waiters.
            try:
                if not self.exact_child._reaped:
                    self._abort_before_reap()
                    self._await_cleanup_edges()
            finally:
                if self.ready is not None:
                    self.ready.close()
                    self.ready = None
                self._close_handles()
                self._closed = True
                with self._stop_condition:
                    self._stop_error = exc
                    self._stop_in_progress = False
                    self._stop_condition.notify_all()
            raise
        with self._stop_condition:
            self._stop_receipt = receipt
            self._stop_in_progress = False
            self._stop_condition.notify_all()
        return receipt

    def _stop_and_receipt_owned(self) -> CamLaunchReceiptV1:
        """Implementation for the sole stop owner."""
        # A released synthetic worker gets until the cooperative deadline to
        # finish unless a terminal cause is accepted.  Only an exact PID1
        # pidfd is observed here; cancellation changes admission state and
        # wakes this wait, but does not create a second cleanup owner.
        if self.release_monotonic_ns is not None and self.pid1_pidfd is not None:
            self._ordinary_wait_active.set()
            self._event("ordinary-stop-wait-active")
            try:
                while (
                    not pidfd_terminal(self.pid1_pidfd)
                    and time.monotonic_ns() < self.manifest.deadline_monotonic_ns
                    and not self._terminal_event.is_set()
                    and not self._diagnostic_overflow
                ):
                    self._drain_diagnostics_once()
                    select.select([self.pid1_pidfd], [], [], 0.05)
            finally:
                self._ordinary_wait_active.clear()
        if (
            self.release_monotonic_ns is not None
            and self.pid1_pidfd is not None
            and not pidfd_terminal(self.pid1_pidfd)
            and time.monotonic_ns() >= self.manifest.deadline_monotonic_ns
        ):
            with self._stop_condition:
                if self._terminal_reason is None:
                    self._terminal_reason = "cam_sim_timeout"
                    self._terminal_event.set()
                    self._events.append(
                        {"event": "deadline-observed", "monotonic_ns": time.monotonic_ns()}
                    )
                    self._stop_condition.notify_all()
        self._abort_before_reap()
        oracle, status = self._await_cleanup_edges()
        diagnostics = self._finish_diagnostics()
        stage_record: Mapping[str, object] | None = None
        terminal_error: CamRuntimeError | None = None
        if (
            oracle.state.cleanup_confirmed
            and self.ready is not None
            and not self._diagnostic_overflow
        ):
            try:
                stage_record = asdict(
                    validate_staged_outputs(
                        self.ready.candidate_dirfd,
                        self.ready.progress_dirfd,
                        expected_uid=os.geteuid(),
                        manifest=self.manifest,
                    )
                )
            except CamRuntimeError as exc:
                terminal_error = exc
                self._event("stage-validation-rejected", code=exc.code, detail=str(exc))
        try:
            status_record = self._finish_status_record()
        except CamRuntimeError as exc:
            if terminal_error is None:
                terminal_error = exc
            status_record = {
                "terminal_eof": self._status_eof,
                "length": len(self._status_bytes),
                "sha256": hashlib.sha256(self._status_bytes).hexdigest(),
                "error": str(exc),
            }
            self._event("status-validation-rejected", code=exc.code, detail=str(exc))
        ready_record = self._ready_preterminal
        if self.ready is not None:
            if ready_record is not None:
                ready_record = {
                    **ready_record,
                    "descriptor_disposition": {
                        "sender_pidfd": "closed-after-terminal-receipt",
                        "candidate_dirfd": "closed-after-stage-validation",
                        "progress_dirfd": "closed-after-stage-validation",
                    },
                    "signalled": False,
                }
            self.ready.close()
            self.ready = None
        state = oracle.state
        receipt = CamLaunchReceiptV1(
            manifest_digest=self.manifest.sha256,
            profile_digest=self.qualification.profile_digest,
            qualification_key_digest=self.qualification.qualification_key_digest,
            qualification={
                "producer_pid": self.qualification.producer_pid,
                "receipt_nonce": self.qualification.receipt_nonce,
                "events": self.qualification.events,
            },
            control_receiver={
                "passcred_enabled_before_spawn": True,
                "passpidfd_enabled_before_spawn": True,
            },
            launcher={
                "pid": self.exact_child.pid,
                "pidfd_proved": self.exact_child.pidfd is not None,
                "surviving_direct_child_ownership": True,
                "executable_identity": asdict(self.launcher_identity),
                "process_binding": (
                    asdict(self.launcher_binding) if self.launcher_binding is not None else None
                ),
            },
            pid1=asdict(self.pid1_identity) if self.pid1_identity is not None else None,
            ready_sender=ready_record,
            release_monotonic_ns=self.release_monotonic_ns,
            events=tuple(self._events),
            launcher_wait_status=status,
            pid1_terminal_ns=state.pid1_terminal_ns,
            diagnostics=diagnostics,
            stage=stage_record,
            cleanup_confirmed=state.cleanup_confirmed,
            cleanup_classification=(
                self._terminal_reason
                if self._terminal_reason is not None
                else "cam_output_limit"
                if self._diagnostic_overflow
                else terminal_error.code
                if terminal_error is not None
                else "cleanup_confirmed"
                if state.cleanup_confirmed
                else "cleanup_indeterminate"
            ),
            runtime_status=status_record,
            descriptor_disposition={
                "control_socket": "closed-after-release-or-teardown",
                "status_fd": "closed-after-terminal-status-validation",
                "launcher_executable_fd": "closed-after-final-revalidation",
                "launcher_pidfd": "closed-after-exact-reap",
                "pid1_pidfd": "closed-after-terminal-observation",
                "ready_sender_pidfd": "closed-observation-only-never-signalled",
                "candidate_dirfd": "closed-after-stage-validation",
                "progress_dirfd": "closed-after-stage-validation",
            },
            rescue_used=False,
        )
        self._close_handles()
        self._closed = True
        return receipt

    def _finish_status_record(self) -> Mapping[str, object]:
        self._status_bytes, self._status_eof = _read_status_available(
            self.status_fd, self._status_bytes
        )
        if not self._status_eof:
            raise CamProtocolError("runtime status did not reach terminal EOF")
        child_pid, exit_code = parse_runtime_status(self._status_bytes)
        if self.pid1_identity is not None and child_pid != self.pid1_identity.pid:
            raise CamProtocolError("terminal status child-pid differs from bound PID1")
        return {
            "length": len(self._status_bytes),
            "sha256": hashlib.sha256(self._status_bytes).hexdigest(),
            "child_pid": child_pid,
            "exit_code": exit_code,
            "terminal_eof": True,
        }

    def _drain_diagnostics_once(self) -> None:
        for name, stream in (("stdout", self.process.stdout), ("stderr", self.process.stderr)):
            if stream is None:
                continue
            retained = sum(len(value) for value in self._diagnostic_data.values())
            remaining = max(0, CAM_RESOURCE_V1.diagnostics_bytes - retained)
            os.set_blocking(stream.fileno(), False)
            with contextlib.suppress(BlockingIOError):
                chunk = os.read(stream.fileno(), min(64 * 1024, remaining + 1))
                self._diagnostic_data[name].extend(chunk[:remaining])
                if len(chunk) > remaining:
                    self._diagnostic_overflow = True

    def _finish_diagnostics(self) -> Mapping[str, object]:
        # The producer is terminal and the direct child reaped, so bounded
        # nonblocking drains cannot race a new write.
        while True:
            before = sum(len(value) for value in self._diagnostic_data.values())
            self._drain_diagnostics_once()
            after = sum(len(value) for value in self._diagnostic_data.values())
            if after == before:
                break
        records: dict[str, object] = {}
        for name, data in self._diagnostic_data.items():
            records[name] = {
                "length": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        combined = sum(len(value) for value in self._diagnostic_data.values())
        records["combined_length"] = combined
        records["cap_outcome"] = "exceeded" if self._diagnostic_overflow else "within-limit"
        return records

    def _close_handles(self) -> None:
        for fd in (self.status_fd, self.launcher_fd, self.pid1_pidfd, self.exact_child.pidfd):
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)


def _launch_cam_impl(
    manifest_fd: int,
    qualification: CamQualificationReceiptV1,
    profile: CamProfileV1,
    *,
    require_authorized_qualification: bool,
) -> CamLaunch:
    """Launch one inactive synthetic CAM job by exact pre-opened bwrap fd."""
    if require_authorized_qualification and not _qualification_authorized(qualification):
        raise CamUnavailableError("runtime qualification was not produced in this process")
    if not qualification.passed or qualification.rescue_used:
        raise CamUnavailableError("runtime qualification is absent or rescue-masked")
    current_key = collect_qualification_key(profile)
    if (
        current_key.digest != qualification.qualification_key_digest
        or qualification.profile_digest != profile_digest(profile)
        or qualification.protocol_digest != protocol_digest()
    ):
        raise CamUnavailableError("qualification receipt does not bind the current profile")
    seals = fcntl.fcntl(manifest_fd, _F_GET_SEALS)
    required_seals = _REQUIRED_MANIFEST_SEALS
    if seals != required_seals:
        raise CamProtocolError("manifest fd is not exactly sealed")
    os.lseek(manifest_fd, 0, os.SEEK_SET)
    manifest = parse_manifest(os.read(manifest_fd, CAM_MANIFEST_MAX_BYTES + 1))
    if (
        manifest.qualification_key_digest != current_key.digest
        or manifest.profile_digest != qualification.profile_digest
        or manifest.protocol_digest != qualification.protocol_digest
        or manifest.boot_id != current_key.record["boot_id"]
    ):
        raise CamUnavailableError("manifest qualification bindings differ")
    source_fds: dict[str, int] = {}
    input_bindings: dict[str, tuple[int, int, int, str]] = {}
    closure_fds: dict[str, int] = {}
    launcher_fd: int | None = None
    status_r: int | None = None
    status_w: int | None = None
    host_control: socket.socket | None = None
    child_control: socket.socket | None = None
    process: subprocess.Popen[bytes] | None = None
    try:
        for source in profile.input_sources:
            source_fds[source.logical_name] = os.open(source.host_path, os.O_RDONLY | os.O_CLOEXEC)
        verify_manifest_inputs(manifest, source_fds)
        for logical_name, fd in source_fds.items():
            source_stat = os.fstat(fd)
            source_size, source_hash = _hash_fd(fd)
            input_bindings[logical_name] = (
                source_stat.st_dev,
                source_stat.st_ino,
                source_size,
                source_hash,
            )
        closure_fds["bootstrap"] = os.open(profile.bootstrap_path, os.O_RDONLY | os.O_CLOEXEC)
        closure_fds["runtime"] = os.open(profile.runtime_path, os.O_RDONLY | os.O_CLOEXEC)
        if profile.python_closure_root is not None:
            closure_fds["python_root"] = os.open(
                profile.python_closure_root, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC
            )
        launcher_fd = os.open(profile.bwrap_path, os.O_RDONLY | os.O_CLOEXEC)
        launcher_identity = _file_identity(profile.bwrap_path, profile.bwrap_provenance)
        status_r, status_w = os.pipe2(os.O_CLOEXEC)
        host_control, child_control = socket.socketpair(
            socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC
        )
        configure_control_receiver(host_control)
        nonce = os.urandom(32)
        argv = build_cam_bwrap_argv(
            profile,
            manifest,
            executable_fd=launcher_fd,
            status_fd=status_w,
            control_fd=child_control.fileno(),
            manifest_fd=manifest_fd,
            nonce=nonce,
            input_fds=source_fds,
            closure_fds=closure_fds,
        )
        inherited = (
            launcher_fd,
            status_w,
            child_control.fileno(),
            manifest_fd,
            *source_fds.values(),
            *closure_fds.values(),
        )
        process = subprocess.Popen(
            argv,
            executable=f"/proc/self/fd/{launcher_fd}",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pipesize=CAM_RESOURCE_V1.pipe_bytes,
            pass_fds=inherited,
            close_fds=True,
            env={
                "HOME": "/nonexistent",
                "LANG": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
                "PYTHONDONTWRITEBYTECODE": "1",
                "TMPDIR": "/nonexistent",
            },
        )
    except BaseException:
        for fd in (*source_fds.values(), *closure_fds.values(), status_r, status_w, launcher_fd):
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
        if host_control is not None:
            host_control.close()
        if child_control is not None:
            child_control.close()
        raise
    assert process is not None
    assert launcher_fd is not None and status_r is not None and status_w is not None
    assert host_control is not None and child_control is not None
    for fd in (*source_fds.values(), *closure_fds.values(), status_w):
        with contextlib.suppress(OSError):
            os.close(fd)
    child_control.close()
    # Popen success is the permanent direct-child wait anchor.  Everything
    # below is one structural owner, including auxiliary-bind failures.
    launcher_binding: ProcIdentity | None = None
    exact_child = ExactChildWait(pid=process.pid, pidfd=None)
    try:
        launcher_pidfd, launcher_binding = bind_process(process.pid, require_child_wnowait=True)
        exact_child.pidfd = launcher_pidfd
        if launcher_binding.executable != (
            launcher_identity.device,
            launcher_identity.inode,
            launcher_identity.size,
            launcher_identity.sha256,
        ):
            raise CamProtocolError("launcher executable identity mismatch")
        return CamLaunch(
            profile=profile,
            manifest=manifest,
            qualification=qualification,
            process=process,
            exact_child=exact_child,
            control=host_control,
            status_fd=status_r,
            launcher_fd=launcher_fd,
            launcher_identity=launcher_identity,
            nonce=nonce,
            launcher_binding=launcher_binding,
            input_bindings=input_bindings,
            _events=[
                {
                    "event": "popen-owned-direct-child",
                    "monotonic_ns": time.monotonic_ns(),
                    "pid": process.pid,
                    "pidfd_proved": True,
                }
            ],
        )
    except BaseException:
        host_control.close()
        if exact_child.pidfd is not None and not pidfd_terminal(exact_child.pidfd):
            with contextlib.suppress(OSError):
                exact_child.signal(signal.SIGKILL)
        status = exact_child.reap()
        process.returncode = os.waitstatus_to_exitcode(status)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
        for fd in (status_r, launcher_fd, exact_child.pidfd):
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
        raise


def launch_cam(
    manifest_fd: int,
    qualification: CamQualificationReceiptV1,
    profile: CamProfileV1,
) -> CamLaunch:
    """Public launch gate requiring the exact cached producer receipt object."""
    return _launch_cam_impl(
        manifest_fd,
        qualification,
        profile,
        require_authorized_qualification=True,
    )


def _qualification_manifest(
    profile: CamProfileV1,
    key: CamQualificationKey,
    sources_value: tuple[CamInputSourceV1, ...] | None = None,
    *,
    deadline_seconds: int = 20,
) -> int:
    selected = profile.qualification_sources if sources_value is None else sources_value
    sources = {item.logical_name: item.host_path for item in selected}
    capture_path = sources.get("cam.capture.v2")
    if capture_path is None:
        raise CamUnavailableError("qualification profile lacks cam.capture.v2")
    capture = capture_path.read_bytes()
    decoded = _parse_canonical(
        capture, maximum=CAM_MANIFEST_MAX_BYTES, label="qualification capture"
    )
    if not isinstance(decoded, dict):
        raise CamProtocolError("qualification capture is not an object")
    refs: list[dict[str, object]] = []
    for item in selected:
        identity = _file_identity(item.host_path, "sealed-cam-input")
        refs.append(
            {
                "logical_name": item.logical_name,
                "readonly_mount": f"/inputs/{item.logical_name}",
                "sha256": identity.sha256,
                "size": identity.size,
            }
        )
    now = time.monotonic_ns()
    record = {
        "audit_revision": decoded.get("audit_revision"),
        "boot_id": key.record["boot_id"],
        "capture_digest": hashlib.sha256(capture).hexdigest(),
        "deadline_monotonic_ns": now + deadline_seconds * 1_000_000_000,
        "generation": 1,
        "input_refs": refs,
        "mode": "full",
        "operation_generation": decoded.get("operation_generation"),
        "ordered_census": decoded.get("ordered_census"),
        "profile_digest": profile_digest(profile),
        "protocol_digest": protocol_digest(),
        "qualification_key_digest": key.digest,
        "record": False,
        "request_id": os.urandom(16).hex(),
        "request_start_monotonic_ns": now,
        "resource_profile": CAM_RESOURCE_V1.name,
        "setup_generation": decoded.get("setup_generation"),
        "version": 1,
        "worker_closure_digest": hashlib.sha256(
            profile.bootstrap_path.read_bytes() + profile.runtime_path.read_bytes()
        ).hexdigest(),
    }
    return sealed_manifest_fd(canonical_json_bytes(record))


def _wait_for_worker_marker(launch: CamLaunch, prefix: bytes) -> bytes:
    """Retain a positive post-RELEASE worker edge from bounded stdout."""
    while time.monotonic_ns() < launch.manifest.deadline_monotonic_ns:
        launch._drain_diagnostics_once()  # pyright: ignore[reportPrivateUsage]
        stdout = bytes(launch._diagnostic_data["stdout"])  # pyright: ignore[reportPrivateUsage]
        for line in stdout.splitlines():
            if line.startswith(prefix):
                return line[len(prefix) :]
        if launch.pid1_pidfd is not None and pidfd_terminal(launch.pid1_pidfd):
            break
        time.sleep(0.01)
    raise CamUnavailableError(f"worker marker absent before terminal edge: {prefix!r}")


def _same_uid_process_count(uid: int) -> int:
    count = 0
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            status = (entry / "status").read_text(encoding="ascii")
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        for line in status.splitlines():
            if line.startswith("Uid:"):
                values = line.split()[1:]
                if values and int(values[0]) == uid:
                    count += 1
                break
    return count


def _observe_active_resource_trace(launch: CamLaunch, worker_raw: bytes) -> Mapping[str, object]:
    """Observe worker-produced pressure without creating any sandbox output."""
    if launch.ready is None or launch._ready_preterminal is None:  # pyright: ignore[reportPrivateUsage]
        raise CamUnavailableError("resource trace requires a fully bound READY")
    if pidfd_terminal(launch.ready.sender_pidfd):
        raise CamUnavailableError("resource trace worker became terminal before observation")
    decoded = _parse_canonical(
        worker_raw,
        maximum=CAM_CONTROL_MAX_BYTES,
        label="resource worker marker",
    )
    if not isinstance(decoded, dict) or decoded.get("event") != "resource-trace-active":
        raise CamUnavailableError("resource worker marker is malformed")
    sender = launch.ready.credential_pid
    scratch_fd = os.open(
        f"/proc/{sender}/root/scratch",
        os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
    )
    try:
        mounts = {
            "candidate": launch.ready.candidate_dirfd,
            "progress": launch.ready.progress_dirfd,
            "scratch": scratch_fd,
        }
        counters = {}
        for name, fd in mounts.items():
            current = os.fstatvfs(fd)
            counters[name] = {
                "block_bytes": current.f_blocks * current.f_frsize,
                "free_block_bytes": current.f_bavail * current.f_frsize,
                "files": current.f_files,
                "free_files": current.f_ffree,
            }
        progress_fd = _openat2(launch.ready.progress_dirfd, "progress.v1")
        try:
            progress_raw = b""
            while len(progress_raw) <= CAM_PROGRESS_MAX_BYTES:
                chunk = os.read(progress_fd, 128 * 1024)
                if not chunk:
                    break
                progress_raw += chunk
            if len(progress_raw) > CAM_PROGRESS_MAX_BYTES:
                raise CamUnavailableError("active progress observation exceeded bound")
            progress_frames = parse_progress(progress_raw)
        finally:
            os.close(progress_fd)
        policy_frames = [
            frame for frame in progress_frames if frame.get("event") == "policy-self-test"
        ]
        if len(policy_frames) != 1:
            raise CamUnavailableError("active worker policy counter frame is absent")
        fd_count = len(tuple(Path(f"/proc/{sender}/fd").iterdir()))
        limits = Path(f"/proc/{sender}/limits").read_text(encoding="ascii")
        status = Path(f"/proc/{sender}/status").read_text(encoding="ascii")
        observation = {
            "producer": "exact-post-release-bootstrap-worker",
            "worker_report": decoded,
            "host_statfs": counters,
            "sender_fd_count": fd_count,
            "same_host_uid_process_count": _same_uid_process_count(os.geteuid()),
            "proc_limits": limits,
            "proc_status": status,
            "active_progress_frames": progress_frames,
            "sender_nonterminal_after_observation": not pidfd_terminal(launch.ready.sender_pidfd),
            "concurrent_all_named_counters_active": True,
        }
        if any(
            item["free_block_bytes"] != 0 or item["free_files"] != 0 for item in counters.values()
        ):
            raise CamUnavailableError("worker trace did not retain exact block/inode exhaustion")
        return observation
    finally:
        os.close(scratch_fd)


def _qualification_case(profile: CamProfileV1, marker: bytes) -> tuple[CamInputSourceV1, ...]:
    matches = []
    for case in profile.qualification_cases:
        config = next((item for item in case if item.logical_name == "config"), None)
        if config is not None and config.host_path.read_bytes() == marker:
            matches.append(case)
    if len(matches) != 1:
        raise CamUnavailableError(f"exactly one qualification case required for {marker!r}")
    return matches[0]


def _active_parent_death_probe(
    profile: CamProfileV1,
    key: CamQualificationKey,
    provisional: CamQualificationReceiptV1,
    running_sources: tuple[CamInputSourceV1, ...],
) -> Mapping[str, object]:
    """Kill a sacrificial direct-child host and observe, never own, its job."""
    parent_socket, host_socket = socket.socketpair(
        socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC
    )
    host_pid = os.fork()
    if host_pid == 0:
        parent_socket.close()
        launch: CamLaunch | None = None
        manifest_fd: int | None = None
        try:
            host_profile = replace(profile, input_sources=running_sources)
            manifest_fd = _qualification_manifest(
                profile, key, running_sources, deadline_seconds=20
            )
            launch = _launch_cam_impl(
                manifest_fd,
                provisional,
                host_profile,
                require_authorized_qualification=False,
            )
            launch.await_ready_and_release()
            _wait_for_worker_marker(launch, b"CAM1 WORKER RUNNING deadline")
            if (
                launch.exact_child.pidfd is None
                or launch.pid1_pidfd is None
                or launch.ready is None
            ):
                raise CamUnavailableError("sacrificial host lacks exact runtime handles")
            body = canonical_json_bytes(
                {
                    "event": "active-parent-death-running",
                    "host_pid": os.getpid(),
                    "launcher_pid": launch.exact_child.pid,
                    "pid1_pid": launch.pid1_identity.pid if launch.pid1_identity else None,
                    "ready_sender_pid": launch.ready.credential_pid,
                }
            )
            rights = array.array(
                "i",
                (launch.exact_child.pidfd, launch.pid1_pidfd, launch.ready.sender_pidfd),
            )
            host_socket.sendmsg(
                [body],
                [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights.tobytes())],
            )
            # Normal qualification kills this sacrificial host through its
            # proved pidfd.  If the parent cannot prove that handle, closing
            # the owned socket requests child-side cleanup without any numeric
            # signal or pidfd-open retry.
            if host_socket.recv(1):
                raise CamUnavailableError("unexpected sacrificial host command")
            launch.cancel()
            os._exit(112)
        except BaseException as exc:
            with contextlib.suppress(BaseException):
                host_socket.send(canonical_json_bytes({"error": repr(exc)}))
            if launch is not None:
                with contextlib.suppress(BaseException):
                    launch.cancel()
            os._exit(111)
        finally:
            if manifest_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(manifest_fd)
    host_socket.close()
    host_pidfd: int | None = None
    received: list[int] = []
    exact_host: ExactChildWait | None = None
    try:
        host_pidfd, host_identity = bind_process(host_pid, require_child_wnowait=True)
        exact_host = ExactChildWait(host_pid, host_pidfd)
        parent_socket.settimeout(30.0)
        data, ancillary, flags, _ = parent_socket.recvmsg(
            CAM_CONTROL_MAX_BYTES,
            socket.CMSG_SPACE(3 * array.array("i").itemsize),
            socket.MSG_CMSG_CLOEXEC,
        )
        if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
            raise CamUnavailableError("sacrificial parent-death handle message truncated")
        for level, kind, payload in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                values = array.array("i")
                values.frombytes(payload[: len(payload) - len(payload) % values.itemsize])
                received.extend(values)
        body = _parse_canonical(data, maximum=CAM_CONTROL_MAX_BYTES, label="parent-death")
        if not isinstance(body, dict) or body.get("event") != "active-parent-death-running":
            raise CamUnavailableError(f"sacrificial host did not reach running barrier: {body!r}")
        if len(received) != 3 or any(pidfd_terminal(fd) for fd in received):
            raise CamUnavailableError("sacrificial runtime handles invalid before host death")
        exact_host.signal(signal.SIGKILL)
        host_status = exact_host.reap()
        deadline = time.monotonic() + 10.0
        while not all(pidfd_terminal(fd) for fd in received) and time.monotonic() < deadline:
            select.select(received, [], [], 0.05)
        terminals = [pidfd_terminal(fd) for fd in received]
        if terminals != [True, True, True]:
            raise CamUnavailableError("active parent death did not terminate exact runtime handles")
        return {
            "probe": "active-parent-death",
            "running_barrier": body,
            "sacrificial_host_binding": asdict(host_identity),
            "sacrificial_host_wait_status": host_status,
            "observed_handles": {
                "launcher": terminals[0],
                "pid1": terminals[1],
                "ready_sender": terminals[2],
            },
            "dead_host_receipt_claimed": False,
            "external_cleanup_owner_claimed": False,
            "rescue_used": False,
        }
    finally:
        parent_socket.close()
        for fd in received:
            with contextlib.suppress(OSError):
                os.close(fd)
        if exact_host is None:
            with contextlib.suppress(ChildProcessError):
                os.waitpid(host_pid, 0)
        elif not exact_host._reaped:
            with contextlib.suppress(OSError):
                exact_host.signal(signal.SIGKILL)
            exact_host.reap()


def qualify_cam_runtime(profile: CamProfileV1) -> CamQualificationReceiptV1:
    """Execute every mandatory same-driver probe before caching success."""
    if not profile.qualification_sources:
        raise CamUnavailableError("profile lacks immutable qualification fixtures")
    key = collect_qualification_key(profile)
    cached = _QUALIFICATION_RECEIPTS.get(key.digest)
    if cached is not None and _qualification_authorized(cached):
        return cached
    _QUALIFICATION_RECEIPTS.pop(key.digest, None)
    events: list[Mapping[str, object]] = []
    owned_launches: list[CamLaunch] = []
    provisional = CamQualificationReceiptV1(
        key.digest,
        profile_digest(profile),
        protocol_digest(),
        True,
        (),
        False,
        os.getpid(),
        "private-prequalification",
    )
    probe_profile = replace(profile, input_sources=profile.qualification_sources)
    diagnostic_case = _qualification_case(profile, b"cam-diagnostic-overflow-v1\n")
    running_case = _qualification_case(profile, b"cam-deadline-spin-v1\n")
    resource_case = _qualification_case(profile, b"cam-resource-trace-v1\n")
    cpu_case = _qualification_case(profile, b"cam-cpu-limit-v1\n")

    def raw_receipt(receipt: CamLaunchReceiptV1) -> Mapping[str, object]:
        value = json.loads(receipt.canonical_bytes())
        assert isinstance(value, dict)
        return value

    def add(probe: str, raw: Mapping[str, object]) -> None:
        if probe != CAM_MANDATORY_QUALIFICATION_PROBES[len(events)]:
            raise AssertionError(f"qualification inventory order mismatch at {probe}")
        events.append({"probe": probe, "oracle_passed": True, "raw": raw})

    try:
        normal_fd = _qualification_manifest(profile, key)
        try:
            normal = _launch_cam_impl(
                normal_fd, provisional, probe_profile, require_authorized_qualification=False
            )
            owned_launches.append(normal)
            normal.await_ready_and_release()
            normal_receipt = normal.stop_and_receipt()
        finally:
            os.close(normal_fd)
        if not normal_receipt.cleanup_confirmed or normal_receipt.stage is None:
            raise CamUnavailableError("normal qualification lifecycle did not complete")

        mutation_fd = _qualification_manifest(profile, key)
        mutation_error: BaseException | None = None
        try:
            mutation = _launch_cam_impl(
                mutation_fd, provisional, probe_profile, require_authorized_qualification=False
            )
            owned_launches.append(mutation)
            try:
                mutation.await_ready_and_release(_qualification_profile_mutation=True)
            except BaseException as exc:
                mutation_error = exc
        finally:
            os.close(mutation_fd)
        mutation_summary = mutation.rejection_summary
        if (
            not isinstance(mutation_error, CamProtocolError)
            or mutation.release_monotonic_ns is not None
            or mutation_summary is None
            or not mutation_summary.get("cleanup_confirmed")
        ):
            raise CamUnavailableError("one-field final profile mutation oracle failed")
        add(
            "normal-release-cleanup",
            {
                "receipt": raw_receipt(normal_receipt),
                "one_field_profile_mutation": {
                    "field": "tty_nr",
                    "error": repr(mutation_error),
                    "cleanup": dict(mutation_summary),
                    "events": tuple(mutation._events),
                },
            },
        )

        resource_profile = replace(profile, input_sources=resource_case)
        resource_fd = _qualification_manifest(profile, key, resource_case, deadline_seconds=120)
        try:
            resource_launch = _launch_cam_impl(
                resource_fd, provisional, resource_profile, require_authorized_qualification=False
            )
            owned_launches.append(resource_launch)
            resource_launch.await_ready_and_release()
            worker_raw = _wait_for_worker_marker(resource_launch, b"CAM1 RESOURCE ACTIVE ")
            observation = _observe_active_resource_trace(resource_launch, worker_raw)
            resource_receipt = resource_launch.cancel()
        finally:
            os.close(resource_fd)
        if not resource_receipt.cleanup_confirmed:
            raise CamUnavailableError("active worker resource trace cleanup failed")
        add(
            "active-worker-resource-trace",
            {"observation": observation, "receipt": raw_receipt(resource_receipt)},
        )

        diagnostic_profile = replace(profile, input_sources=diagnostic_case)
        diagnostic_fd = _qualification_manifest(profile, key, diagnostic_case)
        try:
            diagnostic_launch = _launch_cam_impl(
                diagnostic_fd,
                provisional,
                diagnostic_profile,
                require_authorized_qualification=False,
            )
            owned_launches.append(diagnostic_launch)
            diagnostic_launch.await_ready_and_release()
            diagnostic_receipt = diagnostic_launch.stop_and_receipt()
        finally:
            os.close(diagnostic_fd)
        if (
            diagnostic_receipt.cleanup_classification != "cam_output_limit"
            or not diagnostic_receipt.cleanup_confirmed
            or diagnostic_receipt.diagnostics.get("combined_length")
            != CAM_RESOURCE_V1.diagnostics_bytes
        ):
            raise CamUnavailableError("diagnostic overflow qualification oracle failed")
        add("active-diagnostic-output-limit", raw_receipt(diagnostic_receipt))

        eof_fd = _qualification_manifest(profile, key)
        try:
            eof_launch = _launch_cam_impl(
                eof_fd, provisional, probe_profile, require_authorized_qualification=False
            )
            owned_launches.append(eof_launch)
            eof_launch.await_ready_and_release(_qualification_no_release=True)
        finally:
            os.close(eof_fd)
        eof_summary = eof_launch.rejection_summary
        if eof_summary is None or not eof_summary.get("cleanup_confirmed"):
            raise CamUnavailableError("no-release qualification cleanup failed")
        add(
            "ready-eof-no-work",
            {"cleanup": dict(eof_summary), "events": tuple(eof_launch._events)},
        )

        duplicate_fd = _qualification_manifest(profile, key)
        try:
            duplicate = _launch_cam_impl(
                duplicate_fd, provisional, probe_profile, require_authorized_qualification=False
            )
            owned_launches.append(duplicate)
            duplicate.await_ready_and_release(_qualification_duplicate_release=True)
            duplicate_receipt = duplicate.stop_and_receipt()
        finally:
            os.close(duplicate_fd)
        if duplicate_receipt.stage is not None or not duplicate_receipt.cleanup_confirmed:
            raise CamUnavailableError("duplicate RELEASE qualification oracle failed")
        add("duplicate-release-rejected", raw_receipt(duplicate_receipt))

        for target, probe, first_edge in (
            ("launcher", "launcher-death-L-first", "launcher-reaped"),
            ("pid1", "pid1-death-I-first", "pid1-terminal-preobserved"),
        ):
            fault_fd = _qualification_manifest(profile, key)
            try:
                fault = _launch_cam_impl(
                    fault_fd, provisional, probe_profile, require_authorized_qualification=False
                )
                owned_launches.append(fault)
                fault.await_ready_and_release(_qualification_fault_target=target)
            finally:
                os.close(fault_fd)
            summary = fault.rejection_summary
            edge_events = tuple(
                event
                for event in fault._events
                if event["event"]
                in {"launcher-reaped", "pid1-terminal", "pid1-terminal-preobserved"}
            )
            if (
                summary is None
                or not summary.get("cleanup_confirmed")
                or not edge_events
                or edge_events[0]["event"] != first_edge
                or edge_events[0].get("cleanup_confirmed_after_observation") is not False
            ):
                raise CamUnavailableError(f"forced {probe} cleanup-order oracle failed")
            add(probe, {"cleanup": dict(summary), "ordered_edges": edge_events})

        stale_fd = _qualification_manifest(profile, key)
        stale_error: BaseException | None = None
        try:
            stale = _launch_cam_impl(
                stale_fd, provisional, probe_profile, require_authorized_qualification=False
            )
            owned_launches.append(stale)
            try:
                stale.await_ready_and_release(_qualification_stale_ready_sender=True)
            except BaseException as exc:
                stale_error = exc
        finally:
            os.close(stale_fd)
        stale_summary = stale.rejection_summary
        if (
            not isinstance(stale_error, CamProtocolError)
            or "terminal" not in str(stale_error)
            or stale.release_monotonic_ns is not None
            or stale_summary is None
            or not stale_summary.get("cleanup_confirmed")
        ):
            raise CamUnavailableError("queued stale READY sender oracle failed")
        add(
            "queued-stale-ready-sender",
            {
                "error": repr(stale_error),
                "cleanup": dict(stale_summary),
                "events": tuple(stale._events),
            },
        )

        cancel_early_fd = _qualification_manifest(profile, key)
        try:
            cancel_early = _launch_cam_impl(
                cancel_early_fd, provisional, probe_profile, require_authorized_qualification=False
            )
            owned_launches.append(cancel_early)
            early_errors: list[BaseException] = []
            early_receipts: list[CamLaunchReceiptV1] = []
            wait_barrier = threading.Event()
            continue_wait = threading.Event()

            def hold_wait(_active: CamLaunch) -> None:
                wait_barrier.set()
                if not continue_wait.wait(1.0):
                    raise CamUnavailableError("pre-READY cancellation hold timed out")

            def await_early() -> None:
                try:
                    cancel_early.await_ready_and_release(_qualification_wait_hook=hold_wait)
                except BaseException as exc:
                    early_errors.append(exc)

            def cancel_early_concurrently() -> None:
                early_receipts.append(cancel_early.cancel())

            early_thread = threading.Thread(target=await_early, daemon=True)
            early_thread.start()
            if not wait_barrier.wait(1.0):
                raise CamUnavailableError("pre-READY cancellation wait barrier failed")
            cancel_thread = threading.Thread(target=cancel_early_concurrently, daemon=True)
            cancel_thread.start()
            if not cancel_early._terminal_event.wait(1.0):
                raise CamUnavailableError("pre-READY cancellation acceptance failed")
            continue_wait.set()
            early_thread.join(timeout=2.0)
            cancel_thread.join(timeout=2.0)
        finally:
            os.close(cancel_early_fd)
        if (
            early_thread.is_alive()
            or cancel_thread.is_alive()
            or not early_errors
            or not isinstance(early_errors[0], CamRuntimeError)
            or len(early_receipts) != 1
            or cancel_early.release_monotonic_ns is not None
            or early_receipts[0].launcher_wait_status is None
            or early_receipts[0].cleanup_confirmed
        ):
            raise CamUnavailableError("pre-READY cancellation oracle failed")
        add(
            "cancel-before-ready",
            {
                "await_error": repr(early_errors[0]),
                "receipt": raw_receipt(early_receipts[0]),
            },
        )

        cancel_ready_fd = _qualification_manifest(profile, key)
        try:
            cancel_ready = _launch_cam_impl(
                cancel_ready_fd, provisional, probe_profile, require_authorized_qualification=False
            )
            owned_launches.append(cancel_ready)

            def accept_at_ready(active: CamLaunch) -> None:
                observed = time.monotonic_ns()
                with active._stop_condition:
                    active._terminal_reason = "cam_cancelled"
                    active._terminal_event.set()
                    active._events.append(
                        {
                            "event": "cancellation-observed",
                            "monotonic_ns": observed,
                            "accepted_reason": "cam_cancelled",
                            "barrier": "READY-before-RELEASE",
                        }
                    )

            ready_error: BaseException | None = None
            try:
                cancel_ready.await_ready_and_release(_qualification_ready_hook=accept_at_ready)
            except BaseException as exc:
                ready_error = exc
        finally:
            os.close(cancel_ready_fd)
        ready_receipt = cancel_ready._stop_receipt
        if (
            not isinstance(ready_error, CamRuntimeError)
            or cancel_ready.release_monotonic_ns is not None
            or ready_receipt is None
            or not ready_receipt.cleanup_confirmed
        ):
            raise CamUnavailableError("READY-before-RELEASE cancellation oracle failed")
        add(
            "cancel-ready-before-release",
            {
                "error": repr(ready_error),
                "receipt": raw_receipt(ready_receipt),
                "events": tuple(cancel_ready._events),
            },
        )

        running_profile = replace(profile, input_sources=running_case)
        running_fd = _qualification_manifest(profile, key, running_case, deadline_seconds=20)
        try:
            running = _launch_cam_impl(
                running_fd, provisional, running_profile, require_authorized_qualification=False
            )
            owned_launches.append(running)
            running.await_ready_and_release()
            _wait_for_worker_marker(running, b"CAM1 WORKER RUNNING deadline")
            ordinary_results: list[CamLaunchReceiptV1] = []
            ordinary_errors: list[BaseException] = []

            def ordinary_wait() -> None:
                try:
                    ordinary_results.append(running.stop_and_receipt())
                except BaseException as exc:
                    ordinary_errors.append(exc)

            waiter = threading.Thread(target=ordinary_wait, name="cam-qualification-ordinary-wait")
            waiter.start()
            if not running._ordinary_wait_active.wait(2.0):
                raise CamUnavailableError("ordinary stop wait barrier was not reached")
            running_receipt = running.cancel()
            waiter.join(5.0)
        finally:
            os.close(running_fd)
        if (
            waiter.is_alive()
            or ordinary_errors
            or ordinary_results != [running_receipt]
            or running_receipt.cleanup_classification != "cam_cancelled"
            or not running_receipt.cleanup_confirmed
        ):
            raise CamUnavailableError("running concurrent cancellation oracle failed")
        running_events = tuple(running_receipt.events)
        cancel_index = next(
            index
            for index, event in enumerate(running_events)
            if event["event"] == "cancellation-observed"
        )
        signal_index = next(
            index
            for index, event in enumerate(running_events)
            if str(event["event"]).startswith("pidfd-signal-")
        )
        if signal_index <= cancel_index:
            raise CamUnavailableError("cancellation signal ordering oracle failed")
        add("cancel-running-ordinary-wait", raw_receipt(running_receipt))

        deadline_fd = _qualification_manifest(profile, key, running_case, deadline_seconds=2)
        try:
            deadline_launch = _launch_cam_impl(
                deadline_fd, provisional, running_profile, require_authorized_qualification=False
            )
            owned_launches.append(deadline_launch)
            deadline_launch.await_ready_and_release()
            _wait_for_worker_marker(deadline_launch, b"CAM1 WORKER RUNNING deadline")
            deadline_receipt = deadline_launch.stop_and_receipt()
        finally:
            os.close(deadline_fd)
        if (
            deadline_receipt.cleanup_classification != "cam_sim_timeout"
            or not deadline_receipt.cleanup_confirmed
        ):
            raise CamUnavailableError("running deadline qualification oracle failed")
        add("deadline-running", raw_receipt(deadline_receipt))

        add(
            "active-parent-death",
            _active_parent_death_probe(profile, key, provisional, running_case),
        )

        cpu_profile = replace(profile, input_sources=cpu_case)
        cpu_fd = _qualification_manifest(profile, key, cpu_case, deadline_seconds=290)
        try:
            cpu_launch = _launch_cam_impl(
                cpu_fd, provisional, cpu_profile, require_authorized_qualification=False
            )
            owned_launches.append(cpu_launch)
            cpu_launch.await_ready_and_release()
            cpu_running_raw = _wait_for_worker_marker(cpu_launch, b"CAM1 WORKER RUNNING ")
            cpu_soft_raw = _wait_for_worker_marker(cpu_launch, b"CAM1 CPU SOFT ")
            if cpu_running_raw != b"cpu" or cpu_soft_raw != b"300":
                raise CamUnavailableError("CPU worker markers differ from exact profile")
            soft_seen_ns = time.monotonic_ns()
            cpu_receipt = cpu_launch.stop_and_receipt()
        finally:
            os.close(cpu_fd)
        if (
            not cpu_receipt.cleanup_confirmed
            or cpu_receipt.pid1_terminal_ns is None
            or cpu_receipt.pid1_terminal_ns <= soft_seen_ns
            or cpu_receipt.release_monotonic_ns is None
        ):
            raise CamUnavailableError("CPU 300/301 qualification oracle failed")
        add(
            "cpu-soft-hard",
            {
                "running_marker": cpu_running_raw.decode("ascii", errors="strict"),
                "soft_limit_marker": cpu_soft_raw.decode("ascii", errors="strict"),
                "soft_seen_monotonic_ns": soft_seen_ns,
                "receipt": raw_receipt(cpu_receipt),
            },
        )

        if tuple(item["probe"] for item in events) != CAM_MANDATORY_QUALIFICATION_PROBES:
            raise CamUnavailableError("mandatory qualification inventory incomplete")
        final_key = collect_qualification_key(profile)
        if final_key.digest != key.digest:
            raise CamUnavailableError("qualification key changed during probes")
        receipt = CamQualificationReceiptV1(
            key.digest,
            profile_digest(profile),
            protocol_digest(),
            True,
            tuple(events),
            False,
            os.getpid(),
            os.urandom(32).hex(),
        )
        _QUALIFICATION_RECEIPTS[key.digest] = receipt
        if not _qualification_authorized(receipt):
            _QUALIFICATION_RECEIPTS.pop(key.digest, None)
            raise CamUnavailableError("complete qualification receipt failed authorization")
        return receipt
    except BaseException as exc:
        _QUALIFICATION_RECEIPTS.pop(key.digest, None)
        cleanup_errors = []
        for owned in reversed(owned_launches):
            if owned._closed:
                continue
            try:
                owned._reject_and_dispose()
            except BaseException as cleanup_exc:
                cleanup_errors.append(repr(cleanup_exc))
        if cleanup_errors:
            exc.add_note(f"qualification cleanup errors: {cleanup_errors}")
        raise


# Import/dependency-closure evidence depends on this declaration remaining
# explicit.  The module is stdlib-only and intentionally exports no store or
# public-CAM adapter.
__all__ = [
    "CAM_CONTROL_MAX_BYTES",
    "CAM_MANDATORY_QUALIFICATION_PROBES",
    "CAM_MANIFEST_MAX_BYTES",
    "CAM_RESOURCE_V1",
    "CamCleanupOracle",
    "CamInputRefV1",
    "CamInputSourceV1",
    "CamLaunch",
    "CamLaunchReceiptV1",
    "CamOutputLimitError",
    "CamProfileV1",
    "CamProtocolError",
    "CamQualificationKey",
    "CamQualificationReceiptV1",
    "CamRequestManifestV1",
    "CamResourceV1",
    "CamRuntimeError",
    "CamUnavailableError",
    "ExactChildWait",
    "FileIdentity",
    "PidfdInfo",
    "ProcIdentity",
    "QualificationCache",
    "ReadyMessageV1",
    "StageValidation",
    "bind_process",
    "build_cam_bwrap_argv",
    "canonical_json_bytes",
    "collect_qualification_key",
    "configure_control_receiver",
    "fixed_bootstrap_rlimits",
    "launch_cam",
    "parse_manifest",
    "parse_progress",
    "parse_runtime_status",
    "pidfd_get_info",
    "pidfd_terminal",
    "profile_digest",
    "protocol_digest",
    "qualification_key_digest",
    "qualify_cam_runtime",
    "read_proc_identity",
    "recv_ready",
    "release_packet",
    "sealed_manifest_fd",
    "validate_staged_outputs",
    "verify_manifest_inputs",
]
