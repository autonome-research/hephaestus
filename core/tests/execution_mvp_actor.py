# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Live hostile actor source, frozen by test-only controller seam; never CLI-enabled."""

import errno
import importlib
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, "/app")
protocol = importlib.import_module("execution_mvp_protocol")
canonical, decode, digest = protocol.canonical, protocol.decode, protocol.digest
compute = importlib.import_module("execution_mvp_worker").compute


# The live driver substitutes this literal before freezing/hashing the actor.
def selected_mode() -> str:
    return "REPLACE_MODE"


MODE = selected_mode()
req = decode(sys.stdin.buffer.read(16385))

if MODE == "sleep":
    print("entered-sleep", file=sys.stderr, flush=True)
    threading.Event().wait(90)
elif MODE == "descendant":
    # Launcher exits while its child holds stdout; bwrap + service must not treat
    # that exit as whole-group termination. No external process gets signaled.
    child = os.fork()
    if child:
        print("launcher-exiting-with-descendant", file=sys.stderr, flush=True)
        os._exit(0)
    print("descendant-entered", file=sys.stderr, flush=True)
    threading.Event().wait(90)
elif MODE in ("tasks", "tasks_recovered"):
    gate = threading.Event()
    threads: list[threading.Thread] = []
    try:
        for _ in range(48):
            t = threading.Thread(target=gate.wait, daemon=True)
            t.start()
            threads.append(t)
    except RuntimeError:
        print("tasks-refused", len(threads), file=sys.stderr, flush=True)
        if MODE == "tasks":
            time.sleep(0.3)  # preserve a local counter for the attribution test
            os._exit(23)
        gate.set()
        for thread in threads:
            thread.join(timeout=1)
    else:
        raise AssertionError("TasksMax did not enforce the small profile")
elif MODE == "memory":
    print("memory-entered", file=sys.stderr, flush=True)
    chunks: list[bytearray] = []
    for _ in range(96):
        chunks.append(bytearray(1024 * 1024))
    raise AssertionError("MemoryMax did not enforce the small profile")
elif MODE in ("stdout", "stderr"):
    fd = 1 if MODE == "stdout" else 2
    for _ in range(128):
        os.write(fd, b"x" * 65536)
    os._exit(0)
elif MODE == "invalid":
    os.write(1, b'{"binding":{},"result":{"path":"../../evil"}}')
    os._exit(0)
elif MODE == "wrong_binding":
    result = compute(req)
    result["binding"]["job"] = "0" * 32
    os.write(1, canonical(result))
    os._exit(0)
elif MODE == "wrong_geometry":
    import base64

    changed = decode(base64.b64decode(req["input_b64"]))
    changed["width_mm"] += 1
    data = canonical(changed)
    altered = dict(
        req,
        input_b64=base64.b64encode(data).decode(),
        binding=dict(req["binding"], input_sha256=digest(data)),
    )
    result = compute(altered)
    result["binding"] = req["binding"]
    os.write(1, canonical(result))
    os._exit(0)
elif MODE == "nonzero":
    os.write(1, canonical(compute(req)))
    os._exit(17)
elif MODE == "isolation":
    checks = {}
    for p in ("/run/user", "/sys/fs/cgroup", "/home", "/root", "/run/dbus", "/etc"):
        assert not Path(p).exists(), p
    checks["host_paths_absent"] = True
    for p in ("/app/new-file", "/usr/bin/new-file", "/new-file"):
        try:
            Path(p).write_text("forbidden")
        except OSError as exc:
            assert exc.errno in (errno.EROFS, errno.EACCES)
        else:
            raise AssertionError(p)
    checks["readonly_root_and_source"] = True
    extra: list[str] = []
    for p in Path("/proc/self/fd").iterdir():
        try:
            target = os.readlink(p)
        except FileNotFoundError:
            continue
        if int(p.name) > 2:
            extra.append(target)
    assert not extra, extra
    checks["no_inherited_fds"] = True
    assert not any("DBUS" in k or "TOKEN" in k or "KEY" in k for k in os.environ)
    checks["environment_clean"] = True
    sock = socket.socket()
    sock.settimeout(0.2)
    try:
        sock.connect(("192.0.2.1", 9))
    except OSError as exc:
        assert exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH)
    else:
        raise AssertionError("network escaped")
    finally:
        sock.close()
    checks["network_denied"] = True
    try:
        with open("/tmp/full", "wb") as f:
            for _ in range(12):
                f.write(b"x" * 1024 * 1024)
    except OSError as exc:
        assert exc.errno == errno.ENOSPC
    else:
        raise AssertionError("tmpfs unbounded")
    Path("/tmp/full").unlink()
    checks["tmpfs_enospc"] = True
    Path("/tmp/link").symlink_to("/host-output")
    checks["symlink_not_an_output_channel"] = True
    print(json.dumps(checks, sort_keys=True), file=sys.stderr, flush=True)
else:
    raise AssertionError(MODE)

sys.stdout.buffer.write(canonical(compute(req)))
sys.stdout.buffer.flush()
