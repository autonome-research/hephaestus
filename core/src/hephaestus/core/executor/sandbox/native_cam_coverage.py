"""Bound native coverage identities to frozen namespaces, without host OCCT.

Face types/cylinder keys remain native measurements (like removal volumes).
The host checks a complete, bounded topology accounting against build metrics;
all declaration/alias/global-claim accounting is independently derived here.
"""

from __future__ import annotations

from typing import Any

from .execution_mvp_protocol import decode
from .native_cam_input import blob_of

MAX_FEATURES = 20000


def _bundle(epoch: dict[str, Any], store: Any, part: str) -> dict[str, Any]:
    return decode(store.blobs.get(blob_of(epoch["input_refs"]["parts"][part]["bundle_ref"])))


def relevant_parts(stock: Any, ops: list[Any]) -> list[str]:
    return sorted({stock.origin_anchor.partition(":")[0], *(op.feature_parts[0] for op in ops)})


def pack(report: Any, resolver: Any, parts: list[str]) -> dict[str, Any]:
    """Native-only metadata extraction, never emission or host geometry replay."""
    # Reuse the existing checker's equivalence, not a second cylinder definition.
    from hephaestus.core.cam_check import _cylinder_key  # pyright: ignore[reportPrivateUsage]

    topology = []
    for part in parts:
        geometry, _ = resolver.locate(part, "part")
        topology.append(
            {
                "part": part,
                "solids": [
                    [
                        None if (key := _cylinder_key(face)) is None else list(key)
                        for face in solid.faces()
                    ]
                    for solid in geometry.shape.solids()
                ],
            }
        )
    covered = [{"tag": item["tag"], "operation": item["operation"]} for item in report.covered]
    uncovered = []
    # Untagged rows are derived below from the same cylinder-key equivalence as
    # coverage_check, not from descriptors (which are not unique identities).
    for item in report.uncovered:
        if item["reason"] == "untagged_bore":
            continue
        row = {"tag": item["tag"], "reason": item["reason"]}
        if item["reason"] == "operation_refused":
            row["operation"] = item["operation"]
        if item["reason"] == "duplicate_feature_claim":
            row["operations"] = list(item["operations"])
            row["setups"] = list(item["setups"])
        uncovered.append(row)
    for item in topology:
        part = item["part"]
        geometry, _ = resolver.locate(part, "part")
        claimed = set()
        for tag in geometry.index.tags:
            from hephaestus.core.assembly import UnresolvableAnchorError

            try:
                key = _cylinder_key(geometry.shape_for(resolver.locate(part, tag)[1]))
            except UnresolvableAnchorError:
                continue
            if key is not None:
                claimed.add(key)
        for solid, faces in enumerate(item["solids"]):
            for face, key in enumerate(faces):
                if key is not None and tuple(key) not in claimed:
                    claimed.add(tuple(key))
                    uncovered.append(
                        {
                            "tag": None,
                            "part": part,
                            "solid": solid,
                            "face": face,
                            "reason": "untagged_bore",
                        }
                    )
    if len(uncovered) != len(report.uncovered):
        raise ValueError("native coverage extraction mismatch")
    return {
        "covered": covered,
        "uncovered": uncovered,
        "occlusions": [dict(item) for item in report.occlusions],
        "topology": topology,
    }


