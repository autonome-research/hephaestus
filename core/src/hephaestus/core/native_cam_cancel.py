"""Run-scoped CAM stop and current-publication linearization (no lifetime ownership)."""
from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock


class CamCancellation:
    def __init__(self) -> None:
        self.lock = RLock()
        self.cancelled = False
        self.committed = False

    def cancel(self) -> str:
        with self.lock:
            if self.committed:
                return "already_committed"
            self.cancelled = True
            return "cancel_requested"

    def check(self) -> None:
        with self.lock:
            if self.cancelled:
                raise CamStopped("CAM run cancelled")


class CamStopped(Exception):
    pass


_active: ContextVar[CamCancellation | None] = ContextVar("native_cam_run_cancel", default=None)


def current() -> CamCancellation | None:
    return _active.get()


@contextmanager
def scoped(token: CamCancellation) -> Generator[None]:
    reset = _active.set(token)
    try:
        yield
    finally:
        _active.reset(reset)
