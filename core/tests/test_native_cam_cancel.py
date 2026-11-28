"""CAM run stop/current-commit ordering, including concurrent late stop."""
from __future__ import annotations

import threading
import unittest

from hephaestus.core.native_cam_cancel import CamCancellation, CamStopped, current, scoped


class CamCancelOrdering(unittest.TestCase):
    def test_stop_before_commit_is_barrier(self) -> None:
        token = CamCancellation()
        self.assertEqual(token.cancel(), "cancel_requested")
        with scoped(token):
            self.assertIs(current(), token)
            with token.lock, self.assertRaises(CamStopped):
                token.check()
        self.assertIsNone(current())
        self.assertFalse(token.committed)

    def test_stop_waits_for_committed_projection_and_reports_it(self) -> None:
        token = CamCancellation()
        entered = threading.Event()
        status: list[str] = []
        def stop() -> None:
            entered.set()
            status.append(token.cancel())
        with token.lock:
            t = threading.Thread(target=stop)
            t.start()
            self.assertTrue(entered.wait(2))
            # The publication holds the same gate until its actual commit.
            token.check()
            token.committed = True
        t.join(2)
        self.assertFalse(t.is_alive())
        self.assertEqual(status, ["already_committed"])
        self.assertFalse(token.cancelled)

    def test_second_run_is_independent(self) -> None:
        old, new = CamCancellation(), CamCancellation()
        self.assertEqual(old.cancel(), "cancel_requested")
        with scoped(new):
            current().check()  # type: ignore[union-attr]
        self.assertFalse(new.cancelled)
