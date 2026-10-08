"""The one bounded-subprocess supervision loop the engine owns.

Several engine passes are *unbounded in the kernel*: one boolean on a
pathological B-rep has ground for ~19 h (``COMPARE.md``:152-176), a motion
sweep's grid is a boolean per sample, a scan distance is a kd-tree per
direction, and a solver's verification pass builds. Every one of them therefore
runs in a spawned child under a wall-clock ceiling, and every one of them needs
the *same* five-part supervision: spawn and close the parent's copy of the write
end, poll until a terminal message or the deadline, drain the pipe when the
child dies, drain it once more after the deadline, and kill/join/close whatever
is left.

That loop used to be written once per caller, and the copies drifted. The
newest carried two correctness fixes the others never received — the
post-deadline drain and the recomputation of the death flag — so a pass whose
child answered a millisecond before the ceiling was reported as a timeout with
its answer sitting unread in the pipe, and a pass that answered and then closed
the pipe could be reported as dead. This module is that loop, once, with the
fixes in it: *process supervision is machinery, and machinery is extracted
rather than duplicated* (``repo_conventions.md``). A caller supplies only its
message protocol (which messages are terminal) and its refusal vocabulary (what
a ceiling and a death are called in its own specification).

It is pure Python with **no geometry import**, which is what keeps the solver's
import-closure clause (``SOLVER.md`` §7: the verification pass must not drag
``hephaestus.geom.solve`` into the parent) trivially satisfiable at the
placement call site — and what lets a child that holds no geometry (a test's
scripted child, a future non-kernel pass) start without paying for the kernel.
The corollary is that quieting OCCT's messenger off the inherited fd 1 belongs
in each child beside its own geometry import (``J-cli-robustness-14``), which
``core/tests/test_bounded_pass.py`` enforces over every child reachable from a
call site here.

The loop is split in two on purpose. :func:`run_bounded_pass` is the spawn
wiring; :func:`supervise` is the poll/deadline/drain/kill body over an
already-started process and connection. The races this module exists to get
right — a terminal message that lands in the same instant the deadline fires,
and one that arrives between the poll that missed it and the liveness check
that follows — cannot be forced through real wall-clock timing, so the body is
reachable on its own against a scripted process/connection pair
(``core/tests/test_bounded_pass.py``). ``time`` is likewise a module-level name
so the clock those tests drive is the clock this loop reads.
"""

from __future__ import annotations

import multiprocessing
import os
import queue
import signal
import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Callable
    from multiprocessing.connection import Connection

    #: The pipe end a bounded child is handed as its first argument. Re-exported
    #: here so a call site can type its child function without importing
    #: ``multiprocessing`` itself — which the structural guard in
    #: ``core/tests/test_bounded_pass.py`` reserves to this module.
    ChildConnection = Connection

__all__ = ["BoundedPassOutcome", "run_bounded_pass", "supervise"]

#: How long one poll blocks before the loop re-checks the deadline and the
#: child's liveness. Small enough that a ceiling is honoured promptly, large
#: enough that waiting costs no measurable CPU.
POLL_S: float = 0.05

#: Maximum supervisor wait for the contained reaper. A guardian that cannot
#: finish owned cleanup fails closed; cleanup never becomes an unbounded join.
REAP_TIMEOUT_S: float = 5.0

#: ``PR_SET_CHILD_SUBREAPER`` is process-wide. A refcount keeps concurrent
#: bounded trees covered and restores the caller's exact prior policy only
#: after the final owned tree has been cleaned up.
_SUBREAPER_LOCK = threading.Lock()
_subreaper_users = 0
_subreaper_original: int | None = None


