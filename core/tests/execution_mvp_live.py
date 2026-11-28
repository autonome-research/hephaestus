# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Sequential real acceptance driver. Run ONLY with a new evidence-owned directory.

No emergency rescue. The product's own finite unit expiry is the safety boundary.
Any direct controller child is killed only through its fresh pidfd, and reaped.
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

from hephaestus.core.executor.sandbox import execution_mvp as r
from hephaestus.core.executor.sandbox.execution_mvp_protocol import Profile

DATA = b'{"width_mm":24,"height_mm":16,"depth_mm":1,"feed_mm_min":120}'
ACTOR = Path(__file__).with_name("execution_mvp_actor.py").read_bytes()


def actor(mode: str) -> bytes:
    return ACTOR.replace(b"REPLACE_MODE", mode.encode())


def until(fn: Callable[[], Any], seconds: float = 10) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.02)  # readiness polling, not evidence of negative assertions
    raise AssertionError("bounded readiness/termination deadline expired")


def env(root: Path) -> dict[str, str]:
    paths = {
        key: root / value
        for key, value in {
            "HOME": "home",
            "TMPDIR": "tmp",
            "XDG_CACHE_HOME": "cache",
            "XDG_CONFIG_HOME": "config",
            "XDG_DATA_HOME": "data",
            "XDG_RUNTIME_DIR": "runtime",
        }.items()
    }
    for p in paths.values():
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
    return {
        **{k: str(v) for k, v in paths.items()},
        "PATH": "/usr/bin",
        "LANG": "C",
        "LC_ALL": "C",
        "PYTHONPATH": str(Path(r.__file__).resolve().parents[4]),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def setup(root: Path) -> Path:
    root.mkdir(mode=0o700)
    (root / "input.json").write_bytes(DATA)
    return root


def one(root: Path, mode: str | None = None, profile: Profile | None = None) -> dict[str, Any]:
    return r.run(
        root / "input.json",
        root / "output",
        root / "state",
        profile or Profile(),
        _actor=actor(mode) if mode else None,
    )


def child(root: Path, mode: str, seconds: int) -> None:
    result = one(root, mode, Profile(seconds=seconds))
    r.save(root / "child-return.json", result)


def lifecycle(root: Path, action: str) -> dict[str, Any]:
    environment = env(root)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "--child",
            str(root),
            "--mode",
            "sleep",
            "--seconds",
            "4",
        ],
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        close_fds=True,
    )
    assert proc.stderr is not None
    pfd = os.pidfd_open(proc.pid)
    manager = r.Manager()
    unit = None
    referenced = False
    try:
        identity_path = until(lambda: next((root / "state").glob("job-*/identity.json"), None))
        initial = json.loads(identity_path.read_text())
        unit = initial["Id"]
        # Observer reference preserves REAL evidence across controller death; it
        # neither changes lifetime properties nor cleans up the job.
        manager.call("RefUnit", unit)
        referenced = True
        cg = r.CGROOT / initial["ControlGroup"].lstrip("/")
        until(lambda: len(manager.call("GetUnitProcesses", unit)) >= 3)
        stream = until(
            lambda: (
                json.loads((identity_path.parent / "stream-start.json").read_text())
                if (identity_path.parent / "stream-start.json").exists()
                else None
            )
        )
        # Only a byte-count edge is persisted; arbitrary worker text is never evidence.
        assert stream == {"stream": "stderr", "first_chunk_bytes": len(b"entered-sleep\n")}, stream
        if action == "cancel":
            r.cancel(root / "state", identity_path.parent.name[4:])
        elif action == "controller-death":
            signal.pidfd_send_signal(pfd, signal.SIGKILL)
            proc.wait(timeout=3)
        elif action == "launcher-death":
            live = manager.show(unit)
            r.check_identity(live, unit, initial)
            pid = int(live["MainPID"])
            launcher_fd = os.pidfd_open(pid)
            try:
                # Revalidate after opening the handle, before exact-owned signaling.
                again = manager.show(unit)
                r.check_identity(again, unit, initial)
                assert again["MainPID"] == pid
                assert (
                    Path(f"/proc/{pid}/cgroup").read_text().strip()
                    == "0::" + initial["ControlGroup"]
                )
                signal.pidfd_send_signal(launcher_fd, signal.SIGKILL)
            finally:
                os.close(launcher_fd)
        else:
            raise AssertionError(action)
        terminal = until(
            lambda: (
                (f if r.confirmed(manager, unit, initial, f, cg) else None)
                if (f := manager.show(unit))
                else None
            ),
            seconds=12,
        )
        proc.wait(timeout=4)
        diagnostic = proc.stderr.read(65537)
        assert len(diagnostic) <= 65536
        assert not list((root / "output").glob("*.json"))
        evidence: dict[str, Any] = {
            "action": action,
            "initial": initial,
            "terminal": terminal,
            "controller_returncode": proc.returncode,
            "publication": False,
            "stderr": diagnostic.decode(errors="replace"),
            "emergency_rescue": False,
        }
        if action == "controller-death":
            assert terminal["Result"] == "timeout", terminal
            assert not list((root / "state").glob("job-*/receipt.json"))
            try:
                one(root)
            except r.Unavailable:
                evidence["restart_admission_blocked"] = True
            else:
                raise AssertionError("dead controller state reused")
        else:
            receipt = json.loads((root / "child-return.json").read_text())
            assert receipt["cleanup"] == "confirmed", receipt
            assert receipt["status"] == ("cancelled" if action == "cancel" else "worker_failed"), (
                receipt
            )
            evidence["receipt"] = receipt
        r.save(root / "lifecycle.json", evidence)  # before observer unref/GC
        if terminal["ActiveState"] == "failed":
            manager.call("ResetFailedUnit", unit)
        return evidence
    finally:
        # The finite product expiry remains authoritative even if assertions fail.
        # A direct child must always be reaped; this timeout exceeds that expiry.
        try:
            if proc.poll() is None:
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    # Reap ONLY our directly owned controller, never the service.
                    # This path is a failed harness run, not product acceptance.
                    (root / "harness-controller-cleanup.txt").write_text("hang detector fired")
                    signal.pidfd_send_signal(pfd, signal.SIGKILL)
                    proc.wait(timeout=3)
                    raise
        finally:
            tail = proc.stderr.read(65537)
            if tail:
                (root / "controller-diagnostics.txt").write_bytes(tail[:65536])
            proc.stderr.close()
            os.close(pfd)
            if referenced:
                manager.call("UnrefUnit", unit)
            manager.close()


