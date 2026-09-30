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
    the contained child subreaper for that worker tree; it kills the group and
    reaps the leader and every adopted descendant without changing the caller's
    process-global state or waiting on unrelated children.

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
    if kill_process_group:
        guardian_read, cleanup_control = ctx.Pipe(duplex=False)
        proc = ctx.Process(
            target=_reaping_guardian,
            args=(guardian_read, child, write_end, args),
        )
    else:
        proc = ctx.Process(target=child, args=(write_end, *args))
    proc.start()
    write_end.close()
    if guardian_read is not None:
        guardian_read.close()
    if time.monotonic() >= absolute_deadline:
        _kill_and_reap(
            proc,
            parent,
            kill_process_group=kill_process_group,
            cleanup_control=cleanup_control,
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
    )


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
        )
    return BoundedPassOutcome(terminal=terminal, died=died, exit_code=proc.exitcode)


def _enable_child_subreaper() -> None:
    """Contain Linux subreaper state inside the dedicated guardian process."""
    import ctypes

    pr_set_child_subreaper = 36
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.prctl(pr_set_child_subreaper, 1, 0, 0, 0)
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _signal_worker_group(worker: Any) -> None:
    """Terminate the owned worker group across its ``setsid`` startup race."""
    try:
        os.killpg(worker.pid, signal.SIGKILL)
    except (AttributeError, ProcessLookupError):
        if worker.is_alive():
            worker.kill()


def _reap_adopted_children(deadline: float) -> bool:
    """Reap only children adopted by this otherwise childless guardian."""
    while True:
        try:
            pid, _status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return True
        if pid > 0:
            continue
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)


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


def _reaping_guardian(
    control: Any,
    child: Callable[..., None],
    write_end: Any,
    args: tuple[Any, ...],
) -> None:  # pragma: no cover - exercised through real subprocess tests
    """Own, terminate and reap one worker tree without touching caller state.

    The guardian is intentionally childless except for the bounded worker. Its
    Linux subreaper status therefore makes only that worker's orphaned
    descendants eligible for ``waitpid``; unrelated application children can
    neither be adopted nor stolen. The worker retains its own process group for
    immediate SIGKILL termination, while the guardian remains alive to reap.
    """
    try:
        _enable_child_subreaper()
        ctx = multiprocessing.get_context("spawn")
        worker = ctx.Process(target=child, args=(write_end, *args))
        worker.start()
        write_end.close()
        while worker.is_alive():
            try:
                if control.poll(POLL_S):
                    control.recv()
                    break
            except (EOFError, OSError):
                break
            worker.join(POLL_S)

        # A dead leader may still have running descendants. Always signal its
        # group, not only on a parent-requested timeout/terminal cleanup.
        _signal_worker_group(worker)
        worker.join(REAP_TIMEOUT_S)
        if worker.is_alive():
            os._exit(70)
        # Close the startup race: the first group signal may have preceded the
        # worker's setsid(). Once the leader is reaped, signal that group again.
        _signal_worker_group(worker)
        deadline = time.monotonic() + REAP_TIMEOUT_S
        if not _reap_adopted_children(deadline):
            os._exit(70)
        exit_code = worker.exitcode
        control.close()
        _exit_like_worker(exit_code)
    except BaseException:
        with suppress(BaseException):
            write_end.close()
        with suppress(BaseException):
            control.close()
        os._exit(70)


def _kill_and_reap(
    proc: Any,
    parent: Any,
    *,
    kill_process_group: bool,
    cleanup_control: Any | None = None,
) -> None:
    """Terminate and reap the owned process tree within a fixed cleanup wait."""
    try:
        if kill_process_group and cleanup_control is not None:
            try:
                cleanup_control.send("cleanup")
            except (BrokenPipeError, EOFError, OSError):
                pass
            finally:
                cleanup_control.close()
            proc.join(REAP_TIMEOUT_S)
            if proc.is_alive():
                proc.kill()
                proc.join(REAP_TIMEOUT_S)
                raise RuntimeError("bounded-pass guardian could not reap its owned descendants")
        else:
            if kill_process_group:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (AttributeError, ProcessLookupError):
                    if proc.is_alive():
                        proc.kill()
            elif proc.is_alive():
                proc.kill()
            proc.join(REAP_TIMEOUT_S)
            if proc.is_alive():
                proc.kill()
                proc.join(REAP_TIMEOUT_S)
                raise RuntimeError("bounded-pass process cleanup exceeded its fixed wait")
    finally:
        parent.close()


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

    threading.Thread(target=reader, name="bounded-pass-recv", daemon=True).start()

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
        )
    return BoundedPassOutcome(terminal=terminal, died=died, exit_code=proc.exitcode)
