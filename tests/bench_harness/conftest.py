"""Fixtures for the Gate G8D (external evaluation) evidence suite.

One heavy fixture — the packaged Node sidecar the FakeModel run clause drives —
built once per session and skipped cleanly when Node is not available, exactly
as the G8A/G8B suites do it. Everything else in this suite is pure and offline.
"""

from __future__ import annotations

from _shared.fixtures import sidecar_dist as sidecar_dist
