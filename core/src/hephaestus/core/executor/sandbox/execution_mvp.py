# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Opt-in local execution controller. No legacy runtime import or default integration.

Requires the distro /usr/bin/python3 with dbus-python. The controller starts no
subprocess: StartTransientUnit passes bounded pipes directly to the user manager.
"""

from __future__ import annotations

import argparse
import base64
import errno
import fcntl
import importlib
import json
import os
import re
import selectors
import stat
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .execution_mvp_protocol import (
    ERROR_MAX,
    INPUT_MAX,
    OUTPUT_MAX,
    Profile,
    canonical,
    digest,
    geometry,
    request,
    validate_result,
)

PREFIX = "heph-exec-mvp-"
IFACE = "org.freedesktop.systemd1"
CGROOT = Path("/sys/fs/cgroup")
DEFAULT_PROFILE = Profile()


class Unavailable(RuntimeError):
    """Platform cannot safely admit a job."""


class Unknown(RuntimeError):
    """Identity/manager/cleanup uncertainty; quarantine, never publish/retry."""


def private_dir(path: Path) -> Path:
    path = path.absolute()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError(f"directory must be owned, nonsymlink and mode 0700: {path}")
    if path.resolve() != path:
        raise ValueError("symlink directory components forbidden")
    return path


def save(path: Path, value: object) -> None:
    """Private create-only evidence, atomically visible and fsynced before use."""
    temp = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".pending")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(canonical(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, path, follow_symlinks=False)
        directory = os.open(path.parent, os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temp.unlink(missing_ok=True)


def plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, bytes)):
        return [plain(v) for v in value]
    # dbus scalar subclasses retain JSON-compatible integer/string behaviour.
    return value


class Manager:
    """One private, reference-owning bus connection; never passed into the job."""

    def __init__(self) -> None:
        self.bus: Any = None
        try:
            dbus: Any = importlib.import_module("dbus")
            self.d: Any = dbus
            self.bus = dbus.bus.BusConnection(f"unix:path=/run/user/{os.getuid()}/bus")
            obj = self.bus.get_object(IFACE, "/org/freedesktop/systemd1", introspect=False)
            self.api = dbus.Interface(obj, IFACE + ".Manager")
            self.owner = str(self.bus.get_name_owner(IFACE))
        except Exception as exc:
            if self.bus is not None:
                self.bus.close()
            raise Unavailable(f"systemd user manager/dbus-python unavailable: {exc}") from exc

    def call(self, method: str, *args: Any) -> Any:
        try:
            if str(self.bus.get_name_owner(IFACE)) != self.owner:
                raise Unknown("manager owner changed")
            return getattr(self.api, method)(*args, timeout=3)
        except Exception as exc:
            raise Unknown(f"manager {method}: {exc}") from exc

    def outstanding(self) -> list[str]:
        return [str(row[0]) for row in self.call("ListUnits") if str(row[0]).startswith(PREFIX)]

    def show(self, name: str) -> dict[str, Any]:
        path = self.call("GetUnit", name)
        try:
            obj = self.bus.get_object(IFACE, path, introspect=False)
            props = self.d.Interface(obj, "org.freedesktop.DBus.Properties")
            result = {}
            for iface in ("Unit", "Service"):
                result.update(plain(props.GetAll(IFACE + "." + iface, timeout=3)))
            if str(self.bus.get_name_owner(IFACE)) != self.owner:
                raise Unknown("manager changed during query")
            result["InvocationID"] = bytes(result["InvocationID"]).hex()
            # Keep only bounded, lifecycle/resource relevant facts in evidence.
            keys = [
                "Id",
                "InvocationID",
                "ActiveState",
                "SubState",
                "LoadState",
                "ControlGroup",
                "ControlGroupId",
                "MainPID",
                "ControlPID",
                "ExecMainCode",
                "ExecMainStatus",
                "Result",
                "Delegate",
                "Restart",
                "KillMode",
                "SendSIGKILL",
                "RuntimeMaxUSec",
                "TimeoutStopUSec",
                "TasksMax",
                "MemoryMax",
                "MemorySwapMax",
                "CPUQuotaPerSecUSec",
                "ExitType",
                "Type",
                "CollectMode",
                "NRestarts",
                "NoNewPrivileges",
                "OOMPolicy",
                "OOMKills",
            ]
            return {key: result[key] for key in keys}
        except Exception as exc:
            raise Unknown(f"unit properties unavailable: {exc}") from exc

    def start(self, name: str, argv: list[str], profile: Profile, fds: tuple[int, int, int]):
        d = self.d
        # Clear manager-inherited environment without reading credential-bearing
        # values. env execs bwrap INSIDE the already-created service cgroup.
        argv = ["/usr/bin/env", "-i", "PATH=/usr/bin", "LANG=C", "LC_ALL=C", *argv]
        props = {
            "Description": d.String("Hephaestus opt-in execution MVP"),
            "Type": d.String("exec"),
            "ExitType": d.String("cgroup"),
            "AddRef": d.Boolean(True),
            "CollectMode": d.String("inactive"),
            "Restart": d.String("no"),
            "Delegate": d.Boolean(False),
            "KillMode": d.String("control-group"),
            "SendSIGKILL": d.Boolean(True),
            "RuntimeMaxUSec": d.UInt64(profile.seconds * 1000000),
            "TimeoutStartUSec": d.UInt64(5000000),
            "TimeoutStopUSec": d.UInt64(2000000),
            "MemoryMax": d.UInt64(profile.memory),
            "MemorySwapMax": d.UInt64(0),
            "TasksMax": d.UInt64(profile.tasks),
            "CPUQuotaPerSecUSec": d.UInt64(profile.cpu_percent * 10000),
            "MemoryAccounting": d.Boolean(True),
            "TasksAccounting": d.Boolean(True),
            "CPUAccounting": d.Boolean(True),
            "OOMPolicy": d.String("kill"),
            "NoNewPrivileges": d.Boolean(True),
            "LimitCORE": d.UInt64(0),
            "LimitCORESoft": d.UInt64(0),
            "LimitNOFILE": d.UInt64(128),
            "LimitNOFILESoft": d.UInt64(128),
            "UMask": d.UInt32(0o077),
            "WorkingDirectory": d.String("/"),
            "ExecStart": d.Array(
                [(argv[0], d.Array(argv, signature="s"), False)], signature="(sasb)"
            ),
            "Environment": d.Array(["PATH=/usr/bin", "LANG=C", "LC_ALL=C"], signature="s"),
        }
        props["UnsetEnvironment"] = d.Array(
            ["LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "PYTHONPATH", "PYTHONHOME"], signature="s"
        )
        for key, fd in zip(
            (
                "StandardInputFileDescriptor",
                "StandardOutputFileDescriptor",
                "StandardErrorFileDescriptor",
            ),
            fds,
            strict=True,
        ):
            props[key] = d.types.UnixFd(fd)
        self.call(
            "StartTransientUnit",
            name,
            "fail",
            d.Array(list(props.items()), signature="(sv)"),
            d.Array([], signature="(sa(sv))"),
        )

    def close(self) -> None:
        self.bus.close()


def headroom(profile: Profile) -> dict[str, Any]:
    """Fresh host and all manager ancestors; conservative admission, not a reservation."""
    mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    available = int(mem["MemAvailable"].split()[0]) * 1024
    if available < profile.memory * 2 + 512 * 1024**2:
        raise Unavailable("insufficient fresh host memory headroom")
    base = CGROOT / f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"
    facts: dict[str, Any] = {"host_available": available, "ancestors": {}}
    for path in (base, *base.parents):
        if path == CGROOT.parent:
            break
        item = {}
        for resource, required in (("memory", profile.memory * 2), ("pids", profile.tasks + 32)):
            limit_path = path / f"{resource}.max"
            if limit_path.exists():
                maximum = limit_path.read_text().strip()
                current = int((path / f"{resource}.current").read_text())
                item[resource] = {"max": maximum, "current": current}
                if maximum != "max" and int(maximum) - current < required:
                    raise Unavailable(f"insufficient {resource} headroom: {path}")
        facts["ancestors"][str(path)] = item
        if path == CGROOT:
            break
    if not {"memory", "pids", "cpu"} <= set((base / "cgroup.controllers").read_text().split()):
        raise Unavailable("manager lacks memory/pids/cpu controllers")
    return facts


def pressure_snapshot() -> dict[str, Any]:
    """Monotonic hierarchical counter veto, not a shared admission/resource cap.

    systemd removes empty service cgroups before the terminal query. A sampled
    local counter can therefore miss a fast, caught EAGAIN/OOM. The persistent
    manager ancestor's hierarchical counters cannot miss it. Unrelated desktop
    pressure can cause a conservative false refusal, never a false success.
    """
    mounts = Path("/proc/self/mountinfo").read_text()
    if "pids_localevents" in mounts:
        raise Unavailable("hierarchical pids.events required (no pids_localevents)")
    path = CGROOT / f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"
    if not (path / "pids.events.local").is_file():
        raise Unavailable("kernel lacks distinguishable hierarchical pids events")
    counters: dict[str, Any] = {"inode": path.stat().st_ino}
    for name in ("pids.events", "memory.events"):
        counters[name] = {
            k: int(v) for k, v in (line.split() for line in (path / name).read_text().splitlines())
        }
    return counters


def snapshot(jobdir: Path, actor: bytes | None) -> tuple[Path, str]:
    """Copy an exact narrow pure-Python closure; no project/home bind or package init."""
    here = Path(__file__).resolve().parent
    core = here.parents[1]
    repo = core.parents[3]
    sources = {
        "execution_mvp_protocol.py": here / "execution_mvp_protocol.py",
        "execution_mvp_worker.py": here / "execution_mvp_worker.py",
        "hephaestus/core/cam_text.py": core / "cam_text.py",
        "hephaestus/core/cutfile.py": core / "cutfile.py",
        "hephaestus/geom/toolpath.py": core.parent / "geom/toolpath.py",
        "opstore/types.py": repo / "opstore/src/opstore/types.py",
    }
    root = jobdir / "source"
    root.mkdir(mode=0o700)
    manifest = {}
    for name, source in sources.items():
        data = source.read_bytes()
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o400)
        manifest[name] = digest(data)
    if actor is not None:
        (root / "actor.py").write_bytes(actor)
        (root / "actor.py").chmod(0o400)
        manifest["actor.py"] = digest(actor)
    save(jobdir / "sources.json", manifest)
    return root, digest(canonical(manifest))


def sandbox(source: Path, actor: bool) -> list[str]:
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    if Path(sys.executable).resolve() != Path("/usr/bin/python3").resolve():
        raise Unavailable("use distro /usr/bin/python3 with dbus-python, not a venv")
    libs = [
        f"lib{version}.so.1.0",
        "libc.so.6",
        "libm.so.6",
        "libcrypto.so.3",
        "libz.so.1",
        "libbz2.so.1.0",
        "liblzma.so.5",
        "libffi.so.8",
        "ld-linux-x86-64.so.2",
    ]
    argv = [
        "/usr/bin/bwrap",
        "--unshare-all",
        "--unshare-user",
        "--unshare-cgroup",
        "--disable-userns",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/bin",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--setenv",
        "XDG_RUNTIME_DIR",
        "/tmp",
        "--setenv",
        "LANG",
        "C",
        "--size",
        "1048576",
        "--tmpfs",
        "/",
        "--dir",
        "/usr/bin",
        "--dir",
        "/usr/lib",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib",
        "/lib64",
    ]
    for lib in libs:
        path = Path("/usr/lib") / lib
        if not path.is_file():
            raise Unavailable(f"unsupported distro runtime closure: missing {path}")
        argv += ["--ro-bind", str(path.resolve()), str(path)]
    argv += [
        "--ro-bind",
        "/usr/bin/python3",
        "/usr/bin/python3",
        "--ro-bind",
        f"/usr/lib/{version}",
        f"/usr/lib/{version}",
        "--size",
        "4096",
        "--tmpfs",
        f"/usr/lib/{version}/site-packages",
        "--remount-ro",
        f"/usr/lib/{version}/site-packages",
        "--ro-bind",
        str(source),
        "/app",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        "8388608",
        "--tmpfs",
        "/tmp",
        "--remount-ro",
        "/",
        "--chdir",
        "/tmp",
        "--",
        "/usr/bin/python3",
        "-I",
        "-S",
        "-B",
        "/app/actor.py" if actor else "/app/execution_mvp_worker.py",
    ]
    return argv


def check_identity(facts: dict[str, Any], name: str, initial: dict[str, Any] | None = None) -> None:
    if (
        facts["Id"] != name
        or facts["LoadState"] != "loaded"
        or not re.fullmatch(r"[0-9a-f]{32}", facts["InvocationID"])
        or facts["InvocationID"] == "0" * 32
    ):
        raise Unknown("unit identity unavailable")
    if initial is not None and facts["InvocationID"] != initial["InvocationID"]:
        raise Unknown("unit invocation changed")
    if (
        initial is not None
        and facts["ControlGroup"]
        and (
            facts["ControlGroup"] != initial["ControlGroup"]
            or facts["ControlGroupId"] != initial["ControlGroupId"]
        )
    ):
        raise Unknown("cgroup identity changed")


def verify_policy(facts: dict[str, Any], profile: Profile, name: str) -> Path:
    check_identity(facts, name)
    expected = {
        "Delegate": False,
        "Restart": "no",
        "KillMode": "control-group",
        "SendSIGKILL": True,
        "RuntimeMaxUSec": profile.seconds * 1000000,
        "TimeoutStopUSec": 2000000,
        "MemoryMax": profile.memory,
        "MemorySwapMax": 0,
        "TasksMax": profile.tasks,
        "CPUQuotaPerSecUSec": profile.cpu_percent * 10000,
        "ExitType": "cgroup",
        "Type": "exec",
        "CollectMode": "inactive",
        "NoNewPrivileges": True,
        "OOMPolicy": "kill",
        "NRestarts": 0,
    }
    if any(facts[k] != v for k, v in expected.items()):
        raise Unknown("applied unit policy mismatch")
    cg = facts["ControlGroup"]
    prefix = f"/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/"
    if not cg.startswith(prefix) or Path(cg).name != name or ".." in Path(cg).parts:
        raise Unknown("unexpected service cgroup path")
    path = CGROOT / cg.lstrip("/")
    if path.stat().st_ino != facts["ControlGroupId"]:
        raise Unknown("cgroup inode/id mismatch")
    for file, value in (
        ("memory.max", profile.memory),
        ("memory.swap.max", 0),
        ("pids.max", profile.tasks),
    ):
        if (path / file).read_text().strip() != str(value):
            raise Unknown(f"kernel {file} mismatch")
    quota, period = (path / "cpu.max").read_text().split()
    if quota == "max" or int(quota) * 100 != int(period) * profile.cpu_percent:
        raise Unknown("kernel cpu.max mismatch")
    if (path / "cgroup.subtree_control").read_text().strip():
        raise Unknown("job unexpectedly has delegated controllers")
    return path


def confirmed(
    manager: Manager, name: str, initial: dict[str, Any], current: dict[str, Any], cg: Path
) -> bool:
    check_identity(current, name, initial)
    if current["ActiveState"] not in ("inactive", "failed"):
        return False
    if current["MainPID"] or current["ControlPID"] or manager.call("GetUnitProcesses", name):
        raise Unknown("terminal unit still has processes")
    if cg.exists():
        if cg.stat().st_ino != initial["ControlGroupId"]:
            raise Unknown("cgroup path reused")
        if "populated 0" not in (cg / "cgroup.events").read_text().splitlines():
            raise Unknown("terminal cgroup populated")
    elif current["ControlGroup"] or current["ControlGroupId"] not in (0, initial["ControlGroupId"]):
        raise Unknown("cgroup disappeared without manager confirmation")
    return True


def publish(output: Path, job: str, data: bytes) -> str:
    temp = output / ("." + job + ".pending")
    target = output / (job + ".json")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, target, follow_symlinks=False)  # atomic, EEXIST, no replacement
        directory = os.open(output, os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temp.unlink(missing_ok=True)
    return str(target)


def run(
    input_path: Path,
    output_dir: Path,
    state_dir: Path,
    profile: Profile = DEFAULT_PROFILE,
    *,
    _actor: bytes | None = None,
    _prepare: Any = None,
    _input_validator: Any = geometry,
    _result_validator: Any = validate_result,
    _started: float | None = None,
    _host_request: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one request synchronously; cancellation uses cancel(state, receipt job id).

    One sequential controller/state. Any unresolved prior intent blocks admission,
    including after restart. `_actor` is a trusted acceptance-test-only source seam.
    """
    profile.validate()
    state = private_dir(Path(state_dir))
    output = private_dir(Path(output_dir))
    lock = os.open(state / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    manager = None
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Unavailable("controller already active for this state") from exc
        if (state / "host-unknown.json").exists():
            raise Unavailable("unknown host acknowledgement quarantines admission")
        for old in state.glob("job-*"):
            receipt = old / "receipt.json"
            prior = json.loads(receipt.read_text()) if receipt.exists() else {}
            if prior.get("cleanup") != "confirmed" or prior.get("status") == "inconclusive":
                raise Unavailable(f"unresolved job quarantines admission: {old.name}")
        manager = Manager()
        if manager.outstanding():
            raise Unavailable("MVP unit remains; resolve its retained receipt before admission")
        room = headroom(profile)
        fd = os.open(input_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("input must be a regular nonsymlink file")
            data = b""
            while len(data) <= INPUT_MAX:
                chunk = os.read(fd, INPUT_MAX + 1 - len(data))
                if not chunk:
                    break
                data += chunk
        finally:
            os.close(fd)
        _input_validator(data)  # Invalid requests do not create unresolved job intents.
        job = uuid.uuid4().hex if _host_request is None else _host_request["job"]
        if type(job) is not str or not re.fullmatch(r"[0-9a-f]{32}", job):
            raise ValueError("invalid parent job identity")
        jobdir = state / ("job-" + job)
        jobdir.mkdir(mode=0o700)
        if _prepare is None:
            source, source_hash = snapshot(jobdir, _actor)
            req = request(data, job, profile, source_hash)
            argv = sandbox(source, _actor is not None)
        else:
            req, argv = _prepare(jobdir, job, profile, data)
        name = PREFIX + job + ".service"
        save(
            jobdir / "intent.json",
            {
                "unit": name,
                "request": req,
                "headroom": room,
                "profile": asdict(profile),
                "argv": argv,
                **({"host_request": _host_request} if _host_request is not None else {}),
            },
        )
        return _execute(
            manager, name, req, profile, argv, output, jobdir, _result_validator, _started
        )
    finally:
        if manager is not None:
            manager.close()
        os.close(lock)


def _execute(
    manager: Manager,
    name: str,
    req: dict[str, Any],
    profile: Profile,
    argv: list[str],
    output: Path,
    jobdir: Path,
    result_validator: Any = validate_result,
    request_started: float | None = None,
) -> dict[str, Any]:
    fds: set[int] = set()
    selector = selectors.DefaultSelector()
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    initial = None
    final = None
    cg = None
    submitted = False
    cleanup = False
    reason = None
    error = None
    counters: dict[str, str] = {}
    pressure = None
    stream_started = False
    startup_started = time.monotonic()
    started = startup_started if request_started is None else request_started
    stop_at = None

    def pipe():
        pair = os.pipe2(os.O_CLOEXEC)
        fds.update(pair)
        return pair

    def close(fd: int) -> None:
        if fd in fds:
            os.close(fd)
            fds.remove(fd)

    try:
        ri, wi = pipe()
        ro, wo = pipe()
        re_, we = pipe()
        for fd, key in ((ro, "stdout"), (re_, "stderr")):
            os.set_blocking(fd, False)
            selector.register(fd, selectors.EVENT_READ, key)
        if time.monotonic() - started >= profile.seconds:
            raise Unavailable("request deadline expired before admission")
        pressure = pressure_snapshot()
        submitted = True  # ambiguous DBus failure may still have launched the unit
        manager.start(name, argv, profile, (ri, wo, we))
        for fd in (ri, wo, we):
            close(fd)
        # Worker cannot compute before host verifies applied policy and sends input.
        while time.monotonic() - startup_started < 5:
            facts = manager.show(name)
            if facts["ActiveState"] == "active":
                initial = facts
                cg = verify_policy(initial, profile, name)
                break
            if facts["ActiveState"] == "failed":
                raise Unknown("unit failed before policy/cgroup capture")
            time.sleep(0.01)  # scheduling only, never termination evidence
        if initial is None or cg is None:
            raise Unknown("no verified startup within five seconds")
        save(jobdir / "identity.json", initial)
        payload = canonical(req)
        if len(payload) > 8192:
            raise ValueError("request exceeds pipe admission bound")
        os.write(wi, payload)
        close(wi)
        while True:
            now = time.monotonic()
            if reason is None and (jobdir / "cancel").exists():
                reason = "cancelled"
            if reason is None and now - started >= profile.seconds:
                reason = "timeout"
            if reason is not None and stop_at is None:
                # Recheck continuous invocation before each unit-directed action.
                check_identity(manager.show(name), name, initial)
                manager.call("StopUnit", name, "replace")
                stop_at = now
            for key, _ in selector.select(0.03):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fd)
                    close(key.fd)
                else:
                    label = key.data
                    if not stream_started:
                        save(
                            jobdir / "stream-start.json",
                            {"stream": label, "first_chunk_bytes": len(chunk)},
                        )
                        stream_started = True
                    maximum = OUTPUT_MAX if label == "stdout" else ERROR_MAX
                    room = maximum - len(buffers[label])
                    buffers[label].extend(chunk[:room])
                    if len(chunk) > room and reason is None:
                        reason = "output_limit"
            if cg.exists():
                for file in ("memory.events", "pids.events"):
                    try:
                        counters[file] = (cg / file).read_text()
                    except OSError as exc:
                        if exc.errno not in (errno.ENOENT, errno.ENODEV):
                            raise
                        # Removal can race a kernfs read. Only the independent
                        # terminal manager/cgroup conjunction below proves cleanup.
            final = manager.show(name)
            check_identity(final, name, initial)
            if (
                reason is None
                and final["ActiveState"] == "active"
                and (
                    final["ExecMainCode"] in (2, 3)
                    or (final["ExecMainCode"] == 1 and final["ExecMainStatus"] != 0)
                )
            ):
                reason = "memory_limit" if final["OOMKills"] else "worker_failed"
            if confirmed(manager, name, initial, final, cg):
                cleanup = True
                # After confirmed death every writer is gone. Drain bounded pipe tail.
                while selector.get_map():
                    ready = selector.select(0)
                    if not ready:
                        raise Unknown("pipe lacks EOF after confirmed termination")
                    for key, _ in ready:
                        chunk = os.read(key.fd, 65536)
                        label = key.data
                        maximum = OUTPUT_MAX if label == "stdout" else ERROR_MAX
                        room = maximum - len(buffers[label])
                        buffers[label].extend(chunk[:room])
                        if len(chunk) > room:
                            reason = reason or "output_limit"
                        if not chunk:
                            selector.unregister(key.fd)
                            close(key.fd)
                break
            if stop_at is not None and now - stop_at > 6:
                raise Unknown("stop not confirmed within bounded cleanup window")
            if now - started > profile.seconds + 8:
                raise Unknown("finite manager expiry not confirmed")
    except BaseException:
        error = "controller_failure"  # Never persist exception/worker text.
        reason = "inconclusive"
        # Do not guess at a unit identity after ambiguous submission/query. Finite
        # manager expiry is independent; admission stays quarantined until review.
        if initial is not None and cg is not None and not cleanup:
            try:
                check_identity(manager.show(name), name, initial)
                manager.call("StopUnit", name, "replace")
                until = time.monotonic() + 6
                while time.monotonic() < until:
                    final = manager.show(name)
                    if confirmed(manager, name, initial, final, cg):
                        cleanup = True
                        break
                    time.sleep(0.03)
            except Exception:
                pass
    finally:
        # Preserve bounded setup diagnostics even on a failure before policy capture.
        for key in list(selector.get_map().values()):
            try:
                maximum = OUTPUT_MAX if key.data == "stdout" else ERROR_MAX
                while len(buffers[key.data]) < maximum:
                    chunk = os.read(key.fd, min(65536, maximum - len(buffers[key.data])))
                    if not chunk:
                        break
                    buffers[key.data].extend(chunk)
            except (BlockingIOError, OSError):
                pass
        selector.close()
        for fd in tuple(fds):
            close(fd)
    with decision_lock(jobdir):
        return _finish(
            manager,
            name,
            req,
            profile,
            output,
            jobdir,
            buffers,
            initial,
            final,
            cleanup,
            reason,
            error,
            counters,
            pressure,
            submitted,
            started,
            result_validator,
        )


@contextmanager
def decision_lock(jobdir: Path):
    """Linearize accepted cancellation with the final publish/receipt decision."""
    fd = os.open(jobdir / "decision.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _finish(
    manager: Manager,
    name: str,
    req: dict[str, Any],
    profile: Profile,
    output: Path,
    jobdir: Path,
    buffers: dict[str, bytearray],
    initial: dict[str, Any] | None,
    final: dict[str, Any] | None,
    cleanup: bool,
    reason: str | None,
    error: str | None,
    counters: dict[str, str],
    pressure: dict[str, Any] | None,
    submitted: bool,
    started: float,
    result_validator: Any = validate_result,
) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "job": req["binding"]["job"],
        "unit": name,
        "binding": req["binding"],
        "status": reason or "failed",
        "cleanup": "confirmed" if cleanup else "unknown",
        "initial": initial,
        "terminal": final,
        "error": error,
        "counters": counters,
        "stdout_bytes": len(buffers["stdout"]),
        "stderr_bytes": len(buffers["stderr"]),
        "stderr_sha256": digest(bytes(buffers["stderr"])),
        "stdout_sha256": digest(bytes(buffers["stdout"])),
        "published": None,
        "pressure_before": pressure,
        "pressure_after": None,
    }
    pressure_changed = False
    if cleanup and reason is None:
        try:
            after = pressure_snapshot()
            receipt["pressure_after"] = after
            if pressure is None or after["inode"] != pressure["inode"]:
                raise Unknown("manager ancestor counter identity changed")
            for file, keys in (
                ("pids.events", ("max",)),
                ("memory.events", ("max", "oom", "oom_kill")),
            ):
                for key in keys:
                    if after[file][key] < pressure[file][key]:
                        raise Unknown("hierarchical resource counter regressed")
                    pressure_changed |= after[file][key] != pressure[file][key]
        except Exception:
            reason = "inconclusive"
            receipt["status"] = reason
            receipt["error"] = "resource_observation_failed"
    if cleanup and reason is None:
        assert final is not None
        pids = dict(line.split() for line in counters.get("pids.events", "").splitlines())
        if int(pids.get("max", 0)) > 0:
            receipt["status"] = "task_limit"
        elif final["Result"] == "timeout":
            receipt["status"] = "timeout"
        elif final["Result"] == "oom-kill" or final["OOMKills"] > 0:
            receipt["status"] = "memory_limit"
        elif pressure_changed:
            receipt["status"] = "resource_pressure"
        elif (
            final["Result"] != "success"
            or final["ExecMainCode"] != 1
            or final["ExecMainStatus"] != 0
        ):
            receipt["status"] = "worker_failed"
        else:
            try:
                result_validator(
                    bytes(buffers["stdout"]),
                    req["binding"],
                    base64.b64decode(req["input_b64"], validate=True),
                )
                # Final cancellation/deadline gate is immediately before publication.
                if (jobdir / "cancel").exists():
                    receipt["status"] = "cancelled"
                elif time.monotonic() - started >= profile.seconds:
                    receipt["status"] = "timeout"
                else:
                    # This fsynced classification precedes unref/GC and publication.
                    save(jobdir / "termination.json", receipt | {"status": "validated"})
                    receipt["published"] = publish(output, receipt["job"], bytes(buffers["stdout"]))
                    receipt["status"] = "success"
            except Exception:
                receipt["status"] = "invalid_result"
                receipt["error"] = "result_validation_failed"
    save(jobdir / "receipt.json", receipt)
    if cleanup and submitted:
        # GC is permitted only AFTER the durable classification receipt.
        try:
            manager.call("UnrefUnit", name)
            if final and final["ActiveState"] == "failed":
                manager.call("ResetFailedUnit", name)
        except Unknown:
            # Ref/failed-state retention is safe; global admission also checks units.
            pass
    return receipt


