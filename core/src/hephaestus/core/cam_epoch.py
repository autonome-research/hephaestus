"""Current CAM authority, separate from immutable captured measurement facts.

Only bounded publication/decision work belongs inside ``current_programs``.
Never run geometry, a reviewer, or a callback while holding these writer locks.
The guarantee is linearization against cooperating writers, not a filesystem
transaction against external editors (architecture §3.5).
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, cast

from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.cam_snapshot import stale_inputs
from hephaestus.core.project_store.layout import ProjectLayout
from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager, part_lock
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.store import blob_hash_of_ref
from opstore.types import JSONValue

from opstore import OpStore


def _available(store: OpStore, ref: object) -> bool:
    """Check availability, not native geometry or corrupt-but-present integrity.

    Opening and reading also rejects unreadable/empty blobs; ``has`` alone
    only establishes a directory entry. Never deserialize a BRep under locks.
    """
    if not isinstance(ref, str):
        return False
    try:
        blob = blob_hash_of_ref(ref)
        if not store.blobs.has(blob):
            return False
        with store.blobs.open_stream(blob) as stream:
            return bool(stream.read(1))
    except Exception:
        return False


def stale_epoch(layout: ProjectLayout, store: OpStore, refs: Mapping[str, Any]) -> tuple[str, ...]:
    """Compare captured inputs, never substitute live inputs into old facts.

    Caller holds config then lexical part locks. Build freshness includes source,
    imports and consumed constants, not just the artifact's publication stamp.
    Missing/malformed/unreadable identity is not evidence of freshness.
    """
    stale = list(stale_inputs(store, refs))
    try:
        parts = refs["parts"]
        if set(parts) != set(layout.part_names()):
            stale.append("parts")
        publisher = Publisher(layout, store)
        state = publisher.projections.state()
        for name, captured in parts.items():
            # A pointer and fresh build inputs do not establish that the
            # measured geometry (including fixture bodies) can still be read.
            if captured.get("artifact_ref") is not None:
                if not _available(store, captured.get("artifact_ref")):
                    stale.append(f"artifact_unavailable:{name}")
                if not _available(store, captured.get("bundle_ref")):
                    stale.append(f"bundle_unavailable:{name}")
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
            freshness = publisher.freshness(name)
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
            from opstore import canonical_json

            for program in programs:
                records = program.get("records")
                refs = records.get("input_refs") if isinstance(records, dict) else None
                if isinstance(refs, dict):
                    key = canonical_json(refs)
                    if key not in checked:
                        checked[key] = stale_epoch(layout, store, refs)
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
