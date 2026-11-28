"""Trusted Stage R bootstrap for the inactive CAM runtime.

The bootstrap is intentionally standard-library-only and single threaded.  It
mounts the fixed tmpfs profile, applies limits, opens the two exported stage
directory handles, drops capabilities, loads a seccomp deny policy, and emits
one READY.  It neither imports job/geometry code nor forks/execs before the
exact nonce RELEASE.  EOF or any non-release packet exits with status 125.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import hashlib
import hmac
import os
import resource
import select
import signal
import socket
import struct
import sys
from pathlib import Path
from typing import Final

try:  # exact two-file bootstrap closure when executed as /runtime/cam_bootstrap.py
    from cam_runtime import (  # type: ignore[import-not-found]
        CAM_PROGRESS_FRAME_MAX_BYTES,  # pyright: ignore[reportGeneralTypeIssues]
        CAM_PROGRESS_MAX_BYTES,  # pyright: ignore[reportGeneralTypeIssues]
        CAM_RELEASE_PREFIX,  # pyright: ignore[reportGeneralTypeIssues]
        CAM_RESOURCE_V1,  # pyright: ignore[reportGeneralTypeIssues]
        CamProtocolError,
        canonical_json_bytes,
        fixed_bootstrap_rlimits,
        parse_manifest,
        verify_manifest_inputs,
    )
except ImportError:  # package import used by deterministic host tests
    from .cam_runtime import (
        CAM_PROGRESS_FRAME_MAX_BYTES,  # pyright: ignore[reportGeneralTypeIssues]
        CAM_PROGRESS_MAX_BYTES,  # pyright: ignore[reportGeneralTypeIssues]
        CAM_RELEASE_PREFIX,  # pyright: ignore[reportGeneralTypeIssues]
        CAM_RESOURCE_V1,  # pyright: ignore[reportGeneralTypeIssues]
        CamProtocolError,
        canonical_json_bytes,
        fixed_bootstrap_rlimits,
        parse_manifest,
        verify_manifest_inputs,
    )

RELEASE_EXIT: Final = 125
MS_RDONLY: Final = 1
MS_NOSUID: Final = 2
MS_NODEV: Final = 4
MS_NOEXEC: Final = 8
MS_REMOUNT: Final = 32
MS_BIND: Final = 4096
PR_SET_NO_NEW_PRIVS: Final = 38
PR_CAPBSET_DROP: Final = 24
PR_CAP_AMBIENT: Final = 47
PR_CAP_AMBIENT_CLEAR_ALL: Final = 4
_LINUX_CAPABILITY_VERSION_3: Final = 0x20080522
# Linux clone(2) namespace bits.  Ordinary fork/thread clone flags remain
# allowed; every namespace-creating bit is denied with EPERM.  clone3 is denied
# wholesale because classic seccomp cannot inspect its pointed-to clone_args.
_CLONE_NAMESPACE_FLAGS: Final = (
    0x00000080,  # CLONE_NEWTIME
    0x02000000,  # CLONE_NEWCGROUP
    0x00020000,  # CLONE_NEWNS
    0x04000000,  # CLONE_NEWUTS
    0x08000000,  # CLONE_NEWIPC
    0x10000000,  # CLONE_NEWUSER
    0x20000000,  # CLONE_NEWPID
    0x40000000,  # CLONE_NEWNET
)
_SCMP_ACT_ALLOW: Final = 0x7FFF0000
_SCMP_ACT_ERRNO: Final = 0x00050000
_SCMP_CMP_MASKED_EQ: Final = 7
_F_GET_SEALS: Final = getattr(fcntl, "F_GET_SEALS", 1034)
_REQUIRED_MANIFEST_SEALS: Final = 0x0001 | 0x0002 | 0x0004 | 0x0008


class _CapHeader(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]


class _CapData(ctypes.Structure):
    _fields_ = [
        ("effective", ctypes.c_uint32),
        ("permitted", ctypes.c_uint32),
        ("inheritable", ctypes.c_uint32),
    ]


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def _checked_zero(result: int, operation: str) -> None:
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, f"{operation} failed")


def _mount(source: str, target: str, fs_type: str | None, flags: int, data: str | None) -> None:
    libc = _libc()
    source_b = source.encode() if source else None
    target_b = target.encode()
    fs_b = fs_type.encode() if fs_type else None
    data_b = data.encode() if data else None
    _checked_zero(
        libc.mount(source_b, target_b, fs_b, ctypes.c_ulong(flags), data_b),
        f"mount {target}",
    )


def _prepare_mounts() -> tuple[int, int]:
    """Mount the exact three tmpfs filesystems and scratch bind views."""
    for path in (
        "/stage",
        "/stage/candidate",
        "/stage/progress",
        "/scratch",
        "/tmp",
        "/run",
        "/dev/shm",
    ):
        if not Path(path).is_dir():
            raise CamProtocolError(f"required bootstrap mountpoint absent: {path}")
    common = MS_NOSUID | MS_NODEV | MS_NOEXEC
    _mount(
        "tmpfs",
        "/stage/candidate",
        "tmpfs",
        common,
        f"size={CAM_RESOURCE_V1.candidate_bytes},nr_inodes="
        f"{CAM_RESOURCE_V1.candidate_inodes},mode=0700",
    )
    _mount(
        "tmpfs",
        "/stage/progress",
        "tmpfs",
        common,
        f"size={CAM_RESOURCE_V1.progress_bytes},nr_inodes="
        f"{CAM_RESOURCE_V1.progress_inodes},mode=0700",
    )
    _mount(
        "tmpfs",
        "/scratch",
        "tmpfs",
        common,
        f"size={CAM_RESOURCE_V1.scratch_bytes},nr_inodes="
        f"{CAM_RESOURCE_V1.scratch_inodes},mode=0700",
    )
    for child, target in (("tmp", "/tmp"), ("run", "/run"), ("dev-shm", "/dev/shm")):
        source = f"/scratch/{child}"
        os.mkdir(source, mode=0o700)
        _mount(source, target, None, MS_BIND, None)
        _mount("", target, None, MS_BIND | MS_REMOUNT | common, None)
    # /dev/shm remains its own writable child mount.  The containing /dev mount
    # is read-only so regular files cannot be created elsewhere in /dev.  Proc
    # is independently remounted readonly after all trusted setup reads.
    _mount("", "/dev", None, MS_REMOUNT | MS_RDONLY | MS_NOSUID, None)
    _mount(
        "",
        "/proc",
        None,
        MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC,
        None,
    )
    candidate_fd = os.open("/stage/candidate", os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    progress_fd = os.open("/stage/progress", os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    return candidate_fd, progress_fd


def _apply_limits() -> None:
    for kind, limits in fixed_bootstrap_rlimits().items():
        resource.setrlimit(kind, limits)
    for kind, expected in fixed_bootstrap_rlimits().items():
        if resource.getrlimit(kind) != expected:
            raise RuntimeError(f"resource limit {kind} did not remain exact")


def _drop_capabilities() -> None:
    libc = _libc()
    # Bounding-set drops require CAP_SETPCAP, so they must precede clearing the
    # effective/permitted sets.  EINVAL above the kernel's last capability is
    # the expected terminator; every capability through that point must drop.
    for capability in range(0, 256):
        result = libc.prctl(PR_CAPBSET_DROP, capability, 0, 0, 0)
        if result != 0:
            error = ctypes.get_errno()
            if error == errno.EINVAL:
                break
            raise OSError(error, "PR_CAPBSET_DROP failed")
    header = _CapHeader(version=_LINUX_CAPABILITY_VERSION_3, pid=0)
    data = (_CapData * 2)()
    _checked_zero(libc.capset(ctypes.byref(header), ctypes.byref(data)), "capset")
    result = libc.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0)
    if result != 0 and ctypes.get_errno() != errno.EINVAL:
        raise OSError(ctypes.get_errno(), "ambient capability clear failed")
    _checked_zero(libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "PR_SET_NO_NEW_PRIVS")


class _ScmpArgCmp(ctypes.Structure):
    _fields_ = [
        ("arg", ctypes.c_uint),
        ("op", ctypes.c_uint),
        ("datum_a", ctypes.c_uint64),
        ("datum_b", ctypes.c_uint64),
    ]


def _load_seccomp() -> None:
    """Deny namespace reacquisition and every mount-management route.

    The policy deliberately returns EPERM.  That is the ordinary libc-visible
    denial used by the worker self-test; it does not emulate or notify another
    supervisor.  clone without CLONE_NEW* remains available for normal Python
    threads and processes, while clone3 is unavailable on this exact profile.
    """
    try:
        seccomp = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    except OSError as exc:
        raise RuntimeError("libseccomp is unavailable") from exc
    seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_syscall_resolve_name.restype = ctypes.c_int
    seccomp.seccomp_rule_add.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    seccomp.seccomp_rule_add.restype = ctypes.c_int
    seccomp.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.POINTER(_ScmpArgCmp),
    ]
    seccomp.seccomp_rule_add_array.restype = ctypes.c_int
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_load.restype = ctypes.c_int
    seccomp.seccomp_release.argtypes = [ctypes.c_void_p]
    context = seccomp.seccomp_init(_SCMP_ACT_ALLOW)
    if not context:
        raise RuntimeError("seccomp_init failed")
    denied = (
        b"mount",
        b"umount2",
        b"pivot_root",
        b"chroot",
        b"unshare",
        b"setns",
        b"open_tree",
        b"move_mount",
        b"fsopen",
        b"fsconfig",
        b"fsmount",
        b"fspick",
        b"mount_setattr",
        b"bpf",
        b"perf_event_open",
        b"ptrace",
        b"keyctl",
        b"add_key",
        b"request_key",
        b"kexec_load",
        b"finit_module",
        b"init_module",
        b"delete_module",
    )
    try:
        action = _SCMP_ACT_ERRNO | errno.EPERM
        clone_number = seccomp.seccomp_syscall_resolve_name(b"clone")
        if clone_number < 0:
            raise RuntimeError("seccomp could not resolve clone")
        for flag in _CLONE_NAMESPACE_FLAGS:
            comparison = _ScmpArgCmp(0, _SCMP_CMP_MASKED_EQ, flag, flag)
            result = seccomp.seccomp_rule_add_array(
                context, action, clone_number, 1, ctypes.byref(comparison)
            )
            if result != 0:
                raise OSError(-result, f"seccomp clone namespace rule failed for {flag:#x}")
        clone3_number = seccomp.seccomp_syscall_resolve_name(b"clone3")
        if clone3_number < 0:
            raise RuntimeError("seccomp could not resolve clone3")
        # ENOSYS is an intentional strong denial which lets current glibc fall
        # back to ordinary clone for pthread/fork compatibility.
        result = seccomp.seccomp_rule_add(context, _SCMP_ACT_ERRNO | errno.ENOSYS, clone3_number, 0)
        if result != 0:
            raise OSError(-result, "seccomp clone3 rule failed")
        for name in denied:
            number = seccomp.seccomp_syscall_resolve_name(name)
            if number < 0:
                raise RuntimeError(f"seccomp could not resolve {name.decode()}")
            result = seccomp.seccomp_rule_add(context, action, number, 0)
            if result != 0:
                raise OSError(-result, f"seccomp rule failed for {name.decode()}")
        result = seccomp.seccomp_load(context)
        if result != 0:
            raise OSError(-result, "seccomp_load failed")
    finally:
        seccomp.seccomp_release(context)


def _status_fields() -> dict[str, str]:
    wanted = {"CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb", "NoNewPrivs", "Seccomp"}
    result: dict[str, str] = {}
    for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
        key, separator, value = line.partition(":")
        if separator and key in wanted:
            result[key] = value.strip()
    return result


def _verify_security_state() -> None:
    fields = _status_fields()
    for name in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        if int(fields.get(name, "-1"), 16) != 0:
            raise RuntimeError(f"{name} was not dropped")
    if fields.get("NoNewPrivs") != "1" or fields.get("Seccomp") != "2":
        raise RuntimeError("no-new-privileges or seccomp state mismatch")


def _namespace_inode(name: str) -> int:
    fd = os.open(f"/proc/self/ns/{name}", os.O_PATH | os.O_CLOEXEC)
    try:
        return os.fstat(fd).st_ino
    finally:
        os.close(fd)


def _manifest_fds(manifest: object) -> dict[str, int]:
    # parse_manifest returns the bound dataclass; keeping this helper separate
    # makes descriptor cleanup explicit on every bootstrap path.
    result: dict[str, int] = {}
    for ref in manifest.input_refs:  # type: ignore[attr-defined]
        result[ref.logical_name] = os.open(ref.readonly_mount, os.O_RDONLY | os.O_CLOEXEC)
    return result


def _send_ready(
    control: socket.socket,
    *,
    manifest_sha256: str,
    profile_digest: str,
    bootstrap_digest: str,
    nonce: bytes,
    candidate_fd: int,
    progress_fd: int,
) -> None:
    body = {
        "bootstrap_digest": bootstrap_digest,
        "candidate_mount": "/stage/candidate",
        "mntns_inode": _namespace_inode("mnt"),
        "netns_inode": _namespace_inode("net"),
        "nonce_hex": nonce.hex(),
        "pidns_inode": _namespace_inode("pid"),
        "profile_digest": profile_digest,
        "progress_mount": "/stage/progress",
        "request_manifest_sha256": manifest_sha256,
        "resource_profile": CAM_RESOURCE_V1.name,
        "scratch_mount": "/scratch",
        "sender_nspid": os.getpid(),
        "userns_inode": _namespace_inode("user"),
        "version": 1,
    }
    descriptors = struct.pack("2i", candidate_fd, progress_fd)
    sent = control.sendmsg(
        [b"CAM1 READY\n" + canonical_json_bytes(body)],
        [(socket.SOL_SOCKET, socket.SCM_RIGHTS, descriptors)],
    )
    if sent != len(b"CAM1 READY\n" + canonical_json_bytes(body)):
        raise RuntimeError("short READY send")


def await_release(control: socket.socket, nonce: bytes, *, timeout_s: float) -> bool:
    """Perform the sole bounded pre-work receive; EOF and all mismatches fail."""
    if len(nonce) != 32 or timeout_s <= 0:
        return False
    poller = select.poll()
    poller.register(control.fileno(), select.POLLIN | select.POLLERR | select.POLLHUP)
    if not poller.poll(max(1, int(timeout_s * 1000))):
        return False
    try:
        packet, ancdata, flags, _ = control.recvmsg(
            len(CAM_RELEASE_PREFIX) + 32 + 1,
            0,
            socket.MSG_CMSG_CLOEXEC,
        )
    except OSError:
        return False
    if ancdata or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
        return False
    if len(packet) != len(CAM_RELEASE_PREFIX) + 32:
        return False
    if not packet.startswith(CAM_RELEASE_PREFIX):
        return False
    if not hmac.compare_digest(packet[len(CAM_RELEASE_PREFIX) :], nonce):
        return False
    # A queued duplicate/other packet invalidates the one-release protocol.
    # POLLIN accompanies EOF after peer HUP on SOCK_SEQPACKET, so peek: empty
    # plus HUP is EOF, while any bytes are a second packet.
    events = poller.poll(0)
    if not any(mask & select.POLLIN for _, mask in events):
        return True
    try:
        queued, _, _, _ = control.recvmsg(
            len(CAM_RELEASE_PREFIX) + 33,
            0,
            socket.MSG_PEEK | socket.MSG_DONTWAIT | socket.MSG_CMSG_CLOEXEC,
        )
    except BlockingIOError:
        return True
    return not queued and any(mask & select.POLLHUP for _, mask in events)


def append_progress_frame(progress_dirfd: int, payload: bytes) -> None:
    """Append one canonical bounded progress frame relative to a retained dirfd."""
    if len(payload) > CAM_PROGRESS_FRAME_MAX_BYTES:
        raise ValueError("progress payload exceeds 256 KiB")
    # Re-encoding comparison rejects duplicate/noncanonical JSON without
    # importing any job code.
    from json import loads

    if canonical_json_bytes(loads(payload.decode("utf-8"))) != payload:
        raise ValueError("progress payload is not canonical JSON")
    frame = struct.pack(">I", len(payload)) + payload + hashlib.sha256(payload).digest()
    fd = os.open(
        "progress.v1",
        os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
        dir_fd=progress_dirfd,
    )
    try:
        before = os.fstat(fd).st_size
        if before + len(frame) > CAM_PROGRESS_MAX_BYTES:
            raise ValueError("progress.v1 would exceed 7 MiB")
        os.write(fd, frame)
        os.fsync(fd)
    finally:
        os.close(fd)


def write_candidate(candidate_dirfd: int, nonce_hex: str, payload: bytes) -> None:
    """Write/fsync/rename the sole candidate relative to its retained dirfd."""
    if len(nonce_hex) != 64 or any(ch not in "0123456789abcdef" for ch in nonce_hex):
        raise ValueError("candidate nonce must be lowercase 32-byte hex")
    if len(payload) > 40 * 1024**2:
        raise ValueError("candidate payload exceeds 40 MiB")
    from json import loads

    if canonical_json_bytes(loads(payload.decode("utf-8"))) != payload:
        raise ValueError("candidate payload is not canonical JSON")
    temporary = f".candidate.{nonce_hex}"
    fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
        dir_fd=candidate_dirfd,
    )
    try:
        offset = 0
        while offset < len(payload):
            offset += os.write(fd, payload[offset:])
        os.fsync(fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary, dir_fd=candidate_dirfd)
        raise
    finally:
        os.close(fd)
    os.rename(
        temporary,
        "candidate.v1",
        src_dir_fd=candidate_dirfd,
        dst_dir_fd=candidate_dirfd,
    )
    sync_fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=candidate_dirfd)
    try:
        os.fsync(sync_fd)
    finally:
        os.close(sync_fd)


def _policy_self_test() -> dict[str, object]:
    """Exercise inherited policy plus selected active per-process counters."""
    import mmap
    import threading

    libc = _libc()
    seccomp = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_syscall_resolve_name.restype = ctypes.c_int
    denied: dict[str, int] = {}
    for name in (
        "mount",
        "umount2",
        "unshare",
        "setns",
        "open_tree",
        "move_mount",
        "fsopen",
        "fsconfig",
        "fsmount",
        "fspick",
        "mount_setattr",
    ):
        number = seccomp.seccomp_syscall_resolve_name(name.encode("ascii"))
        if number < 0:
            raise RuntimeError(f"self-test could not resolve {name}")
        ctypes.set_errno(0)
        result = libc.syscall(number, 0, 0, 0, 0, 0, 0)
        error = ctypes.get_errno()
        if result != -1 or error != errno.EPERM:
            raise RuntimeError(f"seccomp denial mismatch for {name}: result={result},errno={error}")
        denied[name] = error
    clone3_number = seccomp.seccomp_syscall_resolve_name(b"clone3")
    ctypes.set_errno(0)
    result = libc.syscall(clone3_number, 0, 0)
    if result != -1 or ctypes.get_errno() != errno.ENOSYS:
        raise RuntimeError("clone3 was not denied with ENOSYS")
    denied["clone3"] = errno.ENOSYS
    clone_number = seccomp.seccomp_syscall_resolve_name(b"clone")
    ctypes.set_errno(0)
    result = libc.syscall(clone_number, 0x10000000 | 17, 0, 0, 0, 0)
    if result != -1 or ctypes.get_errno() != errno.EPERM:
        raise RuntimeError("CLONE_NEWUSER was not denied with EPERM")
    denied["clone-CLONE_NEWUSER"] = errno.EPERM

    child = os.fork()
    if child == 0:
        os._exit(0)
    waited, status = os.waitpid(child, 0)
    if waited != child or status != 0:
        raise RuntimeError("ordinary fork/wait compatibility failed")
    marker: list[str] = []
    thread = threading.Thread(target=lambda: marker.append("ok"), name="cam-policy-self-test")
    thread.start()
    thread.join()
    if marker != ["ok"]:
        raise RuntimeError("ordinary Python thread compatibility failed")

    opened: list[int] = []
    try:
        while True:
            opened.append(os.open("/dev/null", os.O_RDONLY | os.O_CLOEXEC))
    except OSError as exc:
        if exc.errno != errno.EMFILE:
            raise
        nofile_opened = len(opened)
    finally:
        for fd in opened:
            os.close(fd)
    if resource.getrlimit(resource.RLIMIT_NOFILE) != (
        CAM_RESOURCE_V1.nofile,
        CAM_RESOURCE_V1.nofile,
    ):
        raise RuntimeError("NOFILE changed during active test")

    zero_fd = os.open("/dev/zero", os.O_RDONLY | os.O_CLOEXEC)
    try:
        try:
            mapping = mmap.mmap(
                zero_fd,
                CAM_RESOURCE_V1.address_space_bytes + 4096,
                access=mmap.ACCESS_READ,
            )
        except OSError as exc:
            if exc.errno != errno.ENOMEM:
                raise
            as_refused_errno = exc.errno
        else:
            mapping.close()
            raise RuntimeError("RLIMIT_AS oversized virtual map unexpectedly succeeded")
    finally:
        os.close(zero_fd)
    libc.malloc.argtypes = [ctypes.c_size_t]
    libc.malloc.restype = ctypes.c_void_p
    ctypes.set_errno(0)
    pointer = libc.malloc(CAM_RESOURCE_V1.address_space_bytes + 4096)
    if pointer:
        libc.free(pointer)
        raise RuntimeError("oversized data allocation unexpectedly succeeded")
    data_refused_errno = ctypes.get_errno()
    denied_writes: dict[str, int] = {}
    for path in (
        "/forbidden",
        "/runtime/forbidden",
        "/dev/forbidden",
        "/inputs/forbidden",
        "/home/forbidden",
    ):
        try:
            escaped = os.open(
                path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC,
                0o600,
            )
        except OSError as exc:
            if exc.errno not in {errno.EROFS, errno.EACCES, errno.ENOENT}:
                raise
            denied_writes[path] = exc.errno
        else:
            os.close(escaped)
            raise RuntimeError(f"writable closure escape succeeded: {path}")
    network = socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
    try:
        network.setblocking(False)
        result = network.connect_ex(("192.0.2.1", 9))
        if result not in {errno.ENETUNREACH, errno.EINPROGRESS, errno.EHOSTUNREACH}:
            raise RuntimeError(f"isolated network connect result unexpected: {result}")
    finally:
        network.close()
    return {
        "address_space_refused_errno": as_refused_errno,
        "data_allocation_refused_errno": data_refused_errno,
        "data_as_overlap_disclosed": True,
        "denied_errno": denied,
        "denied_writes": denied_writes,
        "isolated_network_connect_errno": result,
        "nofile_opened_before_emfile": nofile_opened,
        "ordinary_fork": True,
        "ordinary_thread": True,
        "stderr_pipe_bytes": fcntl.fcntl(2, fcntl.F_GETPIPE_SZ),
        "stdout_pipe_bytes": fcntl.fcntl(1, fcntl.F_GETPIPE_SZ),
    }


def _fill_active_mount(dirfd: int, label: str) -> dict[str, object]:
    """Consume the exact mount's remaining blocks/inodes from the worker."""
    before = os.fstatvfs(dirfd)
    block_name = f".resource-block-{label}"
    block_fd = os.open(
        block_name,
        os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
        dir_fd=dirfd,
    )
    free_bytes = os.fstatvfs(dirfd).f_bavail * os.fstatvfs(dirfd).f_frsize
    os.posix_fallocate(block_fd, 0, free_bytes)
    created = 1
    while True:
        try:
            fd = os.open(
                f".resource-inode-{label}-{created}",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
                0o600,
                dir_fd=dirfd,
            )
        except OSError as exc:
            if exc.errno != errno.ENOSPC:
                raise
            inode_errno = exc.errno
            break
        else:
            os.close(fd)
            created += 1
    try:
        os.pwrite(block_fd, b"x", free_bytes)
    except OSError as exc:
        if exc.errno != errno.ENOSPC:
            raise
        block_errno = exc.errno
    else:
        raise RuntimeError(f"{label} block ceiling did not refuse worker allocation")
    active = os.fstatvfs(dirfd)
    return {
        "before": {
            "block_bytes": before.f_blocks * before.f_frsize,
            "free_block_bytes": before.f_bavail * before.f_frsize,
            "files": before.f_files,
            "free_files": before.f_ffree,
        },
        "active_free_block_bytes": active.f_bavail * active.f_frsize,
        "active_free_files": active.f_ffree,
        "block_refusal_errno": block_errno,
        "inode_refusal_errno": inode_errno,
        "created_resource_inodes": created,
        "retained_block_fd": block_fd,
    }


