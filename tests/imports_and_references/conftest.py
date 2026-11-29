"""Fixtures for the Gate G8A (ingest) evidence suite.

Two heavy fixtures, both session-scoped: the STEP fixture bytes (authored once
because OCCT stamps a timestamp into the header, and identical bytes are the
whole point) and the packaged Node sidecar the two bench clauses drive.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from _g8a import StepFixtures, make_step_fixtures
from _shared.fixtures import project as project
from _shared.fixtures import sidecar_dist as sidecar_dist
from hephaestus.testing.tools_fixture import Project, make_project


@pytest.fixture(scope="session")
def steps(tmp_path_factory: pytest.TempPathFactory) -> StepFixtures:
    return make_step_fixtures(tmp_path_factory.mktemp("step-fixtures"))


@pytest.fixture
def bare_project(tmp_path: Path) -> Iterator[Project]:
    """The same, with no ledger: for the clauses whose subject *is* the ledger."""
    p = make_project(tmp_path / "proj", seed_ledger=False)
    try:
        yield p
    finally:
        p.close()