def validate_coverage(
    row: dict[str, Any], epoch: dict[str, Any], store: Any, states: Any, stock: Any, ops: list[Any]
) -> None:
    import math

    from hephaestus.core.executor.published_geometry import tag_placements
    from hephaestus.core.project_store.cam import operation_kind_for_tag

    from .native_cam_execution import _count, _keys  # pyright: ignore[reportPrivateUsage]

    facts = row["coverage_details"]
    _keys(facts, {"covered", "uncovered", "occlusions", "topology"})
    for value in facts.values():
        if type(value) is not list or len(value) > MAX_FEATURES:
            raise ValueError("native coverage list cap")
    counts = row["coverage_counts"]
    if any(counts[k] != len(facts[k]) for k in ("covered", "uncovered", "occlusions")):
        raise ValueError("native coverage count/identity mismatch")
    parts = relevant_parts(stock, ops)
    topology = facts["topology"]
    if (
        any(type(item) is not dict for item in topology)
        or [x.get("part") for x in topology] != parts
    ):
        raise ValueError("native coverage part census")
    bundles = {part: _bundle(epoch, store, part) for part in parts}
    placements = {}

    def placement_for(part: str) -> Any:
        if part not in placements:
            bundle = bundles[part]
            ref = bundle["result"].get("source_map_ref")
            placements[part] = tag_placements(
                None if ref is None else decode(store.blobs.get(blob_of(ref)))
            )
        return placements[part]

    cylinders = {}
    face_counts = {}
    total = 0
    for item in topology:
        _keys(item, {"part", "solids"})
        part, solids = item["part"], item["solids"]
        metrics = bundles[part]["result"]["metrics"]
        if type(solids) is not list or len(solids) != _count(metrics["solids"], high=MAX_FEATURES):
            raise ValueError("native solid census")
        n = 0
        for si, faces in enumerate(solids):
            if type(faces) is not list or not faces or len(faces) > MAX_FEATURES:
                raise ValueError("native face census")
            face_counts[part, si] = len(faces)
            n += len(faces)
            for fi, key in enumerate(faces):
                if key is not None:
                    if (
                        type(key) is not list
                        or len(key) != 4
                        or any(
                            type(v) not in (int, float)
                            or not -1e9 <= v <= 1e9
                            or not math.isfinite(v)
                            or round(v, 3) != v
                            for v in key
                        )
                        or key[3] <= 0
                    ):
                        raise ValueError("native cylinder key")
                    cylinders[part, si, fi] = tuple(key)
        if n != _count(metrics["faces"], high=MAX_FEATURES):
            raise ValueError("native complete face census")
        total += n
    if total > MAX_FEATURES:
        raise ValueError("native total face cap")

    def identity(anchor: str) -> Any:
        part, _, tag = anchor.partition(":")
        if tag not in bundles[part]["geometry_index"]["tags"]:
            return anchor
        p = placement_for(part).get(tag)
        if (
            p is None
            or p.kind not in ("face", "edge", "solid")
            or p.solid_index is None
            or p.topo_index is None
            or p.solid_index < 0
            or p.topo_index < 0
        ):
            return anchor
        if part in bundles:
            if (part, p.solid_index) not in face_counts:
                return anchor
            if p.kind == "face" and p.topo_index >= face_counts[part, p.solid_index]:
                return anchor
        return part, p.kind, p.solid_index, p.topo_index

    active_setups = {s.id for s in states["setup"].active}
    claims: dict[Any, list[Any]] = {}
    for op in states["operation"].active:
        # Identity includes the part. An unrelated global operation cannot
        # claim a relevant feature; its missing build must not poison this
        # setup's census (coverage_check falls back to its unresolved anchor).
        if op.setup in active_setups and op.feature_parts[0] in bundles:
            claims.setdefault(identity(op.feature), []).append(op)
    tagged = {}
    untagged = []
    for part in parts:
        tags = bundles[part]["geometry_index"]["tags"]
        if len(tags) > MAX_FEATURES or len(set(tags)) != len(tags):
            raise ValueError("native unique tag census")
        claimed = set()
        for tag in sorted(tags):
            anchor = f"{part}:{tag}"
            key = identity(anchor)
            if isinstance(key, tuple) and key[1] == "face":
                cylinder = cylinders.get((part, key[2], key[3]))
                if cylinder is not None:
                    claimed.add(cylinder)
            prefix, kind = operation_kind_for_tag(tag)
            if prefix is not None and kind != "keepout":
                tagged[anchor] = (key, claims.get(key, []))
        for (p, si, fi), key in cylinders.items():
            if p == part and key not in claimed:
                claimed.add(key)
                untagged.append(
                    {"tag": None, "part": part, "solid": si, "face": fi, "reason": "untagged_bore"}
                )
    seen = set()
    actual_untagged = []
    local = {op.id for op in ops}
    for covered, items in ((True, facts["covered"]), (False, facts["uncovered"])):
        for item in items:
            if type(item) is not dict:
                raise ValueError("native coverage identity schema")
            tag = item.get("tag")
            if tag is None and not covered:
                _keys(item, {"tag", "part", "solid", "face", "reason"})
                _count(item["solid"], high=MAX_FEATURES)
                _count(item["face"], high=MAX_FEATURES)
                actual_untagged.append(item)
                continue
            if type(tag) is not str or tag not in tagged or tag in seen:
                raise ValueError("native missing/extra/duplicate feature")
            seen.add(tag)
            key, claiming = tagged[tag]
            if covered:
                _keys(item, {"tag", "operation"})
                if (
                    not isinstance(key, tuple)
                    or len(claiming) != 1
                    or item["operation"] != claiming[0].id
                ):
                    raise ValueError("native positive claim mismatch")
            else:
                reason = item.get("reason")
                fields = {"tag", "reason"}
                if reason == "feature_anchor_unresolvable":
                    # Native addressing failure is conservative, never a positive claim.
                    pass
                elif len(claiming) > 1:
                    fields |= {"operations", "setups"}
                    if (
                        reason != "duplicate_feature_claim"
                        or item.get("operations") != [op.id for op in claiming]
                        or item.get("setups") != [op.setup for op in claiming]
                    ):
                        raise ValueError("native duplicate claim mismatch")
                elif not claiming:
                    if reason != "no_operation":
                        raise ValueError("native absent claim mismatch")
                else:
                    fields.add("operation")
                    if (
                        reason != "operation_refused"
                        or item.get("operation") != claiming[0].id
                        or claiming[0].id in local
                    ):
                        raise ValueError("native refused global claim mismatch")
                _keys(item, fields)
    if seen != set(tagged) or actual_untagged != untagged:
        raise ValueError("native incomplete feature census")
    # Generation preserves active ledger order (operations have no order field).
    positions = {op.id: i for i, op in enumerate(ops)}
    by_id = {op.id: op for op in ops}
    pairs = set()
    for item in facts["occlusions"]:
        _keys(item, {"reason", "operation", "occluded_by", "feature", "occluding_feature"})
        a, b = item["operation"], item["occluded_by"]
        if (
            a not in by_id
            or b not in by_id
            or positions[a] >= positions[b]
            or by_id[b].kind not in ("pocket", "face")
            or (a, b) in pairs
            or item["reason"] != "feature_occluded_by_order"
            or item["feature"] != by_id[a].feature
            or item["occluding_feature"] != by_id[b].feature
        ):
            raise ValueError("native occlusion identity mismatch")
        pairs.add((a, b))
