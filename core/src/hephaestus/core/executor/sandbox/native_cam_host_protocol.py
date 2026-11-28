"""Closed trusted-host transport; owned state, not an acknowledgement, is authority.

No manager queries or native geometry imports here. Systemd/controller establishes
termination; the ordinary parent checks its retained facts before using a result.
"""
from __future__ import annotations

import math
import os
import re
import uuid
from contextlib import contextmanager, suppress
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .execution_mvp_protocol import ERROR_MAX, OUTPUT_MAX, canonical, decode, digest
from .native_cam_execution import PROTOCOL, NativeProfile
from .native_cam_input import EPOCH_MAX, read_regular

HOST_PROTOCOL = "heph-native-host-1"
REQUEST_MAX = 8192
ACK_MAX = 65536


class NativeControllerUnknown(ValueError):
    """No sufficient correlated owned terminal acknowledgement was obtained."""


def _keys(obj: Any, keys: set[str]) -> None:
    if type(obj) is not dict or set(obj) != keys:
        raise ValueError("host schema")


def _hex(value: Any, size: int) -> None:
    if type(value) is not str or re.fullmatch(rf"[0-9a-f]{{{size}}}", value) is None:
        raise ValueError("host identity")


def _integer(value: Any, low: int = 0, high: int = 2**64 - 1) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("host integer")


def validate_request(req: Any) -> dict[str, Any]:
    _keys(req, {"protocol", "job", "nonce", "epoch", "epoch_sha256", "output", "state",
                "dependency_root", "dependency_sha256", "seconds", "deadline"})
    if req["protocol"] != HOST_PROTOCOL:
        raise ValueError("host protocol")
    for key in ("job", "nonce"):
        _hex(req[key], 32)
    for key in ("epoch_sha256", "dependency_sha256"):
        _hex(req[key], 64)
    for key in ("epoch", "output", "state", "dependency_root"):
        value = req[key]
        if (type(value) is not str or not value or len(value) > 4096 or "\x00" in value
                or not Path(value).is_absolute() or ".." in Path(value).parts):
            raise ValueError("host path")
    _integer(req["seconds"], 2, 120)
    if type(req["deadline"]) is not float or not math.isfinite(req["deadline"]):
        raise ValueError("host deadline")
    if len(canonical(req)) > REQUEST_MAX:
        raise ValueError("host request cap")
    return req


def make_request(epoch: Path, output: Path, state: Path, *, dependency_root: Path,
                 dependency_sha256: str, profile: NativeProfile, deadline: float) -> dict[str, Any]:
    profile.validate()
    # The transport supports only the native production resource profile.
    if asdict(profile) != asdict(NativeProfile(seconds=profile.seconds)):
        raise ValueError("unsupported host resource profile")
    return validate_request({
        "protocol": HOST_PROTOCOL, "job": uuid.uuid4().hex, "nonce": uuid.uuid4().hex,
        "epoch": str(epoch.absolute()), "epoch_sha256": digest(read_regular(epoch, EPOCH_MAX)),
        "output": str(output.absolute()), "state": str(state.absolute()),
        "dependency_root": str(dependency_root.absolute()), "dependency_sha256": dependency_sha256,
        "seconds": profile.seconds, "deadline": deadline,
    })


_FACT_STRINGS = {"ActiveState", "CollectMode", "ControlGroup", "ExitType", "Id",
                 "InvocationID", "KillMode", "LoadState", "OOMPolicy", "Restart",
                 "Result", "SubState", "Type"}
_FACT_INTS = {"CPUQuotaPerSecUSec", "ControlGroupId", "ControlPID", "Delegate",
              "ExecMainCode", "ExecMainStatus", "MainPID", "MemoryMax", "MemorySwapMax",
              "NRestarts", "NoNewPrivileges", "OOMKills", "RuntimeMaxUSec", "SendSIGKILL",
              "TasksMax", "TimeoutStopUSec"}
_RECEIPT_KEYS = {"job", "unit", "binding", "status", "cleanup", "initial", "terminal",
                 "error", "counters", "stdout_bytes", "stderr_bytes", "stderr_sha256",
                 "stdout_sha256", "published", "pressure_before", "pressure_after"}
_FAILURES = {"cancelled", "timeout", "output_limit", "task_limit", "memory_limit",
             "resource_pressure", "worker_failed", "invalid_result"}


