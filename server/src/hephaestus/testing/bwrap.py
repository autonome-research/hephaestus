# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0

"""Skip-or-fail for the suites that need the bubblewrap sandbox.

Seventeen sites used to decide ``find_bwrap() is None`` -> skip on their own, so a
CI job that installs bubblewrap and then lost it (a renamed package, an image
change, a PATH regression) went green by skipping every sandboxed clause. This
is the one declaration, with the same policy :mod:`hephaestus.testing.sidecar`
applies to Node: with ``HEPHAESTUS_REQUIRE_BWRAP=1`` — set by every CI job that
installs bubblewrap — "bubblewrap unavailable" is a failure by name, not a skip.

Two forms, because the sites come in two shapes:

* :func:`needs_bwrap` — a ``skipif`` mark for ``requires_bwrap = …``,
  ``pytestmark = …`` and ``@…`` sites. When the requirement is set and bubblewrap is missing it
  raises at import, so the module fails to collect with the reason in the
  error rather than collecting as skips;
* :func:`skip_without_bwrap` / :func:`bwrap_unavailable` — for sites that
  decide inside a test or fixture (including the ones that also run the
  containment probe), which skip or raise :class:`BwrapUnavailable` there.
"""

from __future__ import annotations

import os
import sys
from typing import NoReturn

import pytest
from hephaestus.core.executor.sandbox.bwrap import find_bwrap

__all__ = [
    "REQUIRE_BWRAP_ENV",
    "BwrapUnavailable",
    "bwrap_available",
    "bwrap_unavailable",
    "needs_bwrap",
    "skip_without_bwrap",
]

#: Set by every CI job that installs bubblewrap. When it is ``"1"`` a missing
#: sandbox is a FAILURE rather than a skip.
REQUIRE_BWRAP_ENV = "HEPHAESTUS_REQUIRE_BWRAP"


class BwrapUnavailable(AssertionError):
    """Raised instead of skipping when :data:`REQUIRE_BWRAP_ENV` is set."""


def _required() -> bool:
    return os.environ.get(REQUIRE_BWRAP_ENV) == "1"


def bwrap_available() -> bool:
    """Whether this is Linux with a ``bwrap`` binary on PATH."""
    return sys.platform == "linux" and find_bwrap() is not None


def _failure(reason: str) -> BwrapUnavailable:
    return BwrapUnavailable(
        f"{reason}. {REQUIRE_BWRAP_ENV}=1 says this machine installed bubblewrap, "
        "so this is a regression rather than an environment fact "
        f"(platform={sys.platform!r}, bwrap={find_bwrap()!r})."
    )


def bwrap_unavailable(reason: str) -> NoReturn:
    """Skip with ``reason``, or raise :class:`BwrapUnavailable` when required."""
    __tracebackhide__ = True  # report the skip/failure at the calling test
    if _required():
        raise _failure(reason)
    pytest.skip(reason)


def skip_without_bwrap(reason: str) -> None:
    """Return when bubblewrap is available; otherwise :func:`bwrap_unavailable`."""
    __tracebackhide__ = True
    if not bwrap_available():
        bwrap_unavailable(reason)


def needs_bwrap(reason: str) -> pytest.MarkDecorator:
    """A ``skipif`` mark for tests that need bubblewrap.

    Raises :class:`BwrapUnavailable` at import when :data:`REQUIRE_BWRAP_ENV` is
    set and bubblewrap is missing: a mark cannot fail a test, and a module that
    fails to collect names itself and the reason.
    """
    available = bwrap_available()
    if not available and _required():
        raise _failure(reason)
    return pytest.mark.skipif(not available, reason=reason)
