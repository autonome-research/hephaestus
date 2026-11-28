"""Controller bridge fault protocol: no mocked native positive computation."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from hephaestus.core.executor.sandbox import native_cam_adapter as adapter
from hephaestus.core.executor.sandbox.native_cam_execution import NativeProfile


class _Child:
    def __init__(self, command, *, wire=b"", status=0, **_):
        self.returncode = status
        if wire:
            Path(command[-1]).write_bytes(wire)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def wait(self, timeout=None):
        return self.returncode


class AdapterFaults(unittest.TestCase):
    def _call(self, d):
        (d / "epoch").write_bytes(b"{}")
        return adapter.run_owned_epoch(
            d / "epoch", d / "out", d / "state", dependency_root=d,
            dependency_sha256="0" * 64, profile=NativeProfile(seconds=60),
            deadline=time.monotonic() + 70,
        )

    def test_missing_or_broken_ack_never_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            faults = [(b"", 0), (b"{", 0), (b"x" * 65537, 0),
                      (b'{"cleanup":"confirmed"}', 0),
                      (b'{"cleanup":"unknown"}', 0),
                      (b'{"cleanup":"confirmed"}', 2)]
            for wire, status in faults:
                with (
                    self.subTest(wire=wire[:16], status=status),
                    patch.object(adapter.sys, "executable", "/test/python3.13"),
                    patch.object(adapter.subprocess, "Popen", side_effect=lambda command,
                                 wire=wire, status=status, **kw: _Child(
                                     command, wire=wire, status=status, **kw)),
                    self.assertRaises(ValueError),
                ):
                    self._call(d)

    def test_missing_interpreter_is_refusal(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(adapter.sys, "executable", "/test/python3.13"),
            patch.object(adapter.subprocess, "Popen", side_effect=FileNotFoundError()),
            self.assertRaises(FileNotFoundError),
        ):
            self._call(Path(directory))

    def test_expired_parent_deadline_never_launches(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(adapter.sys, "executable", "/test/python3.13"),
            patch.object(adapter.subprocess, "Popen") as popen,
            self.assertRaises(ValueError),
        ):
            d = Path(directory)
            adapter.run_owned_epoch(
                d / "epoch", d / "out", d / "state", dependency_root=d,
                dependency_sha256="0" * 64, profile=NativeProfile(seconds=60),
                deadline=time.monotonic() - 1,
            )
        popen.assert_not_called()
