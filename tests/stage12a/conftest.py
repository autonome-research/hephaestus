# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Fixtures for the Gate G12A (mesh and scan ingest) evidence suite.

The mesh fixtures are session-scoped and authored once: every one is a pure
function of the vertex arrays in ``_g12a.py``, so building them per test would
buy nothing and cost a trimesh export per case.
"""

from __future__ import annotations

import pytest
from _g12a import MeshFixtures, make_mesh_fixtures
from _shared.fixtures import project as project


@pytest.fixture(scope="session")
def meshes() -> MeshFixtures:
    return make_mesh_fixtures()
