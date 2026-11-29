# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Writing, building and reopening the real projects the stage suites assert on.

Two project shapes recur across the suites, and each has one writer here:

* the **layout-level** tree (``write_project``): a ``name``/``units`` manifest,
  ``parts/`` and optionally ``globals.py``, loaded into a
  :class:`~hephaestus.core.project_store.layout.ProjectLayout` and driven through
  the executor + :class:`~hephaestus.core.project_store.publication.Publisher`
  directly (Stages 0B, 9, 13);
* the **dispatcher-level** project (``make_dispatch_project``): the
  ``[project]`` tree :func:`hephaestus.testing.projects.scaffold_project`
  writes, plus a real :class:`~hephaestus.agent_bridge.dispatch.ToolDispatcher`
  and the seeded minimal ledger (Stages 8C, 11B).

The part scripts and globals are always the caller's.
"""

from __future__ import annotations

import shutil
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from hephaestus.agent_bridge.cad_ops import CadOps
from hephaestus.agent_bridge.dispatch import ToolDispatcher
from hephaestus.core.executor.runner import BuildRequest, run_build
from hephaestus.core.executor.sandbox.unsafe import UnsafeLocalBackend
from hephaestus.core.project_store.layout import ProjectLayout, load_project, open_store
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.store import ProjectStore
from hephaestus.testing.ledger import seed_minimal_ledger
from hephaestus.testing.projects import scaffold_project
from hephaestus.testing.tools_fixture import Project

from opstore import OpStore, canonical_json

__all__ = [
    "build_part",
    "copy_project",
    "make_dispatch_project",
    "open_built_project",
    "open_handle",
    "write_project",
]


def write_project(
    root: Path,
    parts: Mapping[str, str],
    *,
    name: str,
    globals_source: str | None = None,
    manifest_extra: str = "",
) -> ProjectLayout:
    """Write a minimal real project tree under ``root`` and load its layout."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "hephaestus.toml").write_text(
        f'name = "{name}"\nunits = "mm"\n{manifest_extra}', encoding="utf-8"
    )
    if globals_source is not None:
        (root / "globals.py").write_text(globals_source, encoding="utf-8")
    parts_dir = root / "parts"
    parts_dir.mkdir(exist_ok=True)
    for part, script in parts.items():
        (parts_dir / f"{part}.py").write_text(script, encoding="utf-8")
    return load_project(root)


def build_part(
    publisher: Publisher,
    layout: ProjectLayout,
    part: str,
    *,
    build_dir: str | None = None,
    sync_hc_state: bool = False,
) -> None:
    """Freeze, build and publish one part through the ordinary pipeline.

    ``build_dir`` names the scratch directory under ``<store>/builds`` (default
    ``<part>-<len(part)>``). ``sync_hc_state`` syncs the hc projection from the
    worker's own ``hc_state`` before publishing, exactly as
    ``core/cli.py``'s build does: a part that READS a project parameter
    publishes against a projection that never recorded the name otherwise, and
    publication refuses it as a consumed name no longer defined.
    """
    frozen = publisher.freeze_inputs(part)
    build = run_build(
        BuildRequest(part=part, script=frozen.script, globals_source=frozen.globals_source),
        backend=UnsafeLocalBackend(),
        out_dir=layout.store_root / "builds" / (build_dir or f"{part}-{len(part)}"),
    )
    assert build.result.status == "ok", build.result.error
    if sync_hc_state:
        hc_state = build.worker_result.get("hc_state")
        if isinstance(hc_state, dict):
            live = publisher.projections.state().hc_state
            if canonical_json(dict(live)) != canonical_json(dict(hc_state)):
                publisher.projections.apply_hc_state(
                    hc_state, reason="globals.py or project parameters changed"
                )
    outcome = publisher.publish_build(build, op_id=f"build-{part}-{build.result.artifact_ref}")
    assert outcome.kind == "current", outcome.details


def open_built_project(
    root: Path,
    parts: Mapping[str, str],
    *,
    name: str,
    unbuilt: Collection[str] = (),
    globals_source: str | None = None,
    build_dir: str | None = None,
    sync_hc_state: bool = False,
) -> tuple[ProjectLayout, OpStore]:
    """Write ``parts``, then build and publish every one not in ``unbuilt``.

    ``build_dir`` here is a suffix: each part builds into ``<part>-<build_dir>``.
    """
    layout = write_project(root, parts, name=name, globals_source=globals_source)
    store = open_store(layout)
    publisher = Publisher(layout, store)
    for part in parts:
        if part not in unbuilt:
            build_part(
                publisher,
                layout,
                part,
                build_dir=f"{part}-{build_dir}" if build_dir is not None else None,
                sync_hc_state=sync_hc_state,
            )
    return layout, store


@contextmanager
def open_handle(root: Path) -> Iterator[tuple[ProjectLayout, OpStore]]:
    """A fresh layout + store on an existing project, closed on exit."""
    layout = load_project(root)
    store = open_store(layout)
    try:
        yield layout, store
    finally:
        store.close()


def copy_project(source: Path, target: Path) -> tuple[ProjectLayout, OpStore]:
    """A byte copy of a built project, for a test that must mutate one."""
    shutil.copytree(source, target)
    layout = load_project(target)
    return layout, open_store(layout)


def make_dispatch_project(
    root: Path, *, name: str, globals_source: str, parts: Mapping[str, str]
) -> Project:
    """A real ``[project]`` tree carrying ``parts`` + dispatcher, ledger seeded.

    The ledger is seeded because ``VALIDATION.md`` §2 refuses ``build_part``
    without one — a precondition of the clauses that use this, never their
    subject.
    """
    scaffold_project(root, name=name, globals_src=globals_source, seed_ledger=False)
    for part, script in parts.items():
        (root / "parts" / f"{part}.py").write_text(script, encoding="utf-8")
    layout = load_project(root)
    store = open_store(layout)
    cad = CadOps(layout, store, backend=UnsafeLocalBackend())
    dispatcher = ToolDispatcher(ProjectStore(layout, store), cad=cad)
    seed_minimal_ledger(cad)
    return Project(root=root, layout=layout, store=store, cad=cad, dispatcher=dispatcher, _n=[0])
