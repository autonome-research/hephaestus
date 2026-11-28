# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0

"""``hephaestus.testing.bwrap``: a missing sandbox skips, unless CI requires it.

The policy ``HEPHAESTUS_REQUIRE_SIDECAR`` applies to Node, applied to
bubblewrap: unset (a developer's machine) the condition is a skip; set (every
CI job that installs bubblewrap) it is a failure that names the variable.
"""

from __future__ import annotations

import sys

import pytest
from hephaestus.testing import bwrap


@pytest.fixture
def no_bwrap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bwrap, "find_bwrap", lambda: None)
    monkeypatch.delenv(bwrap.REQUIRE_BWRAP_ENV, raising=False)


def test_unavailable_is_a_skip_when_not_required(no_bwrap: None) -> None:
    assert bwrap.bwrap_available() is False
    with pytest.raises(pytest.skip.Exception, match="needs the sandbox"):
        bwrap.skip_without_bwrap("needs the sandbox")
    mark = bwrap.needs_bwrap("needs the sandbox")
    assert mark.name == "skipif"
    assert mark.args == (True,)
    assert mark.kwargs["reason"] == "needs the sandbox"


def test_unavailable_fails_by_name_when_required(
    no_bwrap: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(bwrap.REQUIRE_BWRAP_ENV, "1")
    with pytest.raises(bwrap.BwrapUnavailable, match="HEPHAESTUS_REQUIRE_BWRAP=1"):
        bwrap.skip_without_bwrap("needs the sandbox")
    with pytest.raises(bwrap.BwrapUnavailable, match="needs the sandbox"):
        bwrap.bwrap_unavailable("needs the sandbox")
    # A mark cannot fail a test, so the declaration itself refuses.
    with pytest.raises(bwrap.BwrapUnavailable):
        bwrap.needs_bwrap("needs the sandbox")


def test_available_never_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bwrap, "find_bwrap", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv(bwrap.REQUIRE_BWRAP_ENV, "1")
    bwrap.skip_without_bwrap("needs the sandbox")  # returns
    assert bwrap.needs_bwrap("needs the sandbox").args == (False,)
