"""Trusted distro-Python controller entry for the ordinary 3.13 CAM caller.

The caller owns project capture and publication. This process only owns one
contained native job; it never opens or modifies a live project.
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from pathlib import Path

from hephaestus.core.executor.sandbox.execution_mvp_protocol import canonical, decode
from hephaestus.core.executor.sandbox.native_cam_execution import NativeProfile, run_epoch
from hephaestus.core.executor.sandbox.native_cam_host_protocol import (
    ACK_MAX,
    HOST_PROTOCOL,
    REQUEST_MAX,
    validate_request,
)
from hephaestus.core.executor.sandbox.native_cam_input import read_regular


def main() -> int:
    # A lost caller must not leave an independent trusted host publisher running.
    # The controller's own finite systemd lifetime/quarantine remains authoritative.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, 15, 0, 0, 0) != 0 or os.getppid() == 1:
        return 2
    if len(sys.argv) != 3 or Path(sys.executable).resolve() != Path('/usr/bin/python3').resolve():
        return 2
    source, destination = map(Path, sys.argv[1:])
    try:
        req = validate_request(decode(read_regular(source, REQUEST_MAX)))
        remaining = req['deadline'] - time.monotonic()
        if type(req['deadline']) is not float or not 2 <= remaining <= 120.5:
            return 2
        seconds = min(req['seconds'], int(remaining))
        receipt = run_epoch(
            Path(req['epoch']), Path(req['output']), Path(req['state']),
            dependency_root=Path(req['dependency_root']),
            dependency_sha256=req['dependency_sha256'],
            profile=NativeProfile(seconds=seconds),
            host_request=req,
        )
        wire = canonical({'protocol': HOST_PROTOCOL, 'request': req, 'receipt': receipt})
        if len(wire) > ACK_MAX:
            return 2
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, wire)
            os.fsync(fd)
        finally:
            os.close(fd)
        return 0
    except Exception:
        # Do not leak native/parser data on either stream or into the bridge.
        return 2


if __name__ == '__main__':
    sys.exit(main())
