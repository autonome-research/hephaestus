"""Fixtures for the Gate G8B (solid comparison) evidence suite.

Two heavy fixtures, both session-scoped: the STEP bytes (OCCT stamps a timestamp
into the STEP header, so they are authored once and handed round — identical
bytes are the premise of every hash-attribution clause below) and the packaged
Node sidecar the end-to-end convergence clause drives.
"""

from __future__ import annotations

import pytest
from _g8b import StepFixtures, make_step_fixtures
from _shared.fixtures import project as project
from _shared.fixtures import sidecar_dist as sidecar_dist


@pytest.fixture(scope="session")
def steps(tmp_path_factory: pytest.TempPathFactory) -> StepFixtures:
    return make_step_fixtures(tmp_path_factory.mktemp("step-fixtures"))
