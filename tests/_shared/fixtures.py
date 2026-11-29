# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Pytest fixtures more than one stage suite uses verbatim.

A suite opts in by importing the fixture into its own ``conftest.py``
(``from _shared.fixtures import project as project``); the redundant alias is
what tells ruff the import is a deliberate re-export.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from hephaestus.testing.sidecar import build_agent_dist
from hephaestus.testing.tools_fixture import Project, make_project

__all__ = ["project", "sidecar_dist"]


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    """A real project + dispatcher, ledger seeded so builds are not gated."""
    p = make_project(tmp_path / "proj")
    try:
        yield p
    finally:
        p.close()


@pytest.fixture(scope="session")
def sidecar_dist() -> Path:
    """The staged sidecar, built once per session through the ONE resolver.

    ``hephaestus.testing.sidecar.build_agent_dist`` is the resolver every
    sidecar-backed suite uses (J-mirrors-and-dx-25): it finds pnpm the way
    ``scripts/bootstrap.sh`` does, honours ``HEPHAESTUS_SKIP_SIDECAR_BUILD``
    against a freshness-checked stage, and refuses by name under
    ``HEPHAESTUS_REQUIRE_SIDECAR``. The G8A/G8B suites used to run ``pnpm --dir
    agent build`` themselves — an invocation no document teaches, because
    ``--dir`` bypasses the ``packageManager`` pin — and so was one CI's guards
    could not see.
    """
    built = build_agent_dist()
    if built is None:
        pytest.skip("no Node/pnpm toolchain; this suite needs the packaged sidecar")
    return built
