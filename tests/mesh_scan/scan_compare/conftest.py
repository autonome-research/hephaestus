# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Fixtures for the Gate G12C (scan scoring, surface, corpus) suite.

Session-scoped meshes, because every one is a pure function of a tessellation
the renderer produces once: rebuilding them per test would buy nothing and cost
a tessellation plus a trimesh export per case.
"""

from __future__ import annotations

import pytest
from _g12c import Fixtures, make_fixtures
from _shared.fixtures import project as project


@pytest.fixture(scope="session")
def meshes() -> Fixtures:
    return make_fixtures()