@dataclass(frozen=True)
class BoundedPassOutcome:
    """What one bounded pass ended as — the three facts every caller needs.

    They are deliberately independent, because conflating them is the defect
    this module exists to remove. ``terminal`` is the child's own last word
    (``None`` when it never got one out). ``died`` says the child stopped
    *without* producing that word — never merely "the child is not alive now",
    which is equally true of a child that answered and exited. ``exit_code`` is
    read after the join, so it is the real status and not the ``None`` a
    pre-reap read returns, nor the ``-9`` a premature kill would forge. It is
    evidence *about* a stop, never the test for one: the caller asks ``died``.
    """

    #: The ``(kind, payload)`` message the caller's protocol called terminal,
    #: or ``None`` when the pass was cut short before one arrived.
    terminal: tuple[str, Any] | None
    #: True only when the child stopped without a terminal message. A run that
    #: answered is never dead, however it exited afterwards.
    died: bool
    #: ``Process.exitcode`` after the join. On the ceiling branch the child was
    #: killed first, so this is the kill's signal status (a negative number),
    #: never ``None``; ``died`` — not ``exit_code`` — is the honest
    #: discriminator between "the ceiling fired" and "the child crashed".
    exit_code: int | None

    @property
    def cut_short(self) -> bool:
        """Whether the pass produced no terminal message (ceiling **or** death)."""
        return self.terminal is None


def run_bounded_pass(
    child: Callable[..., None],
    args: tuple[Any, ...] = (),
    *,
    timeout_s: float,
    on_message: Callable[[str, Any], bool],
    poll_s: float = POLL_S,
    deadline: float | None = None,
    kill_process_group: bool = False,
) -> BoundedPassOutcome:
    """Run ``child(conn, *args)`` in a spawned process under ``timeout_s``.

    The helper owns the pipe, so a caller cannot forget to close the parent's
    copy of the write end — which is what makes an ``EOFError`` mean "the child
    is gone" rather than "nobody has written yet". ``args`` must be picklable:
    the context is ``spawn``, deliberately, because a forked kernel handle is
    not a kernel handle.

    ``on_message(kind, payload)`` is the caller's whole protocol: it consumes
    the message — accumulating streamed facts wherever it keeps them, which is
    what the partial evidence a refusal carries is built from — and returns
    True exactly when that message was the terminal one. ``deadline`` lets a
    caller start the clock before process startup. ``kill_process_group`` is
    for workers that create descendants: the worker must establish its own
    process group before doing bounded work. A dedicated spawned guardian is
    the normal contained child subreaper for that worker tree. The caller holds
    a refcounted, restored subreaper lease and independently registered worker
    identity as the finite fallback owner if the guardian dies; cleanup waits
    only on the owned PID/group, never on unrelated children.

    A child that touches OCCT must quiet the kernel messenger as its first act
    (``J-cli-robustness-14``); that is done inside each child beside its own
    geometry import — the point at which OCP is first bound in that process —
    rather than here, because this wiring is shared with children that hold no
    geometry at all and must not pay the kernel's import to start.
    ``core/tests/test_bounded_pass.py`` checks every child reachable from a
    ``run_bounded_pass`` call site actually does it, so it cannot be forgotten.
    """
    absolute_deadline = time.monotonic() + timeout_s if deadline is None else deadline
    ctx = multiprocessing.get_context("spawn")
    parent, write_end = ctx.Pipe(duplex=False)
    cleanup_control: Any | None = None
    guardian_read: Any | None = None
    cleanup_ack: Any | None = None
    guardian_ack: Any | None = None
    worker_registration: Any | None = None
    guardian_registration: Any | None = None
    subreaper_acquired = False
    try:
        if kill_process_group:
            _acquire_parent_subreaper()
            subreaper_acquired = True
            guardian_read, cleanup_control = ctx.Pipe(duplex=False)
            cleanup_ack, guardian_ack = ctx.Pipe(duplex=False)
            worker_registration, guardian_registration = ctx.Pipe(duplex=False)
            proc = ctx.Process(
                target=_reaping_guardian,
                args=(
                    guardian_read,
                    guardian_ack,
                    guardian_registration,
                    child,
                    write_end,
                    args,
                ),
            )
        else:
            proc = ctx.Process(target=child, args=(write_end, *args))
        proc.start()
        write_end.close()
        if guardian_read is not None:
            guardian_read.close()
        if guardian_ack is not None:
            guardian_ack.close()
        if guardian_registration is not None:
            guardian_registration.close()
        if time.monotonic() >= absolute_deadline:
            _kill_and_reap(
                proc,
                parent,
                kill_process_group=kill_process_group,
                cleanup_control=cleanup_control,
                cleanup_ack=cleanup_ack,
                worker_registration=worker_registration,
            )
            return BoundedPassOutcome(terminal=None, died=False, exit_code=proc.exitcode)
        return supervise(
            proc,
            parent,
            timeout_s=timeout_s,
            on_message=on_message,
            poll_s=poll_s,
            deadline=absolute_deadline,
            kill_process_group=kill_process_group,
            threaded_receive=True,
            cleanup_control=cleanup_control,
            cleanup_ack=cleanup_ack,
            worker_registration=worker_registration,
        )
    finally:
        for connection in (
            parent,
            write_end,
            guardian_read,
            guardian_ack,
            guardian_registration,
            cleanup_control,
            cleanup_ack,
            worker_registration,
        ):
            if connection is not None:
                with suppress(BaseException):
                    connection.close()
        if subreaper_acquired:
            _release_parent_subreaper()