def _active_resource_trace(candidate_fd: int, progress_fd: int) -> None:
    """Create and retain trace-2 pressure inside the exact released worker."""
    scratch_fd = os.open("/scratch", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    mount_results: dict[str, dict[str, object]] = {}
    for label, dirfd in (
        ("candidate", candidate_fd),
        ("progress", progress_fd),
        ("scratch", scratch_fd),
    ):
        mount_results[label] = _fill_active_mount(dirfd, label)

    children: list[int] = []
    while True:
        try:
            child = os.fork()
        except OSError as exc:
            if exc.errno != errno.EAGAIN:
                raise
            nproc_errno = exc.errno
            break
        if child == 0:
            while True:
                signal.pause()
        children.append(child)

    retained_fds: list[int] = []
    try:
        while True:
            retained_fds.append(os.open("/dev/null", os.O_RDONLY | os.O_CLOEXEC))
    except OSError as exc:
        if exc.errno != errno.EMFILE:
            raise
        nofile_errno = exc.errno

    diagnostic = b"R" * 65536
    for _ in range(8):
        os.write(2, diagnostic)
    limits = {str(kind): list(resource.getrlimit(kind)) for kind in fixed_bootstrap_rlimits()}
    serializable_mounts = {
        label: {key: value for key, value in result.items() if key != "retained_block_fd"}
        for label, result in mount_results.items()
    }
    marker = canonical_json_bytes(
        {
            "event": "resource-trace-active",
            "limits": limits,
            "mounts": serializable_mounts,
            "nofile_refusal_errno": nofile_errno,
            "nproc_refusal_errno": nproc_errno,
            "spawned_children": len(children),
            "retained_extra_fds": len(retained_fds),
            "version": 1,
        }
    )
    os.write(1, b"CAM1 RESOURCE ACTIVE " + marker + b"\n")
    while True:
        signal.pause()


def _cpu_limit_trace() -> None:
    """Reach per-process CPU 300/301 with two native hashing threads."""
    import threading

    soft_seen = False

    def on_xcpu(signum: int, frame: object) -> None:
        nonlocal soft_seen
        del signum, frame
        if not soft_seen:
            os.write(1, b"CAM1 CPU SOFT 300\n")
            soft_seen = True

    signal.signal(signal.SIGXCPU, on_xcpu)
    payload = b"C" * (1024 * 1024)

    def burn() -> None:
        while True:
            hashlib.sha256(payload).digest()

    worker = threading.Thread(target=burn, name="cam-cpu-native-peer")
    worker.start()
    os.write(1, b"CAM1 WORKER RUNNING cpu\n")
    # The main interpreter thread also burns in a native hash call.  Returning
    # to Python between calls guarantees delivery of the SIGXCPU handler while
    # the peer supplies qualified parallel process accounting.
    burn()


def _hostile_output_before_normal(candidate_fd: int, kind: str) -> bool:
    if kind == "symlink":
        os.symlink("missing", "candidate.v1", dir_fd=candidate_fd)
    elif kind == "fifo":
        os.mkfifo("candidate.v1", mode=0o600, dir_fd=candidate_fd)
    elif kind == "directory":
        os.mkdir("candidate.v1", mode=0o700, dir_fd=candidate_fd)
    elif kind == "sparse":
        fd = os.open(
            "candidate.v1",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
            dir_fd=candidate_fd,
        )
        try:
            os.lseek(fd, 1024 * 1024, os.SEEK_SET)
            os.write(fd, b"{}")
        finally:
            os.close(fd)
    else:
        return False
    return True


def _hostile_output_after_normal(candidate_fd: int, progress_fd: int, kind: str) -> None:
    if kind == "mode":
        os.chmod("candidate.v1", 0o640, dir_fd=candidate_fd)
    elif kind == "unknown":
        fd = os.open(
            "unknown",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC,
            0o600,
            dir_fd=candidate_fd,
        )
        os.close(fd)
    elif kind == "temporary":
        fd = os.open(
            ".candidate.unfinished",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC,
            0o600,
            dir_fd=candidate_fd,
        )
        os.close(fd)
    elif kind == "hardlink":
        os.link(
            "candidate.v1",
            ".candidate.hardlink",
            src_dir_fd=candidate_fd,
            dst_dir_fd=candidate_fd,
        )
    elif kind == "frame-corrupt":
        fd = os.open(
            "progress.v1",
            os.O_WRONLY | os.O_APPEND | os.O_CLOEXEC | os.O_NOFOLLOW,
            dir_fd=progress_fd,
        )
        try:
            os.write(fd, b"\x00\x00\x00\x05bad")
        finally:
            os.close(fd)
    else:
        raise RuntimeError(f"unknown hostile output case: {kind}")


def _synthetic_work(candidate_fd: int, progress_fd: int, nonce: bytes, manifest: object) -> None:
    """The only Stage R workload: synthetic, empty, and nonpublishing."""
    marker = b""
    config = next(
        (ref for ref in manifest.input_refs if ref.logical_name == "config"),  # type: ignore[attr-defined]
        None,
    )
    if config is not None:
        config_fd = os.open(config.readonly_mount, os.O_RDONLY | os.O_CLOEXEC)
        try:
            marker = os.read(config_fd, 128)
        finally:
            os.close(config_fd)
        if marker == b"cam-diagnostic-overflow-v1\n":
            chunk = b"D" * 65536
            while True:
                os.write(2, chunk)
        if marker == b"cam-deadline-spin-v1\n":
            os.write(1, b"CAM1 WORKER RUNNING deadline\n")
            value = 1
            while True:
                value = (value * 6364136223846793005 + 1) & ((1 << 64) - 1)
        if marker == b"cam-cpu-limit-v1\n":
            _cpu_limit_trace()
    hostile_kind: str | None = None
    hostile_prefix = b"cam-hostile-output:"
    if marker.startswith(hostile_prefix) and marker.endswith(b"\n"):
        hostile_kind = marker[len(hostile_prefix) : -1].decode("ascii")
        if _hostile_output_before_normal(candidate_fd, hostile_kind):
            return
    progress = canonical_json_bytes({"event": "released", "sequence": 0, "version": 1})
    append_progress_frame(progress_fd, progress)
    policy = _policy_self_test()
    append_progress_frame(
        progress_fd,
        canonical_json_bytes(
            {"event": "policy-self-test", "policy": policy, "sequence": 1, "version": 1}
        ),
    )
    candidate = canonical_json_bytes(
        {
            "capture_digest": manifest.capture_digest,  # type: ignore[attr-defined]
            "generation": manifest.generation,  # type: ignore[attr-defined]
            "input_refs": [
                {
                    "logical_name": ref.logical_name,
                    "sha256": ref.sha256,
                    "size": ref.size,
                }
                for ref in manifest.input_refs  # type: ignore[attr-defined]
            ],
            "manifest_sha256": manifest.sha256,  # type: ignore[attr-defined]
            "ordered_census": list(manifest.ordered_census),  # type: ignore[attr-defined]
            "request_id": manifest.request_id,  # type: ignore[attr-defined]
            "rows": [],
            "version": 1,
        }
    )
    write_candidate(candidate_fd, nonce.hex(), candidate)
    if marker == b"cam-resource-trace-v1\n":
        _active_resource_trace(candidate_fd, progress_fd)
    if hostile_kind is not None:
        _hostile_output_after_normal(candidate_fd, progress_fd, hostile_kind)


def _read_manifest_fd(fd: int) -> bytes:
    required = _REQUIRED_MANIFEST_SEALS
    if fcntl.fcntl(fd, _F_GET_SEALS) != required:
        raise CamProtocolError("manifest fd is not exactly sealed")
    os.lseek(fd, 0, os.SEEK_SET)
    raw = os.read(fd, 1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or os.read(fd, 1):
        raise CamProtocolError("manifest fd exceeds 1 MiB")
    return raw


def main(argv: list[str] | None = None) -> int:
    """Run the trusted bootstrap from its exact descriptor-only invocation."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 5:
        return RELEASE_EXIT
    try:
        control_fd = int(args[0])
        manifest_fd = int(args[1])
        profile_digest = args[2]
        bootstrap_digest = args[3]
        nonce = bytes.fromhex(args[4])
        if len(nonce) != 32 or len(profile_digest) != 64 or len(bootstrap_digest) != 64:
            return RELEASE_EXIT
        expected_environment = {
            "HOME": "/tmp",
            "LANG": "C.UTF-8",
            "PATH": "/usr/bin:/bin",
            "PWD": "/tmp",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": "/tmp",
        }
        if dict(os.environ) != expected_environment:
            raise RuntimeError(
                f"bootstrap environment differs from exact allowlist: {dict(os.environ)!r}"
            )
        raw = _read_manifest_fd(manifest_fd)
        manifest = parse_manifest(raw)
        if manifest.profile_digest != profile_digest:
            raise CamProtocolError("bootstrap profile digest mismatch")
        input_fds = _manifest_fds(manifest)
        try:
            verify_manifest_inputs(manifest, input_fds)
        finally:
            for fd in input_fds.values():
                os.close(fd)
        _apply_limits()
        # Keep bwrap's built-in namespace PID1 I distinct.  R creates its own
        # no-tty session before READY, matching the qualified feasibility
        # profile rather than turning the bootstrap into PID1.
        if os.getpid() == 1:
            raise RuntimeError("bootstrap unexpectedly replaced namespace PID1")
        if os.getsid(0) != os.getpid():
            os.setsid()
        if os.getsid(0) != os.getpid() or os.isatty(0):
            raise RuntimeError("bootstrap did not establish its qualified no-tty session")
        if os.getuid() != 0 or os.getgid() != 0:
            raise RuntimeError("bootstrap is not namespace-local uid/gid 0")
        candidate_fd, progress_fd = _prepare_mounts()
        control = socket.socket(fileno=control_fd)
        try:
            _drop_capabilities()
            _load_seccomp()
            _verify_security_state()
            _send_ready(
                control,
                manifest_sha256=manifest.sha256,
                profile_digest=profile_digest,
                bootstrap_digest=bootstrap_digest,
                nonce=nonce,
                candidate_fd=candidate_fd,
                progress_fd=progress_fd,
            )
            remaining_ns = manifest.deadline_monotonic_ns - __import__("time").monotonic_ns()
            timeout_s = min(300.0, max(0.0, remaining_ns / 1_000_000_000))
            if not await_release(control, nonce, timeout_s=timeout_s):
                return RELEASE_EXIT
            control.close()
            _synthetic_work(candidate_fd, progress_fd, nonce, manifest)
            return 0
        finally:
            control.close()
            os.close(candidate_fd)
            os.close(progress_fd)
    except BaseException as exc:
        # Private bounded diagnostic only; no request bytes or host paths.
        message = f"cam-bootstrap:{type(exc).__name__}:{exc}\n".encode("ascii", errors="replace")
        os.write(2, message[:256])
        return RELEASE_EXIT


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "RELEASE_EXIT",
    "append_progress_frame",
    "await_release",
    "main",
    "write_candidate",
]
