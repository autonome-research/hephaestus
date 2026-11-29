# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Root conftest for the stage suites under ``tests/``.

It defines no fixtures. It exists so pytest's default (``prepend``) import mode
puts ``tests/`` itself on ``sys.path``, which is what makes the shared
scaffolding package :mod:`_shared` importable from every stage's ``_gNN.py``
helper module the same way those modules are importable from their own tests.

Stage directories opt in to the shared fixtures in :mod:`_shared.fixtures`
explicitly, by importing them into their own ``conftest.py``; nothing defined
here is visible to a suite that did not ask for it.
"""
