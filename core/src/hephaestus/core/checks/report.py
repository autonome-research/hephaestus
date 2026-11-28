# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""The ``heph check --json`` body, as one shared function with two callers.

``INTERFACE.md`` §6.3 and §19 item 5: ``GET /parts/{part}/checks`` and
``GET /checks`` serialize the :class:`~hephaestus.core.types.CheckReport`
through **the same function** ``heph check --json`` uses, so the e2e can compare
browser DOM badges against a subprocess ``heph check --json`` and assert
byte-parity on the canonical JSON. One serializer, two callers, no second
implementation (mission rule 6).

The CLI held two things the HTTP route also needs and neither was standalone:
the *assembly* of the lock-free per-part geometry sources each check measures
against, and the serialization. Both move here. Neither performs an
authorization check — ``heph check`` is an operator on the filesystem and the
route is a ``WorkspacePrincipal`` bearer — so each caller applies its own.

Badge vocabulary (``INTERFACE.md`` §6.3, closed): ``pass``, ``fail``, ``error``,
``not_run``. :func:`badge` is the only place the mapping from a
:class:`~hephaestus.core.types.CheckResult` to that vocabulary is made, and
``not_run`` is a state of its own — silence never reads as a pass.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Final, cast

from hephaestus.core.checks.engine import CheckSet, run_bundle
from hephaestus.core.checks.inputs import project_check_inputs, reject_inputs
from hephaestus.core.checks.facade import GeometrySource
from hephaestus.core.project_store.layout import ProjectLayout, load_project
from hephaestus.core.project_store.projections import SnapshotIssue, SnapshotRejectedError
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.types import CheckReport, CheckResult
from opstore.types import JSONValue

from opstore import OpStore

__all__ = ["BADGES", "badge", "project_check_report", "report_json"]

#: ``INTERFACE.md`` §6.3 — the closed badge vocabulary.
BADGES: Final[tuple[str, ...]] = ("pass", "fail", "error", "not_run")


