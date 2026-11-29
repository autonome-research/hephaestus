# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Project-setup scaffolding shared by the stage suites under ``tests/``.

Only *mechanism* lives here: how a project tree is written, how a part is
built and published, how a part is authored through the model's own tools.
Every suite still authors its own fixture *content* (part scripts, globals,
constraint entries) in its own ``_gNN.py``, so a gate assertion can never be
satisfied by a change to another suite's fixture.

Importable because ``tests/conftest.py`` puts ``tests/`` on ``sys.path``; a
subprocess child that imports a stage helper module must put it there too.
"""
