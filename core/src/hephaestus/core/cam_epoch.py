"""Current CAM authority, separate from immutable captured measurement facts.

Only bounded publication/decision work belongs inside ``current_programs``.
Never run geometry, a reviewer, or a callback while holding these writer locks.
The guarantee is linearization against cooperating writers, not a filesystem
transaction against external editors (architecture §3.5).
"""

from __future__ import annotations

import hashlib
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, cast

from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.cam_snapshot import stale_inputs
from hephaestus.core.project_store.layout import ProjectLayout
from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager, part_lock
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.store import blob_hash_of_ref
from opstore.types import JSONValue

from opstore import OpStore


@dataclass(frozen=True)
class NativeIntegrity:
    """Native dependency hashes measured outside authority locks.

    The cheap stat tuple is rechecked while the locks are held. It closes the
    publication TOCTOU for cooperative writers and detects ordinary out-of-band
    replacement between hashing and the decision without doing unbounded I/O
    under a final authority lock. Direct filesystem attackers able to forge
    inode timestamps remain outside advisory transaction guarantees.
    """

    stale: tuple[str, ...]
    signatures: Mapping[tuple[str, str], tuple[int, int, int, int, int]]


def native_integrity(store: OpStore, refs: Mapping[str, Any]) -> NativeIntegrity:
    stale: list[str] = []
    signatures: dict[tuple[str, str], tuple[int, int, int, int, int]] = {}
    try:
        parts = refs["parts"]
        if not isinstance(parts, dict):
            raise TypeError("parts is not a mapping")
        for name, captured in cast("Mapping[str, Mapping[str, Any]]", parts).items():
            if type(name) is not str or not isinstance(captured, dict):
                raise TypeError("invalid captured part")
            if captured.get("artifact_ref") is None:
                continue
            for identity, key in (("artifact", "artifact_ref"), ("bundle", "bundle_ref")):
                ref = captured.get(key)
                reason = f"{identity}_unavailable:{name}"
                if not isinstance(ref, str):
                    stale.append(reason)
                    continue
                try:
                    blob = blob_hash_of_ref(ref)
                    path = store.blobs.path_for(blob)
                    before = path.stat()
                    digest = hashlib.sha256()
                    with path.open("rb") as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                            digest.update(chunk)
                    after = path.stat()
                    signature = (
                        after.st_dev,
                        after.st_ino,
                        after.st_size,
                        after.st_mtime_ns,
                        after.st_ctime_ns,
                    )
                    if (
                        before.st_dev,
                        before.st_ino,
                        before.st_size,
                        before.st_mtime_ns,
                        before.st_ctime_ns,
                    ) != signature:
                        stale.append(reason)
                    elif "sha256:" + digest.hexdigest() != blob:
                        stale.append(f"{identity}_mismatched:{name}")
                    else:
                        signatures[(identity, name)] = signature
                except Exception:
                    stale.append(reason)
    except Exception:
        stale.append("input_epoch_unavailable")
    return NativeIntegrity(tuple(sorted(set(stale))), signatures)


def stale_epoch(
    layout: ProjectLayout,
    store: OpStore,
    refs: Mapping[str, Any],
    *,
    native: NativeIntegrity,
    native_toolchain: str | None = None,
) -> tuple[str, ...]:
    """Compare captured inputs, never substitute live inputs into old facts.

    Caller holds config then lexical part locks. Build freshness includes source,
    imports and consumed constants, not just the artifact's publication stamp.
    Missing/malformed/unreadable identity is not evidence of freshness.
    """
    stale = [*stale_inputs(store, refs), *native.stale]
    try:
        parts = refs["parts"]
        if set(parts) != set(layout.part_names()):
            stale.append("parts")
        publisher = Publisher(layout, store)
        state = publisher.projections.state()
        for name, captured in parts.items():
            # Hashing happened before authority locks. Under the locks only a
            # cheap identity recheck is allowed; geometry/reviewer/transport
            # work and unbounded reads remain outside.
            if captured.get("artifact_ref") is not None:
                for identity, key in (("artifact", "artifact_ref"), ("bundle", "bundle_ref")):
                    signature = native.signatures.get((identity, name))
                    if signature is None:
                        continue
                    try:
                        path = store.blobs.path_for(blob_hash_of_ref(captured.get(key)))
                        stat = path.stat()
                        current = (
                            stat.st_dev,
                            stat.st_ino,
                            stat.st_size,
                            stat.st_mtime_ns,
                            stat.st_ctime_ns,
                        )
                    except Exception:
                        current = None
                    if current != signature:
                        stale.append(f"{identity}_unavailable:{name}")
            bundle = publisher.current_bundle(name)
            current = None if bundle is None else bundle.get("artifact_ref")
            if current != captured.get("artifact_ref"):
                stale.append(f"artifact:{name}")
                continue
            if current is None:
                continue
            if not isinstance(current, str):
                stale.append(f"artifact:{name}")
                continue
            if publisher.bundle_ref_for_artifact(name, current) != captured.get("bundle_ref"):
                stale.append(f"bundle:{name}")
            freshness = publisher.freshness(name, native_toolchain=native_toolchain)
            if name in state.stale or freshness is None or not freshness.fresh:
                stale.append(f"source:{name}")
    except Exception:
        stale.append("input_epoch_unavailable")
    if any(reason.startswith("declarations:") for reason in stale):
        stale.append("declarations")
    return tuple(sorted(set(stale)))


