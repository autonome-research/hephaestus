# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Helpers the Stage 13 solver suites (13B placement, 13C parameter) share."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hephaestus.core.project_store.layout import ProjectLayout

from opstore import OpStore

__all__ = ["kappa_reads_outside_the_pin", "proposal_document"]


def kappa_reads_outside_the_pin(suite: Path) -> list[str]:
    """Every ``["kappa"]`` subscript in ``suite`` not inside a ``KAPPA_MATCH_REL`` function.

    The durable half of the 2026-09-01 repair. ``TRANSFORM_MATCH_EPS`` (13B) and
    ``PARAM_MATCH_EPS`` (13C) are both ``tol * FACTOR * kappa``, so whoever
    supplies ``kappa`` sets the accuracy budget the gate grades against; the
    Gates preamble says the *fixture* supplies it. Fixing the one call site that
    read the solver's own number would leave the next one free to regress, so
    the rule is asserted over each suite's source instead: the solver's reported
    ``kappa`` may be read only where it is being **held to** the recording.

    ``suite`` is the directory scanned, so each suite still asserts over its own
    files only. Matched by AST, never by substring, so that prose about the rule
    — every docstring here included — cannot trip it.
    """
    offenders: list[str] = []
    for path in sorted(suite.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        tree = ast.parse(source)
        functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
        for node in ast.walk(tree):
            if not isinstance(node, ast.Subscript) or not isinstance(node.slice, ast.Constant):
                continue
            if node.slice.value != "kappa":
                continue
            enclosing = [
                function
                for function in functions
                if function.lineno <= node.lineno <= (function.end_lineno or function.lineno)
            ]
            innermost = max(enclosing, key=lambda function: function.lineno, default=None)
            scope = (
                "\n".join(lines[innermost.lineno - 1 : innermost.end_lineno])
                if innermost is not None and innermost.end_lineno is not None
                else source
            )
            if "KAPPA_MATCH_REL" not in scope:
                offenders.append(f"{path.name}:{node.lineno}: {lines[node.lineno - 1].strip()}")
    return offenders


def proposal_document(layout: ProjectLayout, store: OpStore, record: Any) -> Mapping[str, Any]:
    """The stored proposal document a record's ``proposal_id`` names."""
    from hephaestus.core.project_store.proposals import ProposalSet

    return ProposalSet(layout, store).document(record.proposal_id)