def supervise(
    proc: Any,
    parent: Any,
    *,
    timeout_s: float,
    on_message: Callable[[str, Any], bool],
    poll_s: float = POLL_S,
    deadline: float | None = None,
    kill_process_group: bool = False,
    threaded_receive: bool = False,
    cleanup_control: Any | None = None,
    cleanup_ack: Any | None = None,
    worker_registration: Any | None = None,
) -> BoundedPassOutcome:
    """The supervision body: poll ``parent`` until a terminal message or the ceiling.

    Separated from the spawn wiring so it is reachable with a scripted process
    and connection; :func:`run_bounded_pass` is the only production caller.

    The loop, and why each part is there:

    * **Poll, don't block.** A blocking ``recv`` cannot notice the deadline.
    * **Drain on death.** A child that sends its answer and exits can have both
      events fall either side of one poll window; reading the pipe before
      concluding "died" is what stops an answered run being reported as a
      crash. The death drain's window is deliberately wider than the loop's,
      because the message is known to be in flight.
    * **Drain after the deadline.** A message that landed during the final poll
      window is a measurement. Throwing it away because the clock ran out while
      it sat in a buffer would make the refusal poorer than the run actually
      was.
    * **Recompute ``died``.** An ``EOFError`` inside the death drain can be
      raised *after* an earlier receive in that same drain already produced the
      terminal message, so the flag is recomputed rather than left standing:
      "the subprocess died" can never be said about a run that answered.
    * **Join before reading the exit code.** ``exitcode`` is ``None`` until the
      child is reaped, so the join has to precede the read; and the join has to
      follow the kill, or a hung child would hang the parent instead.
    """
    if threaded_receive:
        return _supervise_with_killable_receive(
            proc,
            parent,
            timeout_s=timeout_s,
            on_message=on_message,
            poll_s=poll_s,
            deadline=deadline,
            kill_process_group=kill_process_group,
            cleanup_control=cleanup_control,
            cleanup_ack=cleanup_ack,
            worker_registration=worker_registration,
        )

    terminal: tuple[str, Any] | None = None
    died = False
    absolute_deadline = time.monotonic() + timeout_s if deadline is None else deadline

    def _receive() -> bool:
        """Consume one message; True when the caller called it terminal."""
        nonlocal terminal
        kind, payload = parent.recv()
        if on_message(str(kind), payload):
            terminal = (str(kind), payload)
            return True
        return False

    try:
        while terminal is None and time.monotonic() < absolute_deadline:
            try:
                if parent.poll(poll_s):
                    _receive()
                elif not proc.is_alive():
                    # Death, not a deadline — drain what it sent first, so a
                    # result that raced the exit is never misread as a crash.
                    while parent.poll(poll_s * 4) and not _receive():
                        pass
                    died = terminal is None
                    break
            except (EOFError, OSError):
                # The pipe closed before a terminal message (an ``OSError`` is
                # the same fact mid-message: "got end of file during message"
                # when the child died half-way through a payload larger than
                # the pipe buffer): the child is
                # crashing. Give it a moment to finish dying so the refusal
                # carries its real exit code; a child that hangs instead meets
                # the kill in ``finally``.
                proc.join(5.0)
                died = True
                break
        # The deadline fell (or a death drain ended on EOF): take what is
        # already in the pipe before the kill.
        while terminal is None:
            try:
                if not parent.poll(0):
                    break
                _receive()
            except (EOFError, OSError):
                break
        # …and if that drain turned up the terminal message after all, the run
        # did not die.
        died = died and terminal is None
    finally:
        _kill_and_reap(
            proc,
            parent,
            kill_process_group=kill_process_group,
            cleanup_control=cleanup_control,
            cleanup_ack=cleanup_ack,
            worker_registration=worker_registration,
        )
    return BoundedPassOutcome(terminal=terminal, died=died, exit_code=proc.exitcode)