def cancel(state_dir: Path, job: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{32}", job):
        raise ValueError("job must be a 32-character receipt id")
    path = private_dir(Path(state_dir)) / ("job-" + job)
    with decision_lock(path):
        if not (path / "intent.json").is_file() or (path / "receipt.json").exists():
            raise ValueError("no active owned intent (nothing sent/retried)")
        save(path / "cancel", {"request": "cancel", "job": job})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run")
    run_p.add_argument("--input", type=Path, required=True)
    run_p.add_argument("--output", type=Path, required=True)
    run_p.add_argument("--state", type=Path, required=True)
    run_p.add_argument("--seconds", type=int, default=15)
    demo_p = sub.add_parser("demo", help="compute an authored 24 x 16 mm rectangle fixture")
    demo_p.add_argument("--directory", type=Path, required=True)
    cancel_p = sub.add_parser("cancel")
    cancel_p.add_argument("--state", type=Path, required=True)
    cancel_p.add_argument("--job", required=True)
    args = parser.parse_args()
    try:
        if args.command == "cancel":
            cancel(args.state, args.job)
            print(json.dumps({"status": "cancellation_requested", "job": args.job}))
            return 0
        if args.command == "demo":
            root = private_dir(args.directory)
            save(
                root / "input.json",
                {"width_mm": 24, "height_mm": 16, "depth_mm": 1, "feed_mm_min": 120},
            )
            result = run(root / "input.json", root / "output", root / "state")
        else:
            result = run(args.input, args.output, args.state, Profile(seconds=args.seconds))
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "success" else (3 if result["cleanup"] == "unknown" else 2)
    except (Unavailable, Unknown, ValueError, OSError) as exc:
        print(json.dumps({"status": "admission_refused", "error": str(exc)}))
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
