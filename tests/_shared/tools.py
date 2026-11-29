# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Driving a :class:`~hephaestus.testing.tools_fixture.Project` the way a model does.

Authoring, building and editing parts through the real tool dispatcher (and,
for ``rewrite``/``install_import``, the way an operator touches the tree).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from hephaestus.testing.tools_fixture import Project

__all__ = ["build_all", "build_ok", "install_import", "rewrite", "write_script"]


def install_import(root: Path, name: str, data: bytes) -> Path:
    """Put a file in the project's ``imports/`` the way an operator would."""
    target = root / "imports" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def write_script(project: Project, name: str, script: str) -> None:
    """Author a part through the model's own tools (create_part + write_part)."""
    created = cast("dict[str, Any]", project.call("create_part", {"name": name}))
    applied = cast(
        "dict[str, Any]",
        project.call(
            "write_part",
            {"name": name, "expected_hash": created["content_hash"], "script": script},
        ),
    )
    assert applied["applied"] is True, applied


def build_ok(project: Project, name: str, script: str | None = None) -> dict[str, Any]:
    """``build_part`` that must have succeeded; returns the tool result.

    With ``script``, author the part first (:func:`write_script`).
    """
    if script is not None:
        write_script(project, name, script)
    result = cast("dict[str, Any]", project.call("build_part", {"name": name}))
    assert result["status"] == "ok", result
    return result


def build_all(project: Project, *names: str) -> None:
    """``build_part`` every named part, each of which must have succeeded."""
    for name in names:
        build_ok(project, name)


def rewrite(project: Project, part: str, script: str) -> None:
    """Edit one part's script on disk, the way an operator or a quick edit would."""
    (project.root / "parts" / f"{part}.py").write_text(script, encoding="utf-8")
