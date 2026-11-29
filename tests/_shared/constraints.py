# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""The Stage 8C constraint surface, driven through the dispatcher as a model does.

Shared by the G8C (assemblies and constraints) and G11B (mounting interfaces)
suites, which assert on the same ``declare_constraint`` / ``check_assembly``
tools.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, cast

from hephaestus.agent_bridge.dispatch import Principal
from hephaestus.testing.tools_fixture import ORCH, Project

__all__ = ["assumed", "check", "declare", "outcome"]


def assumed(reason: str = "no requirement covers this interface yet") -> dict[str, Any]:
    """The ``assumed`` provenance an entry that cites no requirement must carry."""
    return {"assumed": True, "reason": reason}


def declare(
    project: Project,
    constraint_id: str,
    kind: str,
    a: str,
    b: str,
    *,
    principal: Principal = ORCH,
    provenance: Mapping[str, Any] | None = None,
    **values: Any,
) -> dict[str, Any]:
    """``declare_constraint`` through the dispatcher; returns the tool result."""
    entry: dict[str, Any] = {
        "id": constraint_id,
        "kind": kind,
        "a": a,
        "b": b,
        "provenance": dict(provenance) if provenance is not None else assumed(),
    }
    entry.update(values)
    return cast("dict[str, Any]", project.call("declare_constraint", entry, principal=principal))


def check(
    project: Project, ids: Sequence[str] | None = None, *, principal: Principal = ORCH
) -> dict[str, Any]:
    """``check_assembly`` through the dispatcher; returns the ``AssemblyStatus`` JSON."""
    arguments: dict[str, Any] = {} if ids is None else {"ids": list(ids)}
    result = cast("dict[str, Any]", project.call("check_assembly", arguments, principal=principal))
    assert result["status"] == "ok", result
    return cast("dict[str, Any]", result["assembly"])


def outcome(status: Mapping[str, Any], constraint_id: str) -> dict[str, Any]:
    """One constraint's row out of an ``AssemblyStatus`` document."""
    for item in cast("Sequence[Any]", status["constraints"]):
        row = cast("dict[str, Any]", item)
        if row["id"] == constraint_id:
            return row
    raise AssertionError(f"no constraint {constraint_id!r} in {json.dumps(dict(status))}")
