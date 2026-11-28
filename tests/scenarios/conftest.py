# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Scenario suite conftest: repository-local, no shared state.

Each test module builds its own throwaway project(s) under ``tmp_path``; the
fixture tool directories are put on ``sys.path`` by ``_helpers`` at import.
Nothing here mutates the repository, and no test depends on another test's
project.
"""