def _subreaper_state() -> int:
    """Return this process's Linux child-subreaper policy."""
    import ctypes

    value = ctypes.c_int()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(37, ctypes.byref(value), 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return int(value.value)


def _set_child_subreaper(value: int) -> None:
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, value, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _acquire_parent_subreaper() -> None:
    """Make the surviving caller the finite fallback owner for guardian loss."""
    global _subreaper_original, _subreaper_users
    with _SUBREAPER_LOCK:
        if _subreaper_users == 0:
            _subreaper_original = _subreaper_state()
            if _subreaper_original == 0:
                _set_child_subreaper(1)
        _subreaper_users += 1


def _release_parent_subreaper() -> None:
    """Release one ownership lease and restore the exact original policy."""
    global _subreaper_original, _subreaper_users
    with _SUBREAPER_LOCK:
        if _subreaper_users <= 0:  # pragma: no cover - internal invariant
            raise RuntimeError("bounded-pass subreaper ownership underflow")
        _subreaper_users -= 1
        if _subreaper_users == 0:
            original = _subreaper_original
            _subreaper_original = None
            if original is not None and _subreaper_state() != original:
                _set_child_subreaper(original)


def _enable_child_subreaper() -> None:
    """Contain Linux subreaper state inside the dedicated guardian process."""
    import ctypes

    pr_set_child_subreaper = 36
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.prctl(pr_set_child_subreaper, 1, 0, 0, 0)
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _owned_pid_exited(pid: int) -> bool:
    """Observe an owned child exit without reaping its PID ownership anchor."""
    try:
        result = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return True
    return result is not None


def _wait_owned_pid_stopped_or_exited(pid: int, deadline: float) -> None:
    """Wait until SIGSTOP has closed the worker's process-group race."""
    while time.monotonic() < deadline:
        try:
            result = os.waitid(
                os.P_PID,
                pid,
                os.WSTOPPED | os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )
        except ChildProcessError:
            return
        if result is not None:
            return
        time.sleep(0.001)
    raise RuntimeError(f"bounded worker {pid} did not stop inside the fixed wait")


def _wait_owned_pid_exit(pid: int, deadline: float) -> None:
    """Wait boundedly for an owned child to become an unreaped zombie."""
    while time.monotonic() < deadline:
        if _owned_pid_exited(pid):
            return
        time.sleep(0.01)
    raise RuntimeError(f"bounded worker {pid} did not exit inside the fixed wait")


def _stop_and_kill_owned_worker(pid: int, deadline: float, *, pidfd: int | None = None) -> int:
    """Freeze the exact leader, resolve stable pgrp identity, then kill it."""
    with suppress(ProcessLookupError):
        _pidfd_signal(pidfd, pid, signal.SIGSTOP)
    _wait_owned_pid_stopped_or_exited(pid, deadline)
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        pgid = pid
    if pgid == pid:
        with suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGKILL)
    with suppress(ProcessLookupError):
        _pidfd_signal(pidfd, pid, signal.SIGKILL)
    return pgid


def _child_pids(pid: int) -> tuple[int, ...]:
    """Linux direct-child census used for narrow adopted-descendant reaping."""
    try:
        text = Path(f"/proc/{pid}/task/{pid}/children").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ()
    return tuple(int(item) for item in text.split()) if text else ()