def query_failure(root: Path) -> None:
    """Disconnect the REAL controller bus after worker entry, not a mock positive."""
    observer = r.Manager()
    unit: Any = None

    class Disconnected(r.Manager):
        def start(
            self, name: str, argv: list[str], profile: Profile, fds: tuple[int, int, int]
        ) -> None:
            nonlocal unit
            super().start(name, argv, profile, fds)
            unit = name
            observer.call("RefUnit", name)

        def show(self, name: str) -> dict[str, Any]:
            if list((root / "state").glob("job-*/stream-start.json")):
                self.bus.close()
            return super().show(name)

    try:
        with patch.object(r, "Manager", Disconnected):
            receipt = one(root, "sleep", Profile(seconds=3))
        r.save(root / "returned.json", receipt)
        assert receipt["status"] == "inconclusive" and receipt["cleanup"] == "unknown"
        assert receipt["published"] is None and not list((root / "output").glob("*.json"))
        initial = receipt["initial"]
        cg = r.CGROOT / initial["ControlGroup"].lstrip("/")
        terminal = until(
            lambda: (
                (f if r.confirmed(observer, unit, initial, f, cg) else None)
                if (f := observer.show(unit))
                else None
            ),
            seconds=10,
        )
        try:
            one(root)
        except r.Unavailable:
            pass
        else:
            raise AssertionError("query-unknown state admitted another job")
        assert terminal["Result"] == "timeout", terminal
        r.save(
            root / "observer.json",
            {"terminal": terminal, "admission_blocked": True, "product_receipt_not_upgraded": True},
        )
        observer.call("ResetFailedUnit", unit)
    finally:
        if unit:
            observer.call("UnrefUnit", unit)
        observer.close()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path)
    p.add_argument("--child", type=Path)
    p.add_argument("--mode")
    p.add_argument("--seconds", type=int, default=4)
    args = p.parse_args()
    if args.child:
        child(args.child, args.mode, args.seconds)
        return
    root = args.root.absolute()
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ.clear()
    os.environ.update(env(root))
    results: list[dict[str, Any]] = []
    cases: list[tuple[str, str | None, Profile, str]] = [
        ("happy", None, Profile(), "success"),
        ("repeat", None, Profile(), "success"),
        ("isolation", "isolation", Profile(), "success"),
        ("invalid", "invalid", Profile(), "invalid_result"),
        ("binding", "wrong_binding", Profile(), "invalid_result"),
        ("geometry", "wrong_geometry", Profile(), "invalid_result"),
        ("nonzero", "nonzero", Profile(), "worker_failed"),
        ("stdout", "stdout", Profile(), "output_limit"),
        ("stderr", "stderr", Profile(), "output_limit"),
        ("timeout", "sleep", Profile(seconds=2), "timeout"),
        ("descendant", "descendant", Profile(seconds=2), "timeout"),
        ("tasks", "tasks", Profile(tasks=12), "task_limit"),
        ("tasks-recovered", "tasks_recovered", Profile(tasks=12), "pressure-refusal"),
        ("memory", "memory", Profile(memory=40 * 1024**2), "memory_limit"),
    ]
    for name, mode, profile, expected in cases:
        path = setup(root / name)
        before = set(os.listdir("/proc/self/fd"))
        sentinel = None
        if name == "isolation":
            sentinel = os.open(path, os.O_DIRECTORY)
            os.set_inheritable(sentinel, True)
            os.environ["HEPH_TEST_TOKEN"] = "authored-not-a-real-credential"
        try:
            receipt = one(path, mode, profile)
        finally:
            if sentinel is not None:
                os.close(sentinel)
                del os.environ["HEPH_TEST_TOKEN"]
        r.save(path / "returned.json", receipt)
        assert receipt["cleanup"] == "confirmed", (name, receipt)
        if expected == "pressure-refusal":
            assert receipt["status"] in ("task_limit", "resource_pressure"), (name, receipt)
        else:
            assert receipt["status"] == expected, (name, receipt)
        assert set(os.listdir("/proc/self/fd")) == before, "controller fd leak"
        if receipt["status"] != "success":
            assert receipt["published"] is None and not list((path / "output").glob("*.json"))
        results.append({"case": name, "status": receipt["status"], "cleanup": receipt["cleanup"]})
        print(name, receipt["status"], flush=True)
    happy = json.loads(next((root / "happy/output").glob("*.json")).read_text())
    repeat = json.loads(next((root / "repeat/output").glob("*.json")).read_text())
    assert happy["result"] == repeat["result"]
    assert happy["binding"]["job"] != repeat["binding"]["job"]
    for action in ("cancel", "launcher-death", "controller-death"):
        evidence = lifecycle(setup(root / action), action)
        results.append(
            {"case": action, "status": "passed", "result": evidence["terminal"]["Result"]}
        )
        print(action, "passed", flush=True)
    query_failure(setup(root / "query-failure"))
    results.append({"case": "query-failure", "status": "passed"})
    print("query-failure passed", flush=True)
    # A REAL missing-unit manager response is unknown, never a synthetic success.
    manager = r.Manager()
    try:
        missing = r.PREFIX + __import__("uuid").uuid4().hex + ".service"
        try:
            manager.show(missing)
        except r.Unknown as exc:
            r.save(
                root / "missing-unit.json",
                {"unit": missing, "real_error": str(exc), "published": False},
            )
        else:
            raise AssertionError("missing unit fabricated a success")
        assert not manager.outstanding(), manager.outstanding()
    finally:
        manager.close()
    r.save(
        root / "LIVE-RESULTS.json",
        {
            "status": "PASS",
            "cases": results,
            "independent_review": False,
            "unit_tests_are_separate": True,
        },
    )


if __name__ == "__main__":
    main()