def _facts(facts: Any, unit: str, profile: dict[str, int]) -> None:
    _keys(facts, _FACT_STRINGS | _FACT_INTS)
    for key in _FACT_STRINGS:
        if type(facts[key]) is not str or len(facts[key]) > 4096:
            raise ValueError("host manager string")
    for key in _FACT_INTS:
        _integer(facts[key])
    _hex(facts["InvocationID"], 32)
    expected = {"Id": unit, "LoadState": "loaded", "Delegate": 0, "Restart": "no",
                "KillMode": "control-group", "SendSIGKILL": 1, "TimeoutStopUSec": 2000000,
                "MemoryMax": profile["memory"], "MemorySwapMax": 0, "TasksMax": profile["tasks"],
                "CPUQuotaPerSecUSec": profile["cpu_percent"] * 10000,
                "RuntimeMaxUSec": profile["seconds"] * 1000000, "ExitType": "cgroup",
                "Type": "exec", "CollectMode": "inactive", "NoNewPrivileges": 1,
                "OOMPolicy": "kill", "NRestarts": 0}
    if any(facts[k] != v for k, v in expected.items()) or facts["InvocationID"] == "0" * 32:
        raise ValueError("host manager policy")


def _pressure(obj: Any) -> None:
    if obj is None:
        return
    _keys(obj, {"inode", "memory.events", "pids.events"})
    _integer(obj["inode"], 1)
    for name in ("memory.events", "pids.events"):
        counters = obj[name]
        allowed = ({"low", "high", "max", "oom", "oom_kill", "oom_group_kill", "sock_throttled"}
                   if name == "memory.events" else {"max"})
        required = {"max", "oom", "oom_kill"} if name == "memory.events" else {"max"}
        if type(counters) is not dict or not required <= set(counters) <= allowed:
            raise ValueError("host pressure schema")
        for value in counters.values():
            _integer(value)


def quarantine(req: dict[str, Any]) -> None:
    """Retain uncertainty in the existing stable state, never clear it on retry.

    This is a create-only admission veto, not a recovery journal or a terminal
    receipt. Even zero owned facts cannot justify silently admitting another job.
    """
    from .execution_mvp import private_dir, save

    validate_request(req)
    state = private_dir(Path(req["state"]))
    with suppress(FileExistsError):
        save(state / "host-unknown.json", {"job": req["job"], "nonce": req["nonce"],
                                          "reason": "host_acknowledgement_unknown"})


@contextmanager
def acknowledgement(req: dict[str, Any]):
    try:
        yield
    except NativeControllerUnknown:
        quarantine(req)
        raise


