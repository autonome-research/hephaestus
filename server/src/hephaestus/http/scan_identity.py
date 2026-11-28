# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Server-authored scan leases. Geometry equality is not input equality.

Capture under the existing publication/CAS locks, then measure immutable operands
outside locks. Re-capture before answering; never silently retry changed inputs.
"""
from dataclasses import replace

from hephaestus.core.cli_import import AdmissionIndex
from hephaestus.core.project_store.layout import load_project
from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, part_lock
from hephaestus.core.project_store.publication import Publisher
from opstore import sha256_bytes, sha256_canonical_json
from hephaestus.http.errors import HttpRefusal


def scan_build_snapshot(runtime, part):
    publisher = Publisher(runtime.layout, runtime.store)
    def capture():
        # Locks cover ordinary writers; double capture and file stamps also
        # refuse an incoherent acquisition from out-of-band filesystem edits.
        files = {}
        def read(path, optional=False):
            if optional and not path.exists():
                files[str(path)] = None
                return sha256_bytes(b"")
            before = path.stat()
            data = path.read_bytes()
            after = path.stat()
            stamp = lambda s: [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]
            if stamp(before) != stamp(after):
                raise HttpRefusal(409, "scan_inputs_changed", "input changed during lease acquisition")
            digest = sha256_bytes(data)
            files[str(path)] = [digest, stamp(after)]
            return digest

        build = publisher.current_result(part)
        freshness = publisher.freshness(part)
        bundle = publisher.current_bundle(part)
        admissions = AdmissionIndex(runtime.layout, runtime.store)
        if build is not None:
            source = read(runtime.layout.part_path(part), optional=True)
            for name in sorted(build.input_hashes.imports):
                # Preserve the existing no-follow, bounded import authority.
                files["import:" + name] = publisher.parts.import_hash(name)
            if freshness is not None and source != build.input_hashes.script:
                freshness = replace(freshness, changed_inputs=tuple(dict.fromkeys((*freshness.changed_inputs, "script"))))
            # Direct config edits can precede the normal hc reconciliation.
            # Never bless the old projection for a consuming build meanwhile.
            if bundle and bundle.get("consumed_hc"):
                read(runtime.layout.manifest_path)
                globals_hash = read(runtime.layout.globals_path, optional=True)
                live = load_project(runtime.root)
                declaration = bundle.get("project_params_declaration")
                effective = {} if not isinstance(declaration, dict) else {n: v["default"] for n, v in declaration.items()}
                effective.update(live.manifest.params)
                if (not isinstance(declaration, dict) or globals_hash != build.audit_hashes.globals_source or
                        sha256_canonical_json(effective) != build.audit_hashes.project_param_state):
                    if freshness is not None:
                        freshness = replace(freshness, changed_inputs=tuple(dict.fromkeys((*freshness.changed_inputs, "hc_dependencies"))))
        inputs = None if build is None else {
            "live_files": files,
            "version": "scan-build-inputs-v1",
            "part": part,
            "artifact_ref": build.artifact_ref,
            "build_inputs": build.input_hashes.to_json(),
            # Includes publication provenance: a revert/rebuild is a new lease.
            "bundle": bundle,
            "admissions": {name: None if (entry := admissions.get(name)) is None else entry.to_json()
                           for name in sorted(build.input_hashes.imports)},
        }
        identity = None if inputs is None else sha256_canonical_json(inputs)
        return build, freshness, identity

    with publisher.locks.holding(PROJECT_CONFIG_LOCK, part_lock(part)):
        first = capture()
        second = capture()
        if first != second:
            raise HttpRefusal(409, "scan_inputs_changed", "inputs changed during lease acquisition")
        return second


def comparison_contract(comparison, build_identity, orientation):
    from hephaestus.geom.compare import (
        MAX_FACE_SAMPLES, MIN_FACE_SAMPLES, SAMPLES_PER_MM2, SCAN_VERTEX_SAMPLE_MAX,
    )
    inputs = {
        "version": "scan-comparison-inputs-v1", "build_input_identity": build_identity,
        "scan": comparison.scan.to_json(), "align": comparison.align,
        "orientation_declaration": orientation, "declared_transform": None,
        "sampling": {"scan_vertex_sample_max": SCAN_VERTEX_SAMPLE_MAX,
                     "samples_per_mm2": SAMPLES_PER_MM2,
                     "min_face_samples": MIN_FACE_SAMPLES, "max_face_samples": MAX_FACE_SAMPLES},
    }
    return {"comparison_inputs": inputs, "comparison_input_identity": sha256_canonical_json(inputs),
            "build_input_identity": build_identity}