def project_check_report(
    layout: ProjectLayout, store: OpStore, *, project: bool = False
) -> CheckReport:
    """Run the project's ``checks/*.py`` set against each part's current artifact.

    Exactly what ``heph check`` does: lock-free reads of every part's last
    ``current`` artifact (``architecture.md`` §3.5), a scratch dir for the
    kernel-side geometry sources, and — when ``project`` is set — a recorded
    coherent project snapshot, whose refusal raises
    :class:`~hephaestus.core.project_store.projections.SnapshotRejectedError`
    for the caller to render in its own idiom.

    Each source is the build's FULL §7 namespace, not the ``"part"``-only view
    this used to build (audit-2026-09-04 B-1). A check addressing
    ``"<part>/<label>"`` or a tag was returning ``pass: false`` with an
    ``AddressingError`` buried in ``measured`` — a failing acceptance check for
    a correct design, which is a worse failure than a refusal.
    """
    from hephaestus.core.executor.artifact_geometry import published_source_for
    from hephaestus.core.project_store.store import blob_hash_of_ref

    publisher = Publisher(layout, store)
    layout.store_root.mkdir(parents=True, exist_ok=True)
    sources: dict[str, GeometrySource] = {}

    def require_fresh_sources() -> None:
        # Default checks also measure published artifacts, not the live edited
        # script. A green report over a stale current build would assert a fit
        # for geometry that the operator has already changed. Reuse the same
        # core freshness authority as `heph part show` and GET /build, and
        # refuse rather than laundering unknown freshness into a pass.
        issues = []
        for part in layout.part_names():
            current = publisher.current_result(part)
            if current is None or current.artifact_ref is None:
                continue  # absent geometry remains the check engine's own error
            freshness = publisher.freshness(part)
            if freshness is None or not freshness.fresh:
                issues.append(SnapshotIssue(
                    part=part,
                    kind="stale",
                    detail=(
                        "check source build inputs are stale or freshness is unavailable; "
                        "rebuild before checking"
                    ),
                    names=() if freshness is None else freshness.changed_inputs,
                ))
        if issues:
            raise SnapshotRejectedError(
                "checks cannot run against stale or unverified current builds",
                issues=tuple(issues),
            )

    require_fresh_sources()
    inputs = None if project else project_check_inputs(layout, store)
    if inputs is not None and not inputs.fresh:
        reject_inputs()
    with tempfile.TemporaryDirectory(prefix="heph-check-", dir=layout.store_root) as scratch:
        snapshot_ref: str | None = None
        program = None
        if project:
            from hephaestus.core.cam_check import SnapshotProgramContext
            from hephaestus.core.registry import RegistrySet

            snapshot = publisher.projections.assemble_snapshot(layout.part_names())
            snapshot_ref = snapshot.ref
            registries = RegistrySet.open(layout.root)
            context = SnapshotProgramContext(
                layout,
                store,
                snapshot_ref=snapshot_ref,
                scratch=Path(scratch),
                tools=registries.tools,
                materials=registries.materials,
            )
            program = context.program
            parts = cast("dict[str, dict[str, JSONValue]]", snapshot.manifest["parts"])
            for part, entry in parts.items():
                ref = str(entry["artifact_ref"])
                bundle_ref = entry.get("bundle_ref")
                bundle = (
                    json.loads(store.blobs.get(blob_hash_of_ref(bundle_ref)))
                    if isinstance(bundle_ref, str)
                    else None
                )
                sources[part] = published_source_for(
                    store, artifact_ref=ref, part=part, bundle=bundle, scratch_dir=Path(scratch)
                )
        else:
            assert inputs is not None
            for part, bundle in inputs.bundles.items():
                sources[part] = published_source_for(
                    store,
                    artifact_ref=bundle["result"]["artifact_ref"],
                    part=part,
                    bundle=bundle,
                    scratch_dir=Path(scratch),
                )

        check_set = CheckSet(layout.checks_dir, store)
        # Both branches of this function are project-scope in the subject
        # sense — the run measures the project's whole check set over every
        # part's current build — so the subject is declared as one
        # (J-agent-results-9). It used to pass the PROJECT name as ``part``,
        # which made ``heph check --json`` and ``GET /checks`` report
        # ``{"scope": "part", "part": "<project>"}``: a part that does not
        # exist, in the one field a reader uses to address one.
        check_bundle = check_set.capture()
        if inputs is not None and dict(check_bundle.state.files) != inputs.checks:
            reject_inputs()
        report = run_bundle(
            check_bundle,
            sources,
            part=None,
            scope="project",
            project=load_project(layout.root).manifest.name,
            project_snapshot_ref=snapshot_ref,
            program=program,
        )
        # Reject an input edit racing the measurement as well as one already
        # present on entry. This is not a snapshot certification of concurrent
        # writes; project=True remains the coherent-snapshot mode.
        require_fresh_sources()
        if inputs is not None:
            after = project_check_inputs(layout, store)
            if after.identity != inputs.identity or not after.fresh:
                reject_inputs()
            report = replace(report, input_identity=inputs.identity)
        return report


def report_json(report: CheckReport) -> dict[str, JSONValue]:
    """The exact document ``heph check --json`` prints.

    A one-line delegation on purpose: the serialization already lives on the
    record, and a second rendering of it — however small — is the duplication
    mission rule 6 forbids. This function exists to be the *named* joint the
    HTTP route and the CLI both call, so a future divergence has to be a
    deliberate edit here rather than a quiet drift there.
    """
    return report.to_json()


def badge(result: CheckResult | None) -> str:
    """The §6.3 badge for one check outcome; ``None`` is ``not_run``.

    ``not_run`` is a first-class state, never collapsed into a pass: a check the
    run did not reach is not a check that passed. ``error`` outranks ``fail``
    because a check that could not be *evaluated* has no verdict to report — and
    :func:`hephaestus.core.checks.engine.run_checks` records exactly that as a
    ``measured.error`` (a predicate that raised) or a ``measured.unverifiable``
    (a bounded measurement the wall-clock ceiling cut short, ``COMPARE.md`` §5 /
    ``KINEMATICS.md`` §4). Both are ``error``: the badge vocabulary is closed at
    four values (§6.3) and neither may read as a ``fail``, which would assert a
    verdict the engine explicitly declined to give.
    """
    if result is None:
        return "not_run"
    measured = result.measured
    if isinstance(measured, dict) and ("error" in measured or "unverifiable" in measured):
        return "error"
    return "pass" if result.passed else "fail"