@contextmanager
def current_programs(
    layout: ProjectLayout,
    store: OpStore,
    programs: Sequence[Mapping[str, JSONValue]],
    *,
    complete: bool = False,
) -> Generator[tuple[Mapping[str, JSONValue], ...]]:
    """Validate and hold current authority through the caller's decision.

    Every boundary uses the *returned records' own epoch*, never the latest
    projection (another concurrent check can replace it). Staleness is sticky
    on a live response; historical blobs and snapshot replay are not modified.
    ``complete`` additionally checks the active census, including empty -> new
    setup while a reviewer was running.
    """
    # Native blobs can be large. Hash all required geometry and bundle bytes
    # before taking final authority locks, then recheck cheap file identities
    # under the locks immediately before the caller's decision.
    native_by_refs: dict[str, NativeIntegrity] = {}
    toolchain_by_refs: dict[str, str | None] = {}
    from opstore import canonical_json

    for program in programs:
        records = program.get("records")
        refs = records.get("input_refs") if isinstance(records, dict) else None
        if isinstance(refs, dict) and isinstance(records, dict):
            key = canonical_json(refs)
            if key not in native_by_refs:
                native_by_refs[key] = native_integrity(store, refs)
                if records.get("native_aggregate_only") is True:
                    try:
                        from hephaestus.core.native_cam_public import audited_toolchain

                        toolchain = audited_toolchain()
                        if toolchain != records.get("native_toolchain"):
                            raise ValueError("native toolchain identity changed")
                        toolchain_by_refs[key] = toolchain
                    except Exception:
                        toolchain_by_refs[key] = None
                        native_by_refs[key] = NativeIntegrity(
                            tuple(
                                sorted({*native_by_refs[key].stale, "native_toolchain_unavailable"})
                            ),
                            native_by_refs[key].signatures,
                        )

    locks = LockManager(store)
    with locks.holding(PROJECT_CONFIG_LOCK):
        names = set(layout.part_names())
        for program in programs:
            records = program.get("records")
            if isinstance(records, dict):
                refs = records.get("input_refs")
                if isinstance(refs, dict):
                    parts = refs.get("parts")
                    if isinstance(parts, dict):
                        names.update(parts)
        with locks.holding(*(part_lock(name) for name in sorted(names))):
            rows: list[Mapping[str, JSONValue]] = []
            # Repeated rows in a full run share one epoch. Cache only for this
            # locked boundary, never for a bridge/service lifetime.
            checked: dict[str, tuple[str, ...]] = {}

            for program in programs:
                records = program.get("records")
                refs = records.get("input_refs") if isinstance(records, dict) else None
                if isinstance(refs, dict):
                    key = canonical_json(refs)
                    if key not in checked:
                        checked[key] = stale_epoch(
                            layout,
                            store,
                            refs,
                            native=native_by_refs[key],
                            native_toolchain=toolchain_by_refs.get(key),
                        )
                    stale = checked[key]
                else:
                    stale = ("incomplete_input_epoch",)
                previous = program.get("stale", [])
                old = (
                    [value for value in previous if isinstance(value, str)]
                    if isinstance(previous, list)
                    else ["invalid_stale_record"]
                )
                reasons: list[JSONValue] = list(sorted({*old, *stale}))
                rows.append({**program, "stale": reasons})
            if complete:
                try:
                    active = {entry.id for entry in CamState(layout, store).setups.state().active}
                except Exception:
                    # The census itself is a required input. Missing/corrupt
                    # setup bytes must not throw past the final decision or
                    # turn an empty list into vacuous green.
                    if not rows:
                        rows.append(
                            {
                                "setup": "<unavailable>",
                                "state": "unresolvable",
                                "reason": "input_epoch_changed",
                                "stale": [],
                            }
                        )
                    rows = [
                        {
                            **row,
                            "stale": [
                                *cast("list[JSONValue]", row["stale"]),
                                "declarations:setup:unavailable",
                            ],
                        }
                        for row in rows
                    ]
                    yield tuple(rows)
                    return
                reported = {name for row in rows if isinstance(name := row.get("setup"), str)}
                for name in sorted(active - reported):
                    rows.append(
                        {
                            "setup": name,
                            "state": "unresolvable",
                            "reason": "input_epoch_changed",
                            "stale": ["declarations:setup"],
                        }
                    )
                if reported - active:
                    rows = [
                        {
                            **row,
                            "stale": [*cast("list[JSONValue]", row["stale"]), "declarations:setup"],
                        }
                        for row in rows
                    ]
            yield tuple(rows)