def validate_receipt(receipt: Any, req: dict[str, Any]) -> dict[str, Any]:
    """Recheck closed shape and parent expectations against the existing owned job.

    An incomplete or contradictory failure is UNKNOWN, not a definite failure.
    This is consistency checking of trusted controller evidence, not a second
    lifetime owner or protection against arbitrary same-UID state forgery.
    """
    try:
        validate_request(req)
        _keys(receipt, _RECEIPT_KEYS)
        job = req["job"]
        unit = "heph-exec-mvp-" + job + ".service"
        if (receipt["job"] != job or receipt["unit"] != unit
                or receipt["cleanup"] != "confirmed"
                or type(receipt["status"]) is not str
                or receipt["status"] not in _FAILURES | {"success"}):
            raise ValueError("host terminal classification")
        jobdir = Path(req["state"]) / ("job-" + job)
        def record(name: str, cap: int = ACK_MAX) -> dict[str, Any]:
            return decode(read_regular(jobdir / name, cap))
        owned = record("receipt.json")
        if canonical(owned) != canonical(receipt):
            raise ValueError("host receipt differs from owned state")
        intent = record("intent.json")
        _keys(intent, {"unit", "request", "headroom", "profile", "argv", "host_request"})
        validate_request(intent["host_request"])
        if canonical(intent["host_request"]) != canonical(req) or intent["unit"] != unit:
            raise ValueError("host invocation mismatch")
        profile = intent["profile"]
        _keys(profile, set(asdict(NativeProfile())))
        NativeProfile(**profile).validate()
        if (profile != asdict(NativeProfile(seconds=profile["seconds"]))
                or profile["seconds"] > req["seconds"]):
            raise ValueError("host profile mismatch")
        _keys(intent["request"], {"binding", "config", "input_b64"})
        if digest(read_regular(jobdir / "inputs/epoch.json", EPOCH_MAX)) != req["epoch_sha256"]:
            raise ValueError("host frozen epoch mismatch")
        binding = receipt["binding"]
        _keys(binding, {"protocol", "job", "input_sha256", "config_sha256", "source_sha256"})
        for key in ("input_sha256", "config_sha256", "source_sha256"):
            _hex(binding[key], 64)
        descriptor = canonical({"epoch_sha256": req["epoch_sha256"],
                                "dependency_sha256": req["dependency_sha256"]})
        sources = record("sources.json", 1024 * 1024)
        if not 1 < len(sources) <= 2049:
            raise ValueError("host source manifest bounds")
        for name, sha in sources.items():
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError("host source manifest path")
            _hex(sha, 64)
        if (binding != intent["request"]["binding"] or binding["job"] != job
                or binding["protocol"] != PROTOCOL
                or binding["input_sha256"] != digest(descriptor)
                or binding["config_sha256"] != digest(canonical(profile))
                or binding["source_sha256"] != digest(canonical(sources))
                or sources.get("dependency_manifest") != req["dependency_sha256"]
                or intent["request"]["config"] != profile):
            raise ValueError("host binding mismatch")
        import base64
        if base64.b64decode(intent["request"]["input_b64"], validate=True) != descriptor:
            raise ValueError("host input mismatch")
        initial, terminal = receipt["initial"], receipt["terminal"]
        _facts(initial, unit, profile)
        _facts(terminal, unit, profile)
        if initial != record("identity.json"):
            raise ValueError("host initial identity mismatch")
        cg = initial["ControlGroup"]
        prefix = f"/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/"
        if (initial["ActiveState"] != "active" or initial["ControlGroupId"] == 0
                or not cg.startswith(prefix) or Path(cg).name != unit or ".." in Path(cg).parts
                or terminal["InvocationID"] != initial["InvocationID"]
                or terminal["ActiveState"] not in ("inactive", "failed")
                or terminal["MainPID"] != 0 or terminal["ControlPID"] != 0
                or terminal["ControlGroup"] not in ("", cg)
                or terminal["ControlGroupId"] not in (0, initial["ControlGroupId"])
                or (terminal["ControlGroup"]
                    and terminal["ControlGroupId"] != initial["ControlGroupId"])):
            raise ValueError("host terminal identity mismatch")
        for key, maximum in (("stdout_bytes", OUTPUT_MAX), ("stderr_bytes", ERROR_MAX)):
            _integer(receipt[key], high=maximum)
        for key in ("stdout_sha256", "stderr_sha256"):
            _hex(receipt[key], 64)
        counters = receipt["counters"]
        if type(counters) is not dict or not set(counters) <= {"memory.events", "pids.events"}:
            raise ValueError("host counters")
        for value in counters.values():
            if type(value) is not str or len(value) > 8192:
                raise ValueError("host counter type")
        for key in ("pressure_before", "pressure_after"):
            _pressure(receipt[key])
        status = receipt["status"]
        expected_error = "result_validation_failed" if status == "invalid_result" else None
        if receipt["error"] != expected_error:
            raise ValueError("host failure evidence")
        if status == "success":
            if (terminal["Result"] != "success" or terminal["ExecMainCode"] != 1
                    or terminal["ExecMainStatus"] != 0 or terminal["OOMKills"] != 0
                    or receipt["pressure_before"] is None or receipt["pressure_after"] is None
                    or (jobdir / "cancel").exists()):
                raise ValueError("host success terminal mismatch")
            before, after = receipt["pressure_before"], receipt["pressure_after"]
            if before["inode"] != after["inode"] or any(
                before[name][key] != after[name][key]
                for name, keys in (("pids.events", ("max",)),
                                   ("memory.events", ("max", "oom", "oom_kill")))
                for key in keys
            ):
                raise ValueError("host success pressure mismatch")
            termination = record("termination.json")
            expected = receipt | {"status": "validated", "published": None}
            if termination != expected:
                raise ValueError("host publication terminal mismatch")
            target = Path(req["output"]) / (job + ".json")
            if receipt["published"] != str(target):
                raise ValueError("host output mismatch")
            data = read_regular(target, OUTPUT_MAX)
            if len(data) != receipt["stdout_bytes"] or digest(data) != receipt["stdout_sha256"]:
                raise ValueError("host output digest mismatch")
        elif receipt["published"] is not None:
            raise ValueError("host failure published")
        if status == "cancelled" and record("cancel") != {"request": "cancel", "job": job}:
            raise ValueError("host cancellation mismatch")
        if status == "worker_failed" and (terminal["Result"] == "success"
                and terminal["ExecMainCode"] == 1 and terminal["ExecMainStatus"] == 0):
            raise ValueError("host worker failure mismatch")
        if (status == "memory_limit" and terminal["Result"] != "oom-kill"
                and not terminal["OOMKills"]):
            raise ValueError("host memory failure mismatch")
        if status == "output_limit" and not (receipt["stdout_bytes"] == OUTPUT_MAX
                                             or receipt["stderr_bytes"] == ERROR_MAX):
            raise ValueError("host output limit mismatch")
        return receipt
    except (ValueError, OSError, KeyError, TypeError, OverflowError, RecursionError) as exc:
        raise NativeControllerUnknown("native controller facts inconsistent") from exc


def validate_ack(wire: bytes, req: dict[str, Any]) -> dict[str, Any]:
    try:
        if not wire or len(wire) > ACK_MAX:
            raise ValueError("host ack cap")
        ack = decode(wire)
        _keys(ack, {"protocol", "request", "receipt"})
        validate_request(ack["request"])
        if ack["protocol"] != HOST_PROTOCOL or canonical(ack["request"]) != canonical(req):
            raise ValueError("host ack correlation")
        return validate_receipt(ack["receipt"], req)
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise NativeControllerUnknown("native controller acknowledgement invalid") from exc
