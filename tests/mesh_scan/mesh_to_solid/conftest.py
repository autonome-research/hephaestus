# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Fixtures for the Gate G12B (mesh -> B-rep, sections, socket path) suite.

Session-scoped, because every mesh here is a pure function of a tessellation the
renderer produces once: rebuilding them per test would buy nothing and cost a
tessellation plus a trimesh export per case.
"""

from __future__ import annotations

import pytest
from _g12b import Fixtures, make_fixtures
from _shared.fixtures import project as project


@pytest.fixture(scope="session")
def meshes() -> Fixtures:
    return make_fixtures()
