# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Bounded, geometry-free identity for the ordinary project check read.

This is an optimistic read snapshot, not a lock on external filesystem writers.
Two matching scans validate acquisition; reports revalidate after measurement.
Geometry and namespaces are then read from the captured immutable bundles only.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from opstore import OpStore, sha256_bytes, sha256_canonical_json
from hephaestus.core.project_store.layout import ProjectLayout, load_project
from hephaestus.core.project_store.publication import Publisher, current_pointer, last_failure_pointer
from hephaestus.core.project_store.projections import SnapshotRejectedError
from hephaestus.core.project_store.store import blob_hash_of_ref


@dataclass(frozen=True)
class CheckInputs:
    identity: str
    fresh: bool
    bundles: dict[str, Any]
    checks: dict[str, str]


def reject_inputs() -> None:
    raise SnapshotRejectedError("project check inputs changed or are unverified", issues=())


def _scan(layout: ProjectLayout, store: OpStore) -> CheckInputs:
    publisher = Publisher(layout, store)
    names = layout.part_names()
    if len(names) > 1024:
        reject_inputs()
    files: dict[str, Any] = {}
    total = 0

    def read(path: Path, *, optional: bool = False) -> str | None:
        nonlocal total
        try:
            before = path.stat()
        except FileNotFoundError:
            if optional:
                files[str(path.relative_to(layout.root))] = None
                return None
            raise
        total += before.st_size
        if total > 32 * 1024 * 1024:
            reject_inputs()
        raw = path.read_bytes()
        after = path.stat()
        stamp = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if stamp(before) != stamp(after):
            reject_inputs()
        digest = sha256_bytes(raw)
        files[str(path.relative_to(layout.root))] = [digest, list(stamp(after))]
        return digest

    read(layout.manifest_path)
    globals_hash = read(layout.globals_path, optional=True) or sha256_bytes(b"")
    live_layout = load_project(layout.root)
    checks = {}
    for path in sorted(layout.checks_dir.glob("*.py")):
        if len(checks) >= 1024:
            reject_inputs()
        checks[path.name] = read(path)
    bundles = {}
    pointers = {}
    artifacts = {}
    fresh = True
    for part in names:
        script_hash = read(layout.part_path(part))
        pointer = store.blobs.read_pointer(current_pointer(part))
        pointers[part] = [pointer, store.blobs.read_pointer(last_failure_pointer(part))]
        if pointer is None:
            # Absence is part of the identity. The engine reports an addressing
            # error if a declaration measures this part; unrelated unbuilt parts
            # do not fabricate geometry or change the check set's meaning.
            continue
        bundle = json.loads(store.blobs.get(pointer))
        bundles[part] = bundle
        result = bundle["result"]
        # Geometry, published namespaces and source-map tag placements are
        # immutable CAS dependencies. Stat their availability/version without
        # loading geometry on a poll; a missing or externally damaged closure
        # must not keep renewing a report's lease.
        for ref in (result.get("artifact_ref"), result.get("source_map_ref")):
            if ref is None:
                continue
            blob = blob_hash_of_ref(ref)
            if not store.blobs.has(blob):
                artifacts[ref] = None
                fresh = False
            else:
                stat = store.blobs.path_for(blob).stat()
                artifacts[ref] = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
        for imported in result["input_hashes"].get("imports", {}):
            read(layout.imports_dir / imported)
        freshness = publisher.freshness(part)
        fresh = (fresh and freshness is not None and freshness.fresh and
                 result["status"] == "ok" and result["input_hashes"]["script"] == script_hash)
        # A direct config edit may precede projection reconciliation. Do not
        # evaluate arbitrary globals on a poll, nor trust the old hc projection.
        # Conservatively withhold project checks for consumers until rebuilt.
        if bundle.get("consumed_hc"):
            audit = result.get("audit_hashes", {})
            declaration = bundle.get("project_params_declaration")
            if not isinstance(declaration, dict):
                fresh = False  # legacy consumer: no truthful cheap config proof
            else:
                effective = {name: entry["default"] for name, entry in declaration.items()}
                effective.update(live_layout.manifest.params)
                params_hash = sha256_canonical_json(effective)
                fresh = (fresh and audit.get("globals_source") == globals_hash and
                         audit.get("project_param_state") == params_hash)
    identity = sha256_canonical_json({"version": 1, "files": files, "parts": pointers,
                                     "artifacts": artifacts,
                                     "hc": dict(publisher.projections.state().hc_state)})
    return CheckInputs(identity, fresh, bundles, checks)


def project_check_inputs(layout: ProjectLayout, store: OpStore) -> CheckInputs:
    """Read only: no geometry, sandbox execution, check capture or publication.

    Ordinary checks have no assembly/pose/sweep/import-target/program resolvers:
    those facade calls refuse. Built placements, labels, effective parameters and
    imported geometry ARE in the immutable current bundle/its input identities.
    Assembly solver status and unrelated CAM state are not consumed here.
    """
    first = _scan(layout, store)
    second = _scan(layout, store)
    if first.identity != second.identity or first.fresh != second.fresh:
        reject_inputs()
    return second
