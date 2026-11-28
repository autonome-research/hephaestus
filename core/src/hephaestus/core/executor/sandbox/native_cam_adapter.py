"""Bounded 3.13 -> distro 3.14 trusted controller transport.

The child cannot publish into the project. Its native job is independently
bounded by systemd; missing or malformed acknowledgement is never success.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from hephaestus.core.executor.sandbox.execution_mvp_protocol import canonical, decode
from hephaestus.core.executor.sandbox.native_cam_execution import NativeProfile, run_epoch
from hephaestus.core.executor.sandbox.native_cam_host_protocol import (
    ACK_MAX,
    NativeControllerUnknown,
    acknowledgement,
    make_request,
    quarantine,
    validate_ack,
    validate_receipt,
    validate_request,
)
from hephaestus.core.executor.sandbox.native_cam_input import read_regular

__all__ = ['NativeControllerUnknown', 'run_owned_epoch']


def run_owned_epoch(
    epoch: Path, output: Path, state: Path, *, dependency_root: Path,
    dependency_sha256: str, profile: NativeProfile, deadline: float,
    host_request: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if deadline - time.monotonic() < 2:
        raise ValueError('native controller admission deadline')
    expected = make_request(epoch, output, state, dependency_root=dependency_root,
                            dependency_sha256=dependency_sha256, profile=profile, deadline=deadline)
    if host_request is not None:
        # Caller owns the identity; all other invocation inputs must agree.
        expected.update(job=host_request.get('job'), nonce=host_request.get('nonce'))
        validate_request(expected)
        if canonical(expected) != canonical(host_request):
            raise ValueError('native host invocation mismatch')
    from hephaestus.core.native_cam_cancel import current
    cancellation = current()
    if cancellation is not None:
        cancellation.check()
    if deadline - time.monotonic() < 2:
        raise ValueError('native controller admission deadline')
    if Path(sys.executable).resolve() == Path('/usr/bin/python3').resolve():
        receipt = run_epoch(epoch, output, state, dependency_root=dependency_root,
                            dependency_sha256=dependency_sha256, profile=profile,
                            host_request=expected)
        with acknowledgement(expected):
            # Manager scalars are dbus subclasses; use the same JSON types as
            # the cross-interpreter transport and durable owned receipt.
            return validate_receipt(decode(canonical(receipt)), expected)
    root = Path(__file__).resolve().parents[6]
    if not (root / 'core/src/hephaestus/core/executor/sandbox/native_cam_host.py').is_file():
        raise ValueError('trusted native controller source unavailable')
    # No program text is transported: epoch contains only frozen bounded inputs.
    req = canonical(expected)
    if len(req) > 8192 or deadline - time.monotonic() < 2:
        raise ValueError('native controller admission deadline')
    env = {key: os.environ[key] for key in ('HOME', 'XDG_CACHE_HOME', 'XDG_RUNTIME_DIR',
            'DBUS_SESSION_BUS_ADDRESS', 'PATH', 'LANG') if key in os.environ}
    # -I -S ignores ambient Python startup/user-site and skips all .pth execution.
    # Only source roots and the installed distro dependency directory are added.
    trusted_paths = [str(root / 'core/src'), str(root / 'opstore/src'),
                     '/usr/lib/python3.14/site-packages']
    bootstrap = (f'import sys; sys.path[:0] = {trusted_paths!r}; '
                 'from hephaestus.core.executor.sandbox.native_cam_host import main; '
                 'raise SystemExit(main())')
    with acknowledgement(expected), tempfile.TemporaryDirectory(prefix='heph-native-host-') as tmp:
        directory = Path(tmp)
        source = directory / 'request.json'
        result = directory / 'receipt.json'
        source.write_bytes(req)
        source.chmod(0o400)
        command = ['/usr/bin/python3', '-I', '-S', '-B', '-c', bootstrap,
                   str(source), str(result)]
        with subprocess.Popen(command, env=env, cwd=str(root), stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              close_fds=True) as child:
            try:
                # Controller cleanup can take 8 seconds after the 120s product
                # deadline. Do not abandon a controller while cleanup is pending.
                # Do not abandon the controller on abort. Its existing manager
                # owns the worker; submit a create-only stop against THIS job's
                # intent, then wait for its bounded terminal acknowledgement.
                stop_sent = False
                if cancellation is None:
                    child.wait(timeout=max(0.1, deadline - time.monotonic() + 9))
                while cancellation is not None and child.poll() is None:
                    if cancellation.cancelled and not stop_sent:
                        from hephaestus.core.executor.sandbox.execution_mvp import cancel
                        try:
                            cancel(state, expected['job'])
                            stop_sent = True
                        except (ValueError, OSError):
                            # The controller may not have admitted its intent yet.
                            # Never interpret this race as cleanup confirmation.
                            pass
                    remaining = deadline - time.monotonic() + 9
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, 0)
                    try:
                        child.wait(timeout=min(0.15, remaining))
                    except subprocess.TimeoutExpired:
                        continue
            except BaseException as exc:
                # A timeout, caller interrupt or transport loss cannot certify
                # termination of the systemd group. Reap ONLY our direct child;
                # any unresolved intent remains quarantined in its stable state.
                child.terminate()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                quarantine(expected)
                if isinstance(exc, subprocess.TimeoutExpired):
                    raise NativeControllerUnknown(
                        'native controller acknowledgement unknown'
                    ) from None
                raise
        if child.returncode != 0:
            raise NativeControllerUnknown('native controller acknowledgement unavailable')
        try:
            wire = read_regular(result, ACK_MAX)
        except (OSError, ValueError) as exc:
            raise NativeControllerUnknown('native controller acknowledgement unavailable') from exc
        return validate_ack(wire, expected)
