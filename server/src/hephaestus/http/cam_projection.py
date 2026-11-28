# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Read-only, deliberately weaker than the native check's publication authority.

The web process cannot attest the native dependency closure by running the
controller. Its read is historical sampled evidence until that authority is
available; it never upgrades an unverified epoch into a clean current verdict.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hephaestus.core.project_store.cam_snapshot import required_blob, stale_inputs
from hephaestus.core.project_store.locks import LockManager
from hephaestus.core.project_store.projections import (
    STATE_POINTER,
    Projections,
    _program_completion_valid,
)
from hephaestus.core.project_store.publication import build_bundle_pointer, current_pointer
from hephaestus.core.project_store.store import blob_hash_of_ref

_MAX_BLOB = 512 * 1024
_MAX_SETUPS = 64
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+/-]{0,127}\Z")
# Machine reason/verdict codes are not scene/feature identifiers or URIs.
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}\Z")
_HASH = re.compile(r"(?:sha256:)?[0-9a-f]{64}\Z")
_REF = re.compile(r"artifact:build:sha256:[0-9a-f]{64}\Z")
_BUNDLE_REF = re.compile(r"artifact:build-bundle:sha256:[0-9a-f]{64}\Z")


def _id(value: Any) -> str | None:
    return (
        value
        if isinstance(value, str)
        and _ID.fullmatch(value)
        and ".." not in value
        and not re.search(r":/|//", value)  # URI/path, not a qualified feature ID
        and not value.lower().startswith("file:")
        else None
    )


def _code(value: Any) -> str | None:
    return value if isinstance(value, str) and _CODE.fullmatch(value) else None


def _coded_reasons(value: Any) -> list[str] | None:
    if not isinstance(value, list) or len(value) > 128:
        return None
    if any(not isinstance(item, dict) or _code(item.get("reason")) is None for item in value):
        return None
    return [_code(item["reason"]) for item in value]


def _hash(value: Any) -> str | None:
    return value if isinstance(value, str) and _HASH.fullmatch(value) else None


def _ref(value: Any) -> str | None:
    return value if isinstance(value, str) and _REF.fullmatch(value) else None


def _number(value: Any) -> float | int | None:
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _coordinate(value: Any) -> float | int | None:
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _ids(value: Any, limit: int = 128) -> list[str] | None:
    if not isinstance(value, list) or len(value) > limit:
        return None
    parsed = [_id(raw) for raw in value]
    return parsed if all(item is not None for item in parsed) else None


def _section(
    raw: Any, numbers: tuple[str, ...], *, ids: tuple[str, ...] = ()
) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    result: dict[str, Any] = {"verdict": _code(raw.get("verdict"))}
    for key in numbers:
        result[key] = _number(raw.get(key))
    for key in ids:
        result[key] = _ids(raw.get(key))
    return result


