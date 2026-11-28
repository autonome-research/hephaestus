# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Shared plumbing for the deterministic scenario suite (not a test module).

Every scenario drives the REAL product surface — ``heph`` CLI main, the
engine's store/constraint/registry APIs — in a throwaway project under
``tmp_path``. Fixture author tools (``tests/fixtures/synthetic_scenarios/**``)
supply deterministic input files only; expectations are computed here and in
the test modules, independently of those tools' arithmetic.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "synthetic_scenarios"

for _tool in ("handle", "scan", "rack"):
    _path = str(FIXTURES / _tool)
    if _path not in sys.path:
        sys.path.insert(0, _path)

UNSAFE = "--unsafe-local-executor"

#: G-code motion words that must never appear in any persisted or printed
#: product artifact (the D2 no-emission mandate, as a text sweep).
GCODE_PATTERNS = ("G0 X", "G1 X", "G2 X", "G3 X", "M30", "M6 T", "G28", "G54\n")


def run_cli(*argv: str) -> tuple[int, str, str]:
    """In-process ``heph`` invocation: ``(exit_code, stdout, stderr)``.

    ``SystemExit`` from argparse is folded back into its exit code so usage
    lanes (exit 2) are assertable like every other lane.
    """
    from hephaestus.core.cli import main as heph_main

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = heph_main(list(argv))
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, out.getvalue(), err.getvalue()


@contextlib.contextmanager
def project_cwd(root: Path) -> Iterator[Path]:
    """chdir into ``root`` (CLI verbs resolve the project from the cwd)."""
    previous = Path.cwd()
    os.chdir(root)
    try:
        yield root
    finally:
        os.chdir(previous)


def init_project(root: Path) -> Path:
    code, _out, err = run_cli("init", str(root))
    assert code == 0, err
    return root


def build_part(root: Path, part: str) -> dict[str, Any]:
    """``heph build <part> --json`` with the local executor; must succeed."""
    with project_cwd(root):
        code, out, err = run_cli("build", part, "--json", UNSAFE)
    assert code == 0, f"build {part} failed: {err}\n{out}"
    payload = json.loads(out)
    assert payload["status"] == "ok"
    return payload


def declare_constraints(root: Path, entries: list[dict[str, Any]]) -> None:
    """Declare constraint entries through the engine's ConstraintSet.

    This is the same write path the ``declare_constraint`` model tool uses;
    supplying the entries deterministically is the fixture's job, not the
    product's.
    """
    from hephaestus.core.project_store.constraints import ConstraintSet
    from hephaestus.core.project_store.layout import load_project, open_store

    layout = load_project(root)
    store = open_store(layout)
    try:
        constraints = ConstraintSet(layout, store)
        for entry in entries:
            constraints.declare(entry)
    finally:
        store.close()