def _process_group(pid: int) -> int | None:
    """Read one process's group without confusing spaces in ``comm``."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    fields = stat.rsplit(")", 1)[1].split()
    return int(fields[2])


def _exit_like_worker(exit_code: int | None) -> None:
    """Make the guardian's multiprocessing exit code mirror its worker's."""
    if exit_code is None:
        os._exit(70)
    if exit_code < 0:
        signum = -exit_code
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)
        os._exit(128 + signum)
    os._exit(exit_code)


def _worker_start_identity(pid: int) -> str:
    """Linux process start time, used with PID to reject recycled identities."""
    stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    return stat.rsplit(")", 1)[1].split()[19]


def _registered_worker(
    registration: Any,
    child: Callable[..., None],
    write_end: Any,
    args: tuple[Any, ...],
) -> None:  # pragma: no cover - exercised through real subprocess tests
    """Register authoritative identity before caller code, ``setsid`` or work."""
    registration.send((os.getpid(), _worker_start_identity(os.getpid())))
    registration.close()
    child(write_end, *args)


def _guardian_cleanup_worker(worker: Any) -> int | None:
    """Kill the owned group, drain descendants, and reap its leader last."""
    deadline = time.monotonic() + REAP_TIMEOUT_S
    pgid = _stop_and_kill_owned_worker(worker.pid, deadline)
    _wait_owned_pid_exit(worker.pid, deadline)
    # The leader is now an unreaped identity anchor. A second group signal is
    # therefore still ownership-safe and catches descendants after leader
    # death; then only adopted members of that exact group are reaped.
    if pgid == worker.pid:
        with suppress(ProcessLookupError):
            os.killpg(worker.pid, signal.SIGKILL)
        _reap_owned_group(worker.pid, deadline)
    worker.join(max(0.0, deadline - time.monotonic()))
    if worker.exitcode is None:
        raise RuntimeError("bounded worker was not reaped inside guardian cleanup")
    return worker.exitcode


def _reaping_guardian(
    control: Any,
    cleanup_ack: Any,
    registration: Any,
    child: Callable[..., None],
    write_end: Any,
    args: tuple[Any, ...],
) -> None:  # pragma: no cover - exercised through real subprocess tests
    """Normally own, terminate and reap one worker tree.

    The guardian is intentionally childless except for the bounded worker. Its
    Linux subreaper status therefore makes only that worker's orphaned
    descendants eligible for its ``waitpid`` calls. The application parent is
    also a temporary subreaper but waits only on the registered worker PID and
    process group if this guardian fails; unrelated children are never waited.
    """
    worker: Any | None = None
    try:
        # Give the startup worker an owned group even before its caller target
        # can establish the final worker session. If this guardian dies in the
        # spawn bootstrap gap, the parent can identify that adopted group
        # without a broad child wait.
        os.setsid()
        _enable_child_subreaper()
        ctx = multiprocessing.get_context("spawn")
        worker = ctx.Process(
            target=_registered_worker,
            args=(registration, child, write_end, args),
        )
        worker.start()
        registration.close()
        write_end.close()
        while not _owned_pid_exited(worker.pid):
            try:
                if control.poll(POLL_S):
                    control.recv()
                    break
            except (EOFError, OSError):
                break
        exit_code = _guardian_cleanup_worker(worker)
        cleanup_ack.send(("cleanup_complete", worker.pid))
        cleanup_ack.close()
        control.close()
        _exit_like_worker(exit_code)
    except BaseException:
        if worker is not None:
            with suppress(BaseException):
                _guardian_cleanup_worker(worker)
                cleanup_ack.send(("cleanup_complete", worker.pid))
        for connection in (write_end, registration, cleanup_ack, control):
            with suppress(BaseException):
                connection.close()
        os._exit(70)


def _registered_identity(registration: Any, deadline: float) -> tuple[int, str] | None:
    """Receive worker identity without allowing startup to extend cleanup."""
    if registration is None:
        return None
    while time.monotonic() < deadline:
        try:
            if registration.poll(min(POLL_S, deadline - time.monotonic())):
                pid, started = registration.recv()
                return int(pid), str(started)
        except (EOFError, OSError):
            return None
    return None


def _pidfd_signal(pidfd: int | None, pid: int, signum: signal.Signals) -> None:
    if pidfd is not None and hasattr(signal, "pidfd_send_signal"):
        signal.pidfd_send_signal(pidfd, signum)
    else:
        os.kill(pid, signum)


def _wait_owned_pid(pid: int, deadline: float) -> None:
    while time.monotonic() < deadline:
        try:
            waited, _status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return
        if waited == pid:
            return
        time.sleep(0.01)
    raise RuntimeError(f"bounded worker {pid} was not reaped inside the fixed wait")


def _reap_owned_group(pgid: int, deadline: float) -> None:
    """Reap adopted same-group descendants while preserving the leader.

    The caller is a subreaper. It enumerates only its direct children, verifies
    each candidate's current process group, and waits that exact PID. The PID
    equal to ``pgid`` is deliberately excluded: retaining that zombie until
    this function returns prevents both PID and process-group reuse during the
    destructive signal/reap interval.
    """
    owner = os.getpid()
    while time.monotonic() < deadline:
        owned = tuple(
            pid for pid in _child_pids(owner) if pid != pgid and _process_group(pid) == pgid
        )
        if not owned:
            return
        progressed = False
        for pid in owned:
            try:
                waited, _status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                continue
            progressed = progressed or waited == pid
        if not progressed:
            time.sleep(0.01)
    raise RuntimeError(f"bounded process group {pgid} was not reaped inside the fixed wait")


def _parent_cleanup_unregistered_group(pgid: int, deadline: float) -> None:
    """Close the guardian-to-worker spawn gap without signalling strangers."""
    try:
        _adopted, _status = os.waitpid(-pgid, os.WNOHANG)
    except ChildProcessError:
        return
    # ``waitpid`` returning either zero (live child) or a PID (one zombie just
    # reaped) proves that this caller owns a member of the isolated startup
    # group. Signal the group in both cases; more members may remain.
    with suppress(ProcessLookupError):
        os.killpg(pgid, signal.SIGKILL)
    _reap_owned_group(pgid, deadline)


def _parent_cleanup_registered_worker(identity: tuple[int, str], deadline: float) -> None:
    """Final-owner fallback after guardian loss, safe across PID recycling."""
    pid, started = identity
    pidfd: int | None = None
    same_identity = False
    try:
        same_identity = _worker_start_identity(pid) == started
        if same_identity and hasattr(os, "pidfd_open"):
            pidfd = os.pidfd_open(pid)
            same_identity = _worker_start_identity(pid) == started
    except (FileNotFoundError, ProcessLookupError):
        same_identity = False

    try:
        if not same_identity:
            # Staleness is evidence that this numeric identity is no longer
            # ours, never authority over its current PID or process group. The
            # leader-last cleanup invariant guarantees that a legitimately
            # reaped worker had no same-group descendants left behind.
            return
        pgid = _stop_and_kill_owned_worker(pid, deadline, pidfd=pidfd)
        _wait_owned_pid_exit(pid, deadline)
        if pgid == pid:
            _reap_owned_group(pid, deadline)
        _wait_owned_pid(pid, deadline)
    finally:
        if pidfd is not None:
            os.close(pidfd)


def _kill_and_reap(
    proc: Any,
    parent: Any,
    *,
    kill_process_group: bool,
    cleanup_control: Any | None = None,
    cleanup_ack: Any | None = None,
    worker_registration: Any | None = None,
) -> None:
    """Terminate and reap the owned process tree within one fixed cleanup wait."""
    deadline = time.monotonic() + REAP_TIMEOUT_S
    try:
        if kill_process_group and cleanup_control is not None:
            with suppress(BrokenPipeError, EOFError, OSError):
                cleanup_control.send("cleanup")
            cleanup_control.close()
            # Registration precedes caller code. Capture it promptly rather
            # than spending the whole cleanup budget waiting on a failed
            # guardian and leaving no time for final-owner fallback.
            registration_deadline = min(deadline, time.monotonic() + POLL_S * 4)
            identity = _registered_identity(worker_registration, registration_deadline)
            guardian_grace = min(1.0, max(0.0, deadline - time.monotonic()))
            proc.join(guardian_grace)
            if proc.is_alive():
                proc.kill()
                proc.join(max(0.0, deadline - time.monotonic()))
            acknowledged = False
            if cleanup_ack is not None:
                try:
                    if cleanup_ack.poll(0):
                        kind, _pid = cleanup_ack.recv()
                        acknowledged = kind == "cleanup_complete"
                except (EOFError, OSError, ValueError):
                    pass
            if not acknowledged:
                if identity is None:
                    identity = _registered_identity(worker_registration, deadline)
                if identity is not None:
                    _parent_cleanup_registered_worker(identity, deadline)
                else:
                    _parent_cleanup_unregistered_group(proc.pid, deadline)
            if proc.is_alive():
                raise RuntimeError("bounded-pass guardian cleanup exceeded its fixed wait")
        else:
            if kill_process_group:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (AttributeError, ProcessLookupError):
                    if proc.is_alive():
                        proc.kill()
            elif proc.is_alive():
                proc.kill()
            proc.join(max(0.0, deadline - time.monotonic()))
            if proc.is_alive():
                proc.kill()
                proc.join(max(0.0, deadline - time.monotonic()))
                raise RuntimeError("bounded-pass process cleanup exceeded its fixed wait")
    finally:
        parent.close()
        for connection in (cleanup_ack, worker_registration):
            if connection is not None:
                with suppress(BaseException):
                    connection.close()


def _supervise_with_killable_receive(
    proc: Any,
    parent: Any,
    *,
    timeout_s: float,
    on_message: Callable[[str, Any], bool],
    poll_s: float,
    deadline: float | None,
    kill_process_group: bool,
    cleanup_control: Any | None,
    cleanup_ack: Any | None,
    worker_registration: Any | None,
) -> BoundedPassOutcome:
    """Receive on a daemon thread so a partial frame cannot trap supervision.

    ``multiprocessing.Connection.poll`` means that bytes are readable, not that
    a complete framed pickle is available. Keeping ``recv`` off the supervisor
    thread lets the deadline kill the worker group even when a child stopped
    halfway through a message. The callback still runs only on this supervisor
    thread, so a timed-out receive cannot publish or mutate caller state late.
    """
    inbox: queue.Queue[tuple[str, Any]] = queue.Queue()
    absolute_deadline = time.monotonic() + timeout_s if deadline is None else deadline
    terminal: tuple[str, Any] | None = None
    died = False
    reader_closed = False

    def reader() -> None:
        try:
            while True:
                inbox.put(("message", parent.recv()))
        except BaseException as exc:
            inbox.put(("closed", exc))

    reader_thread = threading.Thread(target=reader, name="bounded-pass-recv", daemon=True)
    reader_thread.start()

    def consume(item: tuple[str, Any]) -> bool:
        nonlocal reader_closed, terminal
        state, value = item
        if state != "message":
            reader_closed = True
            return False
        kind, payload = value
        if on_message(str(kind), payload):
            terminal = (str(kind), payload)
            return True
        return False

    try:
        while terminal is None and time.monotonic() < absolute_deadline:
            remaining = max(0.0, absolute_deadline - time.monotonic())
            try:
                item = inbox.get(timeout=min(poll_s, remaining))
            except queue.Empty:
                if not proc.is_alive():
                    if reader_closed:
                        died = terminal is None
                        break
                    # A complete message can still be deserializing in the
                    # receiver after its sender exited. Keep it eligible until
                    # the caller's absolute deadline; EOF/malformed input wakes
                    # this loop through the explicit ``closed`` item.
                    while terminal is None and time.monotonic() < absolute_deadline:
                        try:
                            wait = min(poll_s, absolute_deadline - time.monotonic())
                            pending = inbox.get(timeout=wait)
                        except queue.Empty:
                            continue
                        if pending[0] == "closed":
                            break
                        consume(pending)
                    died = terminal is None
                    break
                continue
            consume(item)
            if reader_closed and terminal is None and not proc.is_alive():
                died = True
                break

        # Drain only the queue snapshot that is already complete *and* only
        # while budget remains. A producer cannot extend this loop by streaming
        # behind it, and callbacks never begin after the absolute deadline.
        queued = inbox.qsize()
        for _ in range(queued):
            if terminal is not None or time.monotonic() >= absolute_deadline:
                break
            try:
                consume(inbox.get_nowait())
            except queue.Empty:
                break
        died = died and terminal is None
    finally:
        _kill_and_reap(
            proc,
            parent,
            kill_process_group=kill_process_group,
            cleanup_control=cleanup_control,
            cleanup_ack=cleanup_ack,
            worker_registration=worker_registration,
        )
        reader_thread.join(poll_s * 4)
        if reader_thread.is_alive():
            raise RuntimeError("bounded-pass receiver thread did not stop after cleanup")
    return BoundedPassOutcome(terminal=terminal, died=died, exit_code=proc.exitcode)