def _coverage(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    result: dict[str, Any] = {"verdict": _code(raw.get("verdict"))}
    for key in ("covered", "uncovered", "occlusions"):
        values = raw.get(key)
        if not isinstance(values, list) or len(values) > 128:
            result[key] = None
            continue
        # Only explicit feature and operation identities; descriptors and free
        # text can embed private paths and are NOT public CAM status facts.
        if any(
            not isinstance(item, dict)
            or any(
                item.get(name) is not None
                and (_code(item[name]) if name == "reason" else _id(item[name])) is None
                for name in ("tag", "operation", "reason")
            )
            for item in values
        ):
            result[key] = None
            continue
        result[key] = [
            {name: _code(item.get(name)) if name == "reason" else _id(item.get(name))
             for name in ("tag", "operation", "reason")}
            for item in values
        ]
    return result


def _budgets(raw: Any) -> dict[str, float | int | None] | None:
    if not isinstance(raw, dict):
        return None
    return {
        name: _number(raw.get(name))
        for name in ("gouge_budget_mm3", "rest_budget_mm3", "rejects_mm3", "max_deviation_mm")
    }


def _events(raw: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw, list) or len(raw) > 128:
        return None
    if any(
        not isinstance(event, dict)
        or any(event.get(key) is not None and _id(event[key]) is None
               for key in ("operation", "body", "scene_body"))
        or any(event.get(key) is not None and _number(event[key]) is None
               for key in ("move", "sample", "overlap_mm3"))
        for event in raw
    ):
        return None
    return [
        {
            "operation": _id(event.get("operation")),
            "body": _id(event.get("body")),
            "scene_body": _id(event.get("scene_body")),
            "move": _number(event.get("move")),
            "sample": _number(event.get("sample")),
            "overlap_mm3": _number(event.get("overlap_mm3")),
        }
        for event in raw
    ]


def _declared_setup(
    ledgers: Mapping[str, Mapping[str, Any]], setup_id: str
) -> dict[str, Any] | None:
    def entry(kind: str, name: str) -> Mapping[str, Any] | None:
        rows = ledgers[kind].get("entries")
        if not isinstance(rows, list) or len(rows) > 128:
            return None
        return next((row for row in rows if isinstance(row, dict) and row.get("id") == name), None)

    setup = entry("setup", setup_id)
    if setup is None:
        return None
    stock_id, fixture_id, wcs_id = (setup.get(key) for key in ("stock", "fixture", "wcs"))
    stock = entry("stock", stock_id) if isinstance(stock_id, str) else None
    fixture = entry("fixture", fixture_id) if isinstance(fixture_id, str) else None
    wcs = entry("wcs", wcs_id) if isinstance(wcs_id, str) else None
    if stock is None or fixture is None or wcs is None:
        return None
    members = fixture.get("members")
    if not isinstance(members, list) or len(members) > 128:
        return None
    extents = stock.get("extents_mm")
    provenance = setup.get("provenance")
    result = {
        "stock_id": _id(stock_id),
        "fixture_id": _id(fixture_id),
        "wcs_id": _id(wcs_id),
        "spindle_axis": setup.get("spindle_axis")
        if setup.get("spindle_axis") in ("+X", "-X", "+Y", "-Y", "+Z", "-Z")
        else None,
        "assumed": provenance.get("assumed")
        if isinstance(provenance, dict) and type(provenance.get("assumed")) is bool
        else None,
        "stock": {
            "kind": _id(stock.get("kind")),
            "material": _id(stock.get("material")),
            "origin_anchor": _id(stock.get("origin_anchor")),
            "diameter_mm": _number(stock.get("diameter_mm")),
            "height_mm": _number(stock.get("height_mm")),
            "extents_mm": [_number(v) for v in extents]
            if isinstance(extents, list) and len(extents) == 3
            else None,
        },
        "tolerance": _budgets(setup.get("tolerance")),
        "wcs": {
            "code": _id(wcs.get("code")),
            "datum": _id(wcs.get("datum")),
            "z_zero": _id(wcs.get("z_zero")),
        },
        "fixture_members": [
            {
                "part": _id(member.get("part")),
                "anchor": _id(member.get("anchor")),
                "offset_mm": [_coordinate(v) for v in member["offset_mm"]]
                if isinstance(member.get("offset_mm"), list) and len(member["offset_mm"]) == 3
                else None,
            }
            for member in members
            if isinstance(member, dict)
        ],
    }
    if any(result[key] is None for key in ("stock_id", "fixture_id", "wcs_id", "spindle_axis")):
        return None
    if len(result["fixture_members"]) != len(members) or any(
        item["part"] is None
        or item["anchor"] is None
        or item["offset_mm"] is None
        or any(value is None for value in item["offset_mm"])
        for item in result["fixture_members"]
    ):
        return None
    return result


def _row(
    raw: Mapping[str, Any],
    *,
    stale: list[str],
    freshness: str,
    setup_facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    records = raw.get("records")
    records = records if isinstance(records, dict) else {}
    refs = records.get("input_refs")
    refs = refs if isinstance(refs, dict) else {}
    parts = refs.get("parts")
    parts = parts if isinstance(parts, dict) else {}
    generations = records.get("generations")
    generations = generations if isinstance(generations, dict) else {}
    refusals = raw.get("refusals")
    findings = raw.get("findings")
    state = raw.get("state")
    reason = _code(raw.get("reason"))
    coverage = _coverage(raw.get("coverage"))
    collision_events = (
        _events(raw["collision"].get("events"))
        if isinstance(raw.get("collision"), dict)
        else None
    )
    operations = raw.get("operations")
    valid_operations = (
        isinstance(operations, list)
        and len(operations) <= 128
        and all(
            isinstance(op, dict)
            and all(op.get(key) is None or _id(op[key]) is not None for key in ("op", "tool"))
            and all(
                op.get(key) is None or _number(op[key]) is not None
                for key in ("moves", "samples")
            )
            for op in operations
        )
    )
    refusal_reasons = _coded_reasons(refusals)
    finding_reasons = _coded_reasons(findings)
    measurement_complete = (
        state == "checked"
        and setup_facts is not None
        and _ref(raw.get("source_artifact_ref")) is not None
        and bool(parts)
        and _hash(records.get("program_sha256")) is not None
        and _hash(records.get("native_toolchain")) is not None
        and isinstance(refusals, list)
        and isinstance(findings, list)
        and valid_operations
        and refusal_reasons is not None
        and finding_reasons is not None
        and coverage is not None
        and all(coverage[key] is not None for key in ("covered", "uncovered", "occlusions"))
        and collision_events is not None
        and all(
            isinstance(raw.get(key), dict) and _code(raw[key].get("verdict")) is not None
            for key in ("coverage", "round_trip", "simulation", "collision")
        )
        and all(
            _ids(raw["collision"].get(key)) is not None
            for key in ("scene", "not_checked", "checked_bodies")
        )
        and _number(raw["simulation"].get("samples_evaluated")) is not None
        and _number(raw["round_trip"].get("moves")) is not None
        and _number(raw["round_trip"].get("parsed_moves")) is not None
    )
    status = (
        "stale"
        if stale
        else "refused"
        if state == "unresolvable" or refusals
        else "partial"
        if not measurement_complete
        else "unknown"
        if freshness != "verified" or state != "checked"
        else "checked"
    )
    return {
        "setup": _id(raw.get("setup")),
        "status": status,
        "measurement_state": _id(state),
        "setup_declaration": setup_facts,
        "reason": reason
        or (
            "input_epoch_changed"
            if stale
            else "native_identity_not_verified_on_get"
            if status == "unknown"
            else "incomplete_measurement"
            if status == "partial"
            else None
        ),
        "stale_inputs": stale,
        "source_artifact_ref": _ref(raw.get("source_artifact_ref")),
        "program_sha256": _hash(records.get("program_sha256")),
        "operations": [
            {
                "op": _id(op.get("op")),
                "tool": _id(op.get("tool")),
                "moves": _number(op.get("moves")),
                "samples": _number(op.get("samples")),
            }
            for op in operations
        ]
        if valid_operations else None,
        "native_toolchain": _hash(records.get("native_toolchain")),
        "epoch": {
            "config_sha256": _hash(refs.get("config")),
            "registries_sha256": _hash(refs.get("registries")),
            "declarations_sha256": {
                key: _hash(value)
                for key, value in (refs.get("declarations") or {}).items()
                if key in ("setup", "stock", "fixture", "wcs", "operation")
            }
            if isinstance(refs.get("declarations"), dict)
            else {},
            "generations": {
                key: _number(generations.get(key))
                for key in ("setup", "stock", "fixture", "wcs", "operation")
            },
            "parts": {
                name: {
                    "artifact_ref": _ref(value.get("artifact_ref")),
                    "bundle_ref": value.get("bundle_ref")
                    if isinstance(value.get("bundle_ref"), str)
                    and _BUNDLE_REF.fullmatch(value["bundle_ref"])
                    else None,
                }
                for name, value in parts.items()
                if _id(name) and isinstance(value, dict)
            },
        },
        "coverage": coverage,
        "round_trip": _section(raw.get("round_trip"), ("moves", "parsed_moves")),
        "simulation": _section(
            raw.get("simulation"),
            (
                "a_only_mm3",
                "b_only_mm3",
                "common_mm3",
                "iou",
                "max_deviation_mm",
                "samples_evaluated",
                "min_resolvable_mm3",
            ),
        ),
        "simulation_budgets": _budgets(raw["simulation"].get("budgets"))
        if isinstance(raw.get("simulation"), dict)
        else None,
        "collision": _section(
            raw.get("collision"),
            ("samples_evaluated", "booleans_evaluated", "potential_booleans", "subsample"),
            ids=("scene", "checked_bodies", "not_checked"),
        ),
        "collision_events": collision_events,
        "refusal_reasons": refusal_reasons,
        "finding_reasons": finding_reasons,
        "scope": "sampled_native_cam_not_manufacturing_certification",
    }


def cam_status_projection(layout: Any, store: Any) -> dict[str, Any]:
    """Project-authorized read; no worker, ledger write, script execution or publication.

    Hard cap on serialized evidence and census. Unknown is the safe fallback for
    malformed/unavailable evidence or identity; no exception details leave GET.
    """

    def unavailable(reason: str) -> dict[str, Any]:
        return {
            "status": "unknown",
            "reason": reason,
            "partial": False,
            "scope": "sampled_native_cam_not_manufacturing_certification",
            "setups": [],
        }

    try:
        projections = Projections(store, locks=LockManager(store))
        pointer = store.blobs.read_pointer(STATE_POINTER)
        if pointer is not None and store.blobs.path_for(pointer).stat().st_size > 2 * _MAX_BLOB:
            return unavailable("projection_read_limit")
        # Inspect the recorded epoch BEFORE freshness follows its
        # config/registry paths. A projection may contain hostile path strings.
        state, _ = projections._load()
        program = state.program
        if program is None:
            return {
                "status": "not_checked",
                "reason": "no_full_program_projection",
                "partial": False,
                "scope": "sampled_native_cam_not_manufacturing_certification",
                "setups": [],
            }
        refs = program.input_refs
        if not isinstance(refs, dict) or refs.get("config_path") != str(
            layout.root / "hephaestus.toml"
        ):
            return unavailable("input_epoch_unavailable")
        config = layout.root / "hephaestus.toml"
        if not config.is_file() or config.stat().st_size > _MAX_BLOB:
            return unavailable("input_epoch_limit")
        declarations = refs.get("declarations")
        if not isinstance(declarations, dict) or len(declarations) != 5:
            return unavailable("input_epoch_unavailable")
        for value in (refs.get("config"), refs.get("registries"), *declarations.values()):
            if value is not None and store.blobs.path_for(value).stat().st_size > _MAX_BLOB:
                return unavailable("input_epoch_limit")
        blob_path = store.blobs.path_for(program.statuses_blob)
        if blob_path.stat().st_size > _MAX_BLOB or blob_path.stat().st_size < 2:
            return unavailable("status_evidence_limit")
        evidence_path = store.blobs.path_for(program.completion_blob)
        if not evidence_path.is_file() or evidence_path.stat().st_size > 4096:
            return unavailable("completion_evidence_unavailable")
        if not _program_completion_valid(store, program):
            return unavailable("completion_evidence_unavailable")
        # Registry digests in stale_inputs() traverse recorded roots. Restrict
        # them to this project or the canonical bundled registry tree; never
        # follow a stored root into an arbitrary home/credential directory.
        registry_path = store.blobs.path_for(refs.get("registries", ""))
        if registry_path.stat().st_size > _MAX_BLOB:
            return unavailable("input_epoch_limit")
        registry = json.loads(store.blobs.get(refs["registries"]))
        if not isinstance(registry, dict) or len(registry) > 16:
            return unavailable("input_epoch_unavailable")
        bundled = Path(__file__).resolve().parents[4] / "registries"
        for record in registry.values():
            if not isinstance(record, dict) or not isinstance(record.get("root"), str):
                return unavailable("input_epoch_unavailable")
            root = Path(record["root"])
            if not root.is_absolute() or not any(
                root.resolve().is_relative_to(base.resolve()) for base in (layout.root, bundled)
            ):
                return unavailable("registry_root_not_confined_on_get")
            # stale_inputs hashes registry trees. Do not recursively hash an
            # unconstrained private filesystem in an incidental web GET.
            size = 0
            for index, p in enumerate(root.rglob("*")):
                if index >= 256 or p.is_symlink() or not p.resolve().is_relative_to(root.resolve()):
                    return unavailable("registry_read_limit")
                if p.is_file():
                    size += p.stat().st_size
                    if p.stat().st_size > _MAX_BLOB or size > 8 * _MAX_BLOB:
                        return unavailable("registry_read_limit")
        rows = json.loads(store.blobs.get(program.statuses_blob))
        if (
            not isinstance(rows, list)
            or len(rows) > _MAX_SETUPS
            or any(not isinstance(row, dict) for row in rows)
        ):
            return unavailable("status_evidence_limit")
        # The completion blob binds the status document, but the projection's
        # epoch must ALSO be the one every row actually cites. Never fill a
        # missing row epoch from the current project or its projection pointer.
        if any(
            not isinstance(row.get("records"), dict) or row["records"].get("input_refs") != refs
            for row in rows
        ):
            return unavailable("status_epoch_mismatch")
        from hephaestus.core.project_store.cam import CamState

        cam = CamState(layout, store)
        setup_pointer = store.blobs.read_pointer(cam.setups.POINTER)
        if (
            setup_pointer is not None
            and store.blobs.path_for(setup_pointer).stat().st_size > _MAX_BLOB
        ):
            return unavailable("setup_census_limit")
        active = {entry.id for entry in cam.setups.state().active}
        if len(active) > _MAX_SETUPS:
            return unavailable("setup_census_limit")
        reported = [row.get("setup") for row in rows]
        if any(not isinstance(name, str) or _id(name) is None for name in reported):
            return unavailable("status_evidence_unavailable")
        stale = list(program.stale)
        partial = len(set(reported)) != len(reported) or set(reported) != active
        if partial:
            stale.append("declarations:setup")
        if not rows and not active:
            return {
                "status": "not_checked",
                "reason": "no_active_setup_evaluated",
                "partial": False,
                "scope": "sampled_native_cam_not_manufacturing_certification",
                "setups": [],
            }
        # The same core freshness used by Projections.state checks config,
        # declaration pointers and registry bytes. Completion was checked
        # above; this never calls native geometry or marks a projection fresh.
        stale.extend(stale_inputs(store, refs))
        from hephaestus.core.project_store.publication import Publisher

        publisher = Publisher(layout, store)
        captured_parts = refs.get("parts")
        if not isinstance(captured_parts, dict) or len(captured_parts) > 128:
            return unavailable("input_epoch_unavailable")
        native_toolchain = None
        if rows:
            records = rows[0].get("records")
            if isinstance(records, dict):
                native_toolchain = _hash(records.get("native_toolchain"))
        for name, captured in captured_parts.items():
            if not isinstance(name, str) or not isinstance(captured, dict):
                stale.append("input_epoch_unavailable")
                continue
            script = layout.part_path(name) if _id(name) else None
            if script is None or (script.is_file() and script.stat().st_size > _MAX_BLOB):
                stale.append("source_unavailable")
                continue
            artifact = captured.get("artifact_ref")
            if artifact is None:
                continue
            if _ref(artifact) is None:
                stale.append("artifact_unavailable")
                continue
            pointers = (
                current_pointer(name),
                build_bundle_pointer(name, blob_hash_of_ref(artifact)),
            )
            for pointer_name in pointers:
                bundle_hash = store.blobs.read_pointer(pointer_name)
                if (
                    bundle_hash is not None
                    and store.blobs.path_for(bundle_hash).stat().st_size > 2 * _MAX_BLOB
                ):
                    return unavailable("build_read_limit")
            current_bundle = publisher.current_bundle(name)
            if current_bundle is None:
                stale.append("artifact:" + name)
                continue
            inputs = current_bundle.get("result")
            hashes = inputs.get("input_hashes") if isinstance(inputs, dict) else None
            imports = hashes.get("imports") if isinstance(hashes, dict) else None
            if not isinstance(imports, dict) or len(imports) > 32:
                return unavailable("source_read_limit")
            import_bytes = 0
            for path in imports:
                if not isinstance(path, str) or not path or path.startswith("/") or ".." in path:
                    return unavailable("source_read_limit")
                operand = layout.imports_dir / path
                if not operand.resolve().is_relative_to(layout.imports_dir.resolve()):
                    return unavailable("source_read_limit")
                if operand.is_file():
                    import_bytes += operand.stat().st_size
                    if import_bytes > 8 * _MAX_BLOB:
                        return unavailable("source_read_limit")
            if (
                publisher.bundle_ref_for_artifact(name, artifact) != captured.get("bundle_ref")
                or (current_bundle or {}).get("artifact_ref") != artifact
            ):
                stale.append("artifact:" + name)
            # Existing Publisher.freshness hashes the script/import bytes and
            # consumed hc values without executing scripts. The *recorded*
            # native fingerprint avoids accidentally using the web Python's
            # toolchain; it is not proof that the closure still matches.
            if native_toolchain is not None:
                freshness = publisher.freshness(name, native_toolchain=native_toolchain)
                if freshness is None:
                    return unavailable("source_freshness_unknown")
                if not freshness.fresh:
                    stale.append("source:" + name)
        stale = sorted({_id(item) or "input_epoch_unavailable" for item in stale})
        ledgers: dict[str, Mapping[str, Any]] = {}
        for kind in ("setup", "stock", "fixture", "wcs"):
            ref = declarations.get(kind)
            raw_ledger = (
                json.loads(required_blob(store, ref)) if isinstance(ref, str) else {"entries": []}
            )
            if not isinstance(raw_ledger, dict):
                return unavailable("declaration_evidence_unavailable")
            ledgers[kind] = raw_ledger
        serialized = [
            _row(
                row,
                stale=stale,
                freshness="unverified",
                setup_facts=_declared_setup(ledgers, row["setup"]),
            )
            for row in rows
        ]
        partial = partial or any(row["status"] == "partial" for row in serialized)
        for missing in sorted(active - set(reported)):
            serialized.append(
                {
                    "setup": _id(missing),
                    "status": "not_checked",
                    "reason": "not_in_projection",
                    "measurement_state": None,
                    "stale_inputs": stale,
                    "scope": "sampled_native_cam_not_manufacturing_certification",
                }
            )
        overall = (
            "stale"
            if stale
            else "refused"
            if any(row["status"] == "refused" for row in serialized)
            else "partial"
            if partial
            else "unknown"
        )
        return {
            "status": overall,
            "reason": "input_epoch_changed"
            if stale
            else "recorded_refusal"
            if overall == "refused"
            else "incomplete_measurement"
            if overall == "partial"
            else "native_identity_not_verified_on_get",
            "partial": partial,
            "scope": "sampled_native_cam_not_manufacturing_certification",
            "setups": serialized,
        }
    except Exception:
        return unavailable("projection_unavailable")
