# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
# pyright: reportMissingTypeStubs=false
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false, reportUnknownParameterType=false

"""``check_program``: coverage, round-trip, removal simulation, collision (CAM.md §5).

Stage 14C's whole substance, under the honest framing §5 opens with: **none of
these checks verify a toolpath — they verify a model of a toolpath**, so the
gate's weight rests on the cheap, exhaustive, deterministic halves (§5.1
coverage, §5.2 round-trip) with the sampled simulation as corroborating
evidence. Nothing here writes a program anywhere: the round-trip's emitter and
parser are :mod:`hephaestus.core.cam_text`'s in-memory machinery (the dated
14C landing decision), and Gate G14B clause 24's filesystem assertion extends
over every path in this module.

The layout mirrors the lifecycle discipline of :mod:`hephaestus.core.machining`:

* resolution and generation are machining's (this module calls them, it does
  not re-own their refusals);
* **generation-time** caps filed here because their inputs exist here:
  ``collision_sample_cap_exceeded`` over the computed collision-grid total
  (§5.5 — its own cap in its own dimension, never inherited from
  ``CAM_SIM_SAMPLES_MAX``);
* **evaluation-time** verdicts, every universal one in its ``_at_samples``
  spelling (§1.1), with `covered` the one deliberate exception (a finite
  enumerated set needs no sampling caveat);
* the §1.3 severity vocabulary ``crash_risk | part_risk | advisory`` —
  deliberately disjoint from the DFM ``error | warning | info`` set, asserted
  as sets by Gate G14C clause 19.

Collision is measured against the §5.5 **declared scene and nothing else**:
fixture members and ``keepout_*`` volumes. The stock's in-process remaining
material is NOT modelled and not checked, every collision result — the clean
one included — carries the stamp ``in_process_stock_not_modelled``, and the
cheap declared-numbers substitute is the ``holder_below_stock_top_at_samples``
**advisory** (never ``crash_risk``: it is not evidence of contact).

The removal simulation runs under the ``COMPARE.md`` §5 pattern, both legs: a
killable spawned subprocess under :func:`cam_sim_timeout_s`, with the cheap
facts computed FIRST in the parent so a ceiling kill still returns everything
that did not need the kernel. ``fault`` is the gate's injection seam (a slow
boolean; a null boolean), the ``on_between_scans`` test-seam precedent.
"""

from __future__ import annotations

import math
import os
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final, cast

from hephaestus.core.assembly import AnchorResolver, PartGeometry, UnresolvableAnchorError
from hephaestus.core.cam_text import (
    CamPost,
    RoundTripReport,
    emit_program,
    parse_program,
    round_trip,
)
from hephaestus.core.errors import AddressingError, ValidationError
from hephaestus.core.machining import (
    MachiningError,
    ResolvedSetup,
    SetupProgram,
    generate_setup,
    resolve_setup,
)
from hephaestus.core.project_store.cam import (
    CamLedgerState,
    CamState,
    FixtureEntry,
    OperationEntry,
    SetupEntry,
    operation_kind_for_tag,
)
from hephaestus.core.project_store.layout import ProjectLayout
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.registry import RegistrySet
from hephaestus.geom.toolpath import Move, MoveList, ToolSolid, tool_solid
from opstore.types import JSONValue

from opstore import OpStore, canonical_json

__all__ = [
    "CAM_COLLISION_SAMPLES_MAX",
    "CAM_COLLISION_SUBSAMPLE",
    "CAM_SEVERITIES",
    "CAM_SIM_TIMEOUT_ENV",
    "CAM_SIM_TIMEOUT_S",
    "CAM_VERDICT_MARGIN",
    "IN_PROCESS_STOCK_STAMP",
    "NOT_CHECKED",
    "PARSER",
    "PROGRAM_VERDICTS",
    "REFERENCE_POST",
    "CamCheckError",
    "CamSimTimeout",
    "CollisionReport",
    "CoverageReport",
    "ProgramStatus",
    "SimulationReport",
    "SnapshotProgramContext",
    "cam_sim_timeout_s",
    "check_program",
    "check_setup",
    "grid_placements",
    "simulation_provenance",
]

#: The §1.3 CAM finding severities — a NEW closed set, disjoint from the DFM
#: pack severities (``registry/_dfm.py:51`` — ``error | warning | info``),
#: because an ``error`` there means "will not manufacture well" and a word
#: borrowed for "this will crash" would quietly degrade both readings.
#: ``crash_risk`` is the only value that blocks emission by rule (§1.4).
CAM_SEVERITIES: Final[tuple[str, ...]] = ("crash_risk", "part_risk", "advisory")

#: The §1.1 closed claim vocabulary, as §5.9 assigns it to checks.
PROGRAM_VERDICTS: Final[tuple[str, ...]] = (
    "covered",
    "uncovered",
    "round_trip_identical",
    "round_trip_diverged",
    "matches_at_samples",
    "gouge_at_samples",
    "rest_at_samples",
    "no_collision_at_samples_in_declared_scene",
    "collision_at_samples",
    "unverifiable",
    "unresolvable",
)

#: Gate fixtures sit at least this factor from every threshold (§4.4/§5.7),
#: so a kernel-build difference cannot flip a clause.
CAM_VERDICT_MARGIN: Final[float] = 10.0

#: Wall-clock ceiling for one setup's removal simulation (§5.7/§5.8), the
#: ``COMPARE_TIMEOUT_S``/``MOTION_TIMEOUT_S`` local-floor pattern.
CAM_SIM_TIMEOUT_S: Final[float] = 300.0
CAM_SIM_TIMEOUT_ENV: Final[str] = "HEPHAESTUS_CAM_SIM_TIMEOUT_S"

#: The collision grid is every n-th simulation sample (§5.5). Overridable
#: **downward only** per setup: an operator may pay for the full grid (1);
#: nothing may declare a coarser one.
CAM_COLLISION_SUBSAMPLE: Final[int] = 8

#: Cap on the computed collision-sample total per setup, checked at
#: generation time (§5.5); the refusal names the total.
CAM_COLLISION_SAMPLES_MAX: Final[int] = 5000

#: The §5.5 stamp every collision result carries, the clean one included:
#: Stage 14 models no in-process stock state, and the omission is a named
#: non-claim rather than silence (§1.6.3).
IN_PROCESS_STOCK_STAMP: Final[str] = "in_process_stock_not_modelled"

#: The §5.5 not-checked manifest: named as not checked, never omitted,
#: because the absence of a finding is not evidence of absence of the fault
#: (§1.6.8).
NOT_CHECKED: Final[tuple[str, ...]] = (
    IN_PROCESS_STOCK_STAMP,
    "spindle_nose",
    "machine_column",
    "machine_table",
    "enclosure",
    "axis_travel_limits",
    "tool_changer",
    "approach_before_first_declared_endpoint",
)

#: THE parser (CAM.md §5.2, §11 item 32): the simulator consumes exactly what
#: the round-trip parsed, and Gate G14C clause 4 asserts this binding is the
#: same OBJECT as :func:`hephaestus.core.cam_text.parse_program` — one
#: implementation, no drift.
PARSER = parse_program

#: The 14C reference post record. A fixture-shaped :class:`CamPost` — the
#: ``posts`` REGISTRY kind, digests and ``simplifications`` stay 14D.
REFERENCE_POST: Final[CamPost] = CamPost(id="ref_linear_ij")


def cam_sim_timeout_s() -> float:
    """The effective ceiling: :data:`CAM_SIM_TIMEOUT_ENV` else the default."""
    raw = os.environ.get(CAM_SIM_TIMEOUT_ENV)
    if raw is None:
        return CAM_SIM_TIMEOUT_S
    try:
        return _timeout(float(raw))
    except ValueError as exc:
        raise CamCheckError("invalid CAM timeout", reason="invalid_cam_timeout") from exc


def _phase_gate(fault: Mapping[str, JSONValue], phase: str) -> None:
    """Cross-process test gate with a positive entered/release edge."""
    entered = fault.get(f"{phase}_entered_file")
    release = fault.get(f"{phase}_release_file")
    if not isinstance(entered, str) or not isinstance(release, str):
        return
    Path(entered).write_text(str(os.getpid()), encoding="utf-8")
    release_path = Path(release)
    while not release_path.exists():
        time.sleep(0.005)


def _native_fault_delay(fault: Mapping[str, JSONValue], key: str, *, entered_key: str) -> None:
    """Finite libc delay at a named native boundary; test seam, never a hang claim."""
    delay = fault.get(key)
    if not isinstance(delay, int | float) or delay <= 0:
        return
    entered = fault.get(entered_key)
    if isinstance(entered, str) and entered:
        Path(entered).write_text(str(os.getpid()), encoding="utf-8")
    import ctypes

    libc = ctypes.CDLL(None)
    libc.usleep.argtypes = [ctypes.c_uint]
    libc.usleep.restype = ctypes.c_int
    libc.usleep(int(float(delay) * 1_000_000))


def _timeout(value: float) -> float:
    if not math.isfinite(value) or not 0 < value <= CAM_SIM_TIMEOUT_S:
        raise CamCheckError(
            f"CAM timeout must be finite and in (0, {CAM_SIM_TIMEOUT_S:g}] seconds",
            reason="invalid_cam_timeout",
        )
    return value


class CamCheckError(ValidationError):
    """A 14C check-time refusal; ``reason`` is the stable machine token."""

    def __init__(
        self, message: str, *, reason: str, data: Mapping[str, JSONValue] | None = None
    ) -> None:
        super().__init__(message, kind="contract")
        self.reason = reason
        self.data: dict[str, JSONValue] = dict(data or {})

    def to_json(self) -> dict[str, JSONValue]:
        return {"reason": self.reason, "message": self.message, "data": dict(self.data)}


class CamSimTimeout(ValidationError):
    """The removal simulation hit the ceiling or its subprocess died (§5.8).

    Not empty-handed: carries the per-op progress the child streamed (the
    moves already simulated), names which halves were lost, and rides with
    the cheap facts the parent computed first. Inside a ``CHECKS`` predicate
    this lands as ``unverifiable`` — not a pass and not a crash
    (``COMPARE.md`` §5).
    """

    def __init__(
        self,
        message: str,
        *,
        setup_id: str,
        timeout_s: float,
        moves_simulated: int,
        ops_simulated: tuple[Mapping[str, JSONValue], ...],
        lost: tuple[str, ...],
        cheap: Mapping[str, JSONValue] | None = None,
    ) -> None:
        super().__init__(message, kind="contract")
        self.reason: str = "cam_sim_timeout"
        self.setup_id = setup_id
        self.timeout_s = timeout_s
        self.moves_simulated = moves_simulated
        self.ops_simulated = ops_simulated
        self.lost = lost
        self.cheap: dict[str, JSONValue] | None = None if cheap is None else dict(cheap)

    def to_json(self) -> dict[str, JSONValue]:
        return {
            "reason": self.reason,
            "setup": self.setup_id,
            "message": self.message,
            "timeout_s": self.timeout_s,
            "moves_simulated": self.moves_simulated,
            "ops_simulated": [dict(op) for op in self.ops_simulated],
            "lost": list(self.lost),
            "cheap": self.cheap,
        }


def simulation_provenance() -> dict[str, JSONValue]:
    """The (container image, OCCT version) pair the §8 golden sidecar names.

    The simulation result is deliberately NOT claimed bit-reproducible across
    kernel builds (§4.4); a golden binds to this pair exactly as render
    goldens bind to (container image, renderer version).
    """
    import OCP

    return {
        "container_image": os.environ.get("HEPHAESTUS_CI_IMAGE_DIGEST", "unpinned"),
        "occt_version": str(getattr(OCP, "__version__", "unknown")),
    }


# --------------------------------------------------------------------------
# the sample grid (shared by simulation and collision)


def grid_placements(
    moves: MoveList | Sequence[Move],
    step_mm: float,
    *,
    include_rapids: bool = False,
    start: Move | None = None,
) -> tuple[tuple[int, tuple[float, float, float]], ...]:
    """The simulation grid: ``(move index, point)`` per sampled tool placement.

    ``max(2, ceil(length/step) + 1)`` samples per segment. Removal uses
    cutting segments; collision includes rapid travel and the initial declared
    destination. ``start`` carries the prior operation's last position so
    inter-operation travel cannot disappear. Circular/helical moves follow
    their declared centre and sweep, never the endpoint chord.
    """
    if step_mm <= 0.0 or not math.isfinite(step_mm):
        raise ValueError(f"step_mm must be a positive length (got {step_mm})")
    items = moves.moves if isinstance(moves, MoveList) else tuple(moves)
    out: list[tuple[int, tuple[float, float, float]]] = []
    previous: Move | None = start
    for index, move in enumerate(items):
        if move.kind not in ("rapid", "linear", "arc_cw", "arc_ccw"):
            continue
        if previous is None and include_rapids:
            out.append((index, (move.x, move.y, move.z)))
        if previous is not None and (include_rapids or move.kind != "rapid"):
            length = math.hypot(move.x - previous.x, move.y - previous.y, move.z - previous.z)
            arc = move.kind in ("arc_cw", "arc_ccw")
            angle = sweep = radius = cx = cy = 0.0
            if arc:
                if move.i is None or move.j is None:
                    raise CamCheckError("arc has no declared centre", reason="unverifiable_motion")
                cx, cy = previous.x + move.i, previous.y + move.j
                radius = math.hypot(move.i, move.j)
                if radius == 0 or not math.isclose(
                    radius, math.hypot(move.x - cx, move.y - cy), abs_tol=1e-6
                ):
                    raise CamCheckError("arc radii disagree", reason="unverifiable_motion")
                angle = math.atan2(previous.y - cy, previous.x - cx)
                end = math.atan2(move.y - cy, move.x - cx)
                sweep = ((angle - end) if move.kind == "arc_cw" else (end - angle)) % math.tau
                sweep = sweep or math.tau
                if move.kind == "arc_cw":
                    sweep = -sweep
                length = math.hypot(radius * sweep, move.z - previous.z)
            count = max(2, math.ceil(length / step_mm) + 1)
            for sample in range(count):
                t = sample / (count - 1)
                out.append(
                    (
                        index,
                        (
                            cx + radius * math.cos(angle + t * sweep)
                            if arc
                            else previous.x + t * (move.x - previous.x),
                            cy + radius * math.sin(angle + t * sweep)
                            if arc
                            else previous.y + t * (move.y - previous.y),
                            previous.z + t * (move.z - previous.z),
                        ),
                    )
                )
        previous = move
    return tuple(out)


# --------------------------------------------------------------------------
# §5.1 coverage — cheap, exhaustive, and the gate's backbone


@dataclass(frozen=True)
class CoverageReport:
    """The §5.1 verdict over declarations: exhaustive, deterministic, no boolean.

    ``covered`` is the one §1.1 verdict with no ``_at_samples`` suffix, on
    purpose: it quantifies over a finite enumerated set. ``uncovered`` names
    every feature with its tag, its descriptor and its reason; ``occlusions``
    carries the §5.1 order-consistency findings
    (``feature_occluded_by_order``), each naming both operations.
    """

    verdict: str
    covered: tuple[Mapping[str, JSONValue], ...] = ()
    uncovered: tuple[Mapping[str, JSONValue], ...] = ()
    occlusions: tuple[Mapping[str, JSONValue], ...] = ()

    def to_json(self) -> dict[str, JSONValue]:
        return {
            "verdict": self.verdict,
            "covered": [dict(item) for item in self.covered],
            "uncovered": [dict(item) for item in self.uncovered],
            "occlusions": [dict(item) for item in self.occlusions],
        }


def _shape_descriptor(shape: Any) -> str:
    """A short declared-fact descriptor of one tagged feature's geometry."""
    try:
        from build123d import Face, GeomType

        if isinstance(shape, Face):
            if shape.geom_type == GeomType.CYLINDER:
                from OCP.BRepAdaptor import (
                    BRepAdaptor_Surface,  # pyright: ignore[reportAttributeAccessIssue]
                )
                from OCP.TopoDS import TopoDS  # pyright: ignore[reportAttributeAccessIssue]

                adaptor = BRepAdaptor_Surface(TopoDS.Face_s(shape.wrapped))
                return f"cylindrical face diameter {2.0 * float(adaptor.Cylinder().Radius()):g} mm"
            if shape.geom_type == GeomType.PLANE:
                return f"planar face {float(shape.area):g} mm^2"
    except Exception:  # pragma: no cover - descriptor is reporting, not law
        pass
    return type(shape).__name__


def _cylinder_key(shape: Any) -> tuple[float, float, float, float] | None:
    """A comparable identity for one cylindrical face (centre + radius)."""
    from build123d import Face, GeomType

    if not isinstance(shape, Face) or shape.geom_type != GeomType.CYLINDER:
        return None
    centre = shape.center()
    from OCP.BRepAdaptor import BRepAdaptor_Surface  # pyright: ignore[reportAttributeAccessIssue]
    from OCP.TopoDS import TopoDS  # pyright: ignore[reportAttributeAccessIssue]

    adaptor = BRepAdaptor_Surface(TopoDS.Face_s(shape.wrapped))
    return (
        round(float(centre.X), 3),
        round(float(centre.Y), 3),
        round(float(centre.Z), 3),
        round(float(adaptor.Cylinder().Radius()), 3),
    )


def _feature_bbox(shape: Any) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    box = shape.bounding_box()
    return (
        (float(box.min.X), float(box.min.Y), float(box.min.Z)),
        (float(box.max.X), float(box.max.Y), float(box.max.Z)),
    )


def coverage_check(
    resolved: ResolvedSetup,
    operations: Sequence[OperationEntry],
    refused: Mapping[str, Mapping[str, JSONValue]],
    resolver: AnchorResolver,
    *,
    all_operations: Sequence[OperationEntry] | None = None,
) -> CoverageReport:
    """§5.1: every CAM-tagged feature covered by exactly one operation, or named.

    A check over **declarations** plus the parts' tag indexes — O(features),
    exhaustive, deterministic, no boolean. Reasons, closed: ``no_operation``
    (a CAM tag no operation claims), ``operation_refused`` (the claiming
    operation was refused, the refusal named), ``untagged_bore`` (a
    cylindrical face carrying no tag at all — the census that keeps "nothing
    references it" from reading as "nothing is there"). Order consistency
    (§5.1 last paragraph): an earlier-ordered operation whose feature is
    enclosed by material a later-ordered operation removes is
    ``feature_occluded_by_order``, naming both operations.
    """
    parts = {resolved.stock.origin_anchor.partition(":")[0]}
    for operation in operations:
        parts.add(operation.feature_parts[0])

    def feature_key(anchor: str) -> str:
        part, _, tag = anchor.partition(":")
        try:
            geometry, resolution = resolver.locate(part, tag)
            geometry.shape_for(resolution)  # a dangling placement is not an identity
            placement = geometry.placements.get(tag)
            if placement is not None:
                return f"{part}:{placement.kind}:{placement.solid_index}:{placement.topo_index}"
        except UnresolvableAnchorError:
            pass
        return anchor

    global_claims: dict[str, list[OperationEntry]] = {}
    for operation in all_operations if all_operations is not None else operations:
        global_claims.setdefault(feature_key(operation.feature), []).append(operation)

    covered: list[Mapping[str, JSONValue]] = []
    uncovered: list[Mapping[str, JSONValue]] = []
    for part in sorted(parts):
        try:
            geometry, _ = resolver.locate(part, "part")
        except UnresolvableAnchorError as exc:
            uncovered.append(
                {
                    "part": part,
                    "tag": None,
                    "descriptor": exc.detail,
                    "reason": "feature_anchor_unresolvable",
                }
            )
            continue
        claimed_cylinders: set[tuple[float, float, float, float]] = set()
        for tag in sorted(geometry.index.tags):
            prefix, kind = operation_kind_for_tag(tag)
            try:
                shape = geometry.shape_for(resolver.locate(part, tag)[1])
            except UnresolvableAnchorError as exc:
                if prefix is not None and kind != "keepout":
                    uncovered.append(
                        {
                            "tag": f"{part}:{tag}",
                            "descriptor": exc.detail,
                            "reason": "feature_anchor_unresolvable",
                        }
                    )
                continue
            key = _cylinder_key(shape)
            if key is not None:
                claimed_cylinders.add(key)
            prefix, kind = operation_kind_for_tag(tag)
            if prefix is None or kind == "keepout":
                continue  # not a CAM feature (keepouts are scene, §5.5)
            anchor = f"{part}:{tag}"
            claiming = global_claims.get(feature_key(anchor), [])
            global_claiming = claiming
            if len(global_claiming) > 1:
                uncovered.append(
                    {
                        "tag": anchor,
                        "descriptor": _shape_descriptor(shape),
                        "reason": "duplicate_feature_claim",
                        "operations": [op.id for op in global_claiming],
                        "setups": [op.setup for op in global_claiming],
                    }
                )
                continue
            if not claiming:
                uncovered.append(
                    {
                        "tag": anchor,
                        "descriptor": _shape_descriptor(shape),
                        "reason": "no_operation",
                    }
                )
                continue
            refusals = [refused[op.id] for op in claiming if op.id in refused]
            if refusals:
                uncovered.append(
                    {
                        "tag": anchor,
                        "descriptor": _shape_descriptor(shape),
                        "reason": "operation_refused",
                        "operation": claiming[0].id,
                        "refusal": dict(refusals[0]),
                    }
                )
                continue
            covered.append(
                {
                    "tag": anchor,
                    "descriptor": _shape_descriptor(shape),
                    "operation": claiming[0].id,
                }
            )
        # The untagged census: a bore no tag names cannot be covered and must
        # not vanish (§1.6.8 — anything not declared was not checked).
        for solid in geometry.shape.solids():
            for face_shape in solid.faces():
                key = _cylinder_key(face_shape)
                if key is None or key in claimed_cylinders:
                    continue
                claimed_cylinders.add(key)  # report each bore once
                uncovered.append(
                    {
                        "tag": None,
                        "part": part,
                        "descriptor": _shape_descriptor(face_shape),
                        "reason": "untagged_bore",
                    }
                )

    occlusions = _occlusion_findings(resolved)
    verdict = "covered" if not uncovered else "uncovered"
    return CoverageReport(
        verdict=verdict,
        covered=tuple(covered),
        uncovered=tuple(uncovered),
        occlusions=occlusions,
    )


def _occlusion_findings(resolved: ResolvedSetup) -> tuple[Mapping[str, JSONValue], ...]:
    """§5.1 order consistency over the setup's resolved operations.

    For an earlier-declared operation A and a later-declared B: A is occluded
    when A's feature sits inside B's footprint and at (or below) B's declared
    floor — reaching A's feature first means cutting through material B is
    declared to remove later. Decided from resolved feature bounding boxes
    and declared order only; no boolean.
    """
    eps = 1e-6
    findings: list[Mapping[str, JSONValue]] = []
    ops = resolved.operations
    for a_index, earlier in enumerate(ops):
        a_min, a_max = _feature_bbox(earlier.feature_shape)
        for later in ops[a_index + 1 :]:
            if later.entry.kind not in ("pocket", "face"):
                continue
            b_min, b_max = _feature_bbox(later.feature_shape)
            inside_xy = (
                a_min[0] >= b_min[0] - eps
                and a_max[0] <= b_max[0] + eps
                and a_min[1] >= b_min[1] - eps
                and a_max[1] <= b_max[1] + eps
            )
            if inside_xy and a_max[2] <= b_max[2] + eps:
                findings.append(
                    {
                        "reason": "feature_occluded_by_order",
                        "operation": earlier.entry.id,
                        "occluded_by": later.entry.id,
                        "feature": earlier.entry.feature,
                        "occluding_feature": later.entry.feature,
                    }
                )
    return tuple(findings)


# --------------------------------------------------------------------------
# §5.5 collision — against the declared scene and nothing else


@dataclass(frozen=True)
class SceneBody:
    """One declared scene body: a fixture member or a keep-out volume."""

    name: str
    shape: Any


@dataclass(frozen=True)
class CollisionReport:
    """The §5.5 result: verdict, counted booleans, stamp, findings.

    ``state`` is ``"checked"`` or ``"unresolvable"`` (``undeclared_scene`` —
    never a clean pass: "an unchecked constraint is not a passing one"). The
    stamp rides EVERY report, unresolvable ones included.
    """

    state: str
    verdict: str | None
    samples_evaluated: int
    subsample: int
    booleans_evaluated: int
    checked_bodies: tuple[str, ...]
    scene: tuple[str, ...]
    potential_booleans: int = 0
    work_by_operation: tuple[Mapping[str, JSONValue], ...] = ()
    not_checked: tuple[str, ...] = NOT_CHECKED
    events: tuple[Mapping[str, JSONValue], ...] = ()
    findings: tuple[Mapping[str, JSONValue], ...] = ()
    reason: str | None = None
    detail: str | None = None

    def to_json(self) -> dict[str, JSONValue]:
        return {
            "state": self.state,
            "verdict": self.verdict,
            "samples_evaluated": self.samples_evaluated,
            "subsample": self.subsample,
            "booleans_evaluated": self.booleans_evaluated,
            "potential_booleans": self.potential_booleans,
            "work_by_operation": [dict(item) for item in self.work_by_operation],
            "checked_bodies": list(self.checked_bodies),
            "scene": list(self.scene),
            IN_PROCESS_STOCK_STAMP: True,
            "not_checked": list(self.not_checked),
            "events": [dict(event) for event in self.events],
            "findings": [dict(finding) for finding in self.findings],
            "reason": self.reason,
            "detail": self.detail,
        }


_AXIS_ROTATIONS: Final[Mapping[str, tuple[float, float, float]]] = {
    "+Z": (0.0, 0.0, 0.0),
    "-Z": (180.0, 0.0, 0.0),
    "+X": (0.0, 90.0, 0.0),
    "-X": (0.0, -90.0, 0.0),
    "+Y": (-90.0, 0.0, 0.0),
    "-Y": (90.0, 0.0, 0.0),
}


def resolve_scene(
    resolved: ResolvedSetup,
    fixture: FixtureEntry,
    resolver: AnchorResolver,
) -> tuple[SceneBody, ...]:
    """The §5.5 declared scene, exhaustively: fixture members + keepouts.

    That is the whole list. The undisturbed stock envelope is deliberately
    NOT a scene body (§5.5 records why at length), and the in-process
    remaining material is machinery this stage does not have — the stamp says
    so on every result.
    """
    from build123d import Pos

    if not fixture.members:
        raise CamCheckError(
            f"fixture {fixture.id}: no members declared; keepouts are not a fixture",
            reason="undeclared_scene",
            data={"fixture": fixture.id},
        )
    bodies: list[SceneBody] = []
    for member in fixture.members:
        part, _, selector = member.anchor.partition(":")
        try:
            geometry, resolution = resolver.locate(part, selector or "part")
            anchor_min, _ = _feature_bbox(geometry.shape_for(resolution))
            body_geometry, _ = resolver.locate(member.part, "part")
            shape = body_geometry.shape
            _scene_volume(shape, f"fixture:{fixture.id}:{member.part}")
        except UnresolvableAnchorError as exc:
            raise CamCheckError(
                f"fixture {fixture.id}: member anchor {member.anchor!r} is unresolvable "
                f"({exc.reason}): {exc.detail}",
                reason="undeclared_scene",
                data={"fixture": fixture.id, "anchor": member.anchor},
            ) from exc
        placed = Pos(*(anchor_min[i] + member.offset_mm[i] for i in range(3))) * shape
        bodies.append(
            SceneBody(
                name=f"fixture:{fixture.id}:{member.part}", shape=resolved.frame.local_shape(placed)
            )
        )
    seen_parts = {resolved.stock.origin_anchor.partition(":")[0]}
    for operation in resolved.operations:
        seen_parts.add(operation.entry.feature_parts[0])
    for part in sorted(seen_parts):
        try:
            geometry, _ = resolver.locate(part, "part")
        except UnresolvableAnchorError as exc:
            raise CamCheckError(
                f"scene part {part!r} is unresolvable: {exc.detail}",
                reason="undeclared_scene",
                data={"part": part},
            ) from exc
        for tag in sorted(geometry.index.tags):
            _prefix, kind = operation_kind_for_tag(tag)
            if kind != "keepout":
                continue
            try:
                shape = geometry.shape_for(resolver.locate(part, tag)[1])
            except UnresolvableAnchorError as exc:
                raise CamCheckError(
                    f"keepout {part}:{tag} is unresolvable: {exc.detail}",
                    reason="undeclared_scene",
                    data={"tag": f"{part}:{tag}"},
                ) from exc
            _scene_volume(shape, f"keepout:{part}:{tag}")
            bodies.append(
                SceneBody(name=f"keepout:{part}:{tag}", shape=resolved.frame.local_shape(shape))
            )
    return tuple(bodies)


def _scene_volume(shape: Any, name: str) -> None:
    """A scene member is a valid positive volume, never a face or failed solid."""
    try:
        volume = float(shape.volume)
        valid = bool(shape.solids()) and shape.is_valid and math.isfinite(volume) and volume > 0
    except Exception:
        valid = False
    if not valid:
        raise CamCheckError(
            f"{name}: declared scene member is not a valid positive volume",
            reason="undeclared_scene",
            data={"body": name},
        )


def _placed_body(
    body: Any, rotation: tuple[float, float, float], point: tuple[float, float, float]
) -> Any:
    from build123d import Pos, Rotation

    oriented = body if rotation == (0.0, 0.0, 0.0) else Rotation(*rotation) * body
    return Pos(*point) * oriented


def _collision_grid(
    resolved: ResolvedSetup, program: SetupProgram
) -> list[tuple[str, int, tuple[float, float, float]]]:
    steps = {op.entry.id: op.step_mm for op in resolved.operations}
    grid: list[tuple[str, int, tuple[float, float, float]]] = []
    previous: Move | None = None
    offset = 0
    for op in program.operations:
        for index, point in grid_placements(
            op.moves, steps[op.op_id], include_rapids=True, start=previous
        ):
            grid.append((op.op_id, offset + index, point))
        for move in op.moves:
            if move.kind in ("rapid", "linear", "arc_cw", "arc_ccw"):
                previous = move
        offset += len(op.moves)
    return grid


def _parsed_program(
    program: SetupProgram, post: CamPost
) -> tuple[SetupProgram, RoundTripReport | None]:
    """Both local and distributed generation census use the same parsed motion."""
    if not program.move_list.moves:
        return program, None
    text = emit_program(program.move_list, post)
    trip = round_trip(program.move_list, post, emitter=lambda _moves, _post: text)
    if trip.verdict == "round_trip_identical":
        parsed = PARSER(text)
        moves = tuple(
            replace(got, op_id=original.op_id, feed_source=original.feed_source)
            for got, original in zip(parsed.moves, program.move_list.moves, strict=True)
        )
        program = replace(
            program,
            move_list=MoveList(moves=moves),
            operations=tuple(
                replace(op, moves=tuple(m for m in moves if m.op_id == op.op_id))
                for op in program.operations
            ),
        )
    return program, trip


def _generation_census(
    resolved: ResolvedSetup,
    program: SetupProgram,
    subsample: int,
) -> tuple[list[Mapping[str, JSONValue]], dict[str, Mapping[str, JSONValue]], bool]:
    """Common no-Boolean sieve, before any operation is credited as coverage.

    Movement and collision caps are setup-wide (including inter-op travel),
    so either refuses every claim in that setup. Per-operation generation
    refusals retain their own attribution. No removal verdict enters this census.
    """
    refusals: list[Mapping[str, JSONValue]] = list(program.refusals)
    collision_total = len(range(0, len(_collision_grid(resolved, program)), subsample))
    collision_capped = collision_total > CAM_COLLISION_SAMPLES_MAX
    setup_refusals = list(program.refusals)
    if collision_capped:
        refusal = CamCheckError(
            f"setup {resolved.setup.id}: the computed collision-sample total {collision_total} "
            f"exceeds CAM_COLLISION_SAMPLES_MAX = {CAM_COLLISION_SAMPLES_MAX} at "
            f"subsample {subsample} (CAM.md §5.5) — refused at generation time, "
            "before any boolean runs",
            reason="collision_sample_cap_exceeded",
            data={
                "setup": resolved.setup.id,
                "collision_samples": collision_total,
                "cap": CAM_COLLISION_SAMPLES_MAX,
                "subsample": subsample,
            },
        ).to_json()
        refusals.append(refusal)
        setup_refusals.append(refusal)
    refused_ops = {op.entry.id: setup_refusals[0] for op in resolved.operations if setup_refusals}
    for operation in program.operations:
        refusals.extend(operation.refusals)
        if operation.refusals:
            refused_ops[operation.op_id] = operation.refusals[0]
    return refusals, refused_ops, collision_capped


def collision_check(
    resolved: ResolvedSetup,
    program: SetupProgram,
    scene: tuple[SceneBody, ...],
    *,
    subsample: int,
    fault: Mapping[str, JSONValue] | None = None,
) -> CollisionReport:
    """§5.5: tool shank + holder against the declared scene, at counted samples.

    The boolean count is exactly ``collision_samples_evaluated x |checked
    bodies| x |scene bodies|`` — no early exit, no pruning — so Gate G14C
    clause 12 can bind the §5.8 budget to a counted curve rather than one
    fixture. ``undeclared_scene`` (an empty scene, or a tool record without a
    holder) is an ``unresolvable`` state, never a clean pass.
    """
    from hephaestus.geom.measure import interference

    ops_by_id = {op.entry.id: op for op in resolved.operations}
    checked_names: list[str] = []
    if not scene:
        return CollisionReport(
            state="unresolvable",
            verdict=None,
            samples_evaluated=0,
            subsample=subsample,
            booleans_evaluated=0,
            checked_bodies=(),
            scene=(),
            reason="undeclared_scene",
            detail=(
                "the declared scene is empty (no fixture member, no keepout volume); an "
                "unchecked scene is not a clear one (CAM.md §5.5, VALIDATION.md §5)"
            ),
        )

    # Collect this setup's collision grid: the declared subsample of the
    # simulation grid, in program order, each sample bound to its operation's
    # own tool bodies.
    solids: dict[str, ToolSolid] = {}
    for op_program in program.operations:
        if not op_program.moves:
            continue
        operation = ops_by_id.get(op_program.op_id)
        if operation is None:  # pragma: no cover - programs come from resolution
            continue
        tool = operation.tool
        holder = getattr(tool, "holder", None)
        if holder is None:
            return CollisionReport(
                state="unresolvable",
                verdict=None,
                samples_evaluated=0,
                subsample=subsample,
                booleans_evaluated=0,
                checked_bodies=(),
                scene=tuple(body.name for body in scene),
                reason="undeclared_scene",
                detail=(
                    f"tool {tool.id!r} declares no holder envelope, so there is no "
                    "collision claim to make at all (CAM.md §3.5/§5.5)"
                ),
            )
        if operation.entry.id not in solids:
            solids[operation.entry.id] = tool_solid(
                diameter_mm=tool.diameter_mm,
                flute_length_mm=tool.flute_length_mm,
                shank_diameter_mm=tool.shank_diameter_mm,
                stickout_mm=tool.stickout_mm,
                holder_diameter_mm=holder.diameter_mm,
                holder_length_mm=holder.length_mm,
            )
    collision_grid = _collision_grid(resolved, program)[::subsample]
    sample_counts = Counter(op_id for op_id, _move_index, _point in collision_grid)
    body_names: dict[str, tuple[str, ...]] = {
        op_id: (("shank", "holder") if solid.shank is not None else ("holder",))
        for op_id, solid in solids.items()
    }
    present_names = {name for op_id, _, _ in collision_grid for name in body_names[op_id]}
    checked_names = [name for name in ("shank", "holder") if name in present_names]
    work: dict[str, dict[str, JSONValue]] = {
        op_id: {
            "operation": op_id,
            "samples_evaluated": samples,
            "checked_bodies": list(body_names[op_id]),
            "potential_booleans": samples * len(body_names[op_id]) * len(scene),
            "booleans_evaluated": 0,
        }
        for op_id, samples in sample_counts.items()
    }
    potential_booleans = sum(int(item["potential_booleans"]) for item in work.values())

    rotation = (0.0, 0.0, 0.0)  # tool, motion and scene all use resolved WCS
    stock_top = resolved.stock_wcs_max_mm[2]
    booleans = 0
    delay_pending = bool((fault or {}).get("slow_collision_native_s"))
    events: list[Mapping[str, JSONValue]] = []
    findings: list[Mapping[str, JSONValue]] = []
    holder_worst: tuple[int, float] | None = None
    for sample_index, (op_id, move_index, point) in enumerate(collision_grid):
        solid = solids[op_id]
        bodies: list[tuple[str, Any]] = []
        if solid.shank is not None:
            bodies.append(("shank", solid.shank))
        bodies.append(("holder", solid.holder))
        for body_name, body in bodies:
            placed = _placed_body(body, rotation, point)
            for scene_body in scene:
                try:
                    if delay_pending:
                        _native_fault_delay(
                            fault or {},
                            "slow_collision_native_s",
                            entered_key="collision_entered_file",
                        )
                        delay_pending = False
                    injected_overlap = (fault or {}).get("collision_overlap")
                    overlap = (
                        float(injected_overlap)
                        if isinstance(injected_overlap, int | float)
                        else float(interference(placed, scene_body.shape))
                    )
                except Exception as exc:
                    raise CamCheckError(
                        f"invalid collision volume for {body_name} "
                        f"against {scene_body.name}: {exc}",
                        reason="undeclared_scene",
                        data={
                            "move": move_index,
                            "sample": sample_index,
                            "body": body_name,
                            "scene_body": scene_body.name,
                            "samples_evaluated": len(collision_grid),
                            "checked_bodies": checked_names,
                            "scene": [item.name for item in scene],
                            "booleans_evaluated": booleans,
                            "potential_booleans": potential_booleans,
                            "work_by_operation": list(work.values()),
                        },
                    ) from exc
                booleans += 1
                work[op_id]["booleans_evaluated"] = int(work[op_id]["booleans_evaluated"]) + 1
                if not math.isfinite(overlap) or overlap < 0:
                    raise CamCheckError(
                        f"invalid collision volume for {body_name} against {scene_body.name}",
                        reason="undeclared_scene",
                        data={
                            "move": move_index,
                            "sample": sample_index,
                            "body": body_name,
                            "scene_body": scene_body.name,
                            "samples_evaluated": len(collision_grid),
                            "checked_bodies": checked_names,
                            "scene": [item.name for item in scene],
                            "booleans_evaluated": booleans,
                            "potential_booleans": potential_booleans,
                            "work_by_operation": list(work.values()),
                        },
                    )
                if overlap > 0.0:
                    events.append(
                        {
                            "move": move_index,
                            "sample": sample_index,
                            "operation": op_id,
                            "body": body_name,
                            "scene_body": scene_body.name,
                            "overlap_mm3": overlap,
                        }
                    )
        # The cheap declared-numbers advisory (§5.5): the holder envelope's
        # lowest point below the stock top in WCS, for every spindle axis.
        holder_low = point[2] + solid.holder_extent_mm[0]
        depth = stock_top - holder_low
        if depth > 0.0 and (holder_worst is None or depth > holder_worst[1]):
            holder_worst = (sample_index, depth)

    for event in events:
        findings.append(
            {
                "id": f"collision:{event['operation']}:{event['sample']}",
                "severity": "crash_risk",
                "reason": "collision_at_samples",
                **dict(event),
            }
        )
    if holder_worst is not None:
        findings.append(
            {
                "id": f"holder_below_stock_top:{resolved.setup.id}",
                "severity": "advisory",
                "reason": "holder_below_stock_top_at_samples",
                "sample": holder_worst[0],
                "depth_mm": holder_worst[1],
            }
        )
    verdict = "collision_at_samples" if events else "no_collision_at_samples_in_declared_scene"
    return CollisionReport(
        state="checked",
        verdict=verdict,
        samples_evaluated=len(collision_grid),
        subsample=subsample,
        booleans_evaluated=booleans,
        checked_bodies=tuple(checked_names),
        scene=tuple(body.name for body in scene),
        potential_booleans=potential_booleans,
        work_by_operation=tuple(work.values()),
        events=tuple(events),
        findings=tuple(findings),
    )


# --------------------------------------------------------------------------
# §5.3 removal simulation — bounded, sampled, directed halves


@dataclass(frozen=True)
class SimulationReport:
    """The §5.3 record: directed halves, deviation, samples, step, floor.

    ``iou`` is REPORTED and is not a legal threshold (§5.3, ``COMPARE.md``
    §1): the verdicts key on the directed halves — ``b_only_mm3`` (gouge)
    and ``a_only_mm3`` (rest) — against the setup's declared budgets.
    """

    verdict: str
    a_only_mm3: float
    b_only_mm3: float
    common_mm3: float
    iou: float
    max_deviation_mm: float
    samples_evaluated: int
    per_op: tuple[Mapping[str, JSONValue], ...]
    floor_mm3: float
    floor_inputs: Mapping[str, JSONValue]
    budgets: Mapping[str, float]
    findings: tuple[Mapping[str, JSONValue], ...] = ()

    def to_json(self) -> dict[str, JSONValue]:
        return {
            "verdict": self.verdict,
            "a_only_mm3": self.a_only_mm3,
            "b_only_mm3": self.b_only_mm3,
            "common_mm3": self.common_mm3,
            "iou": self.iou,
            "max_deviation_mm": self.max_deviation_mm,
            "samples_evaluated": self.samples_evaluated,
            "per_op": [dict(item) for item in self.per_op],
            "min_resolvable_mm3": self.floor_mm3,
            "min_resolvable_inputs": dict(self.floor_inputs),
            "budgets": {name: self.budgets[name] for name in sorted(self.budgets)},
            "findings": [dict(finding) for finding in self.findings],
        }


def _removal_boolean(stock: Any, swept: Any, fault: Mapping[str, JSONValue]) -> Any:
    """The one removal boolean, seamed for the gate's fault injection.

    ``fault`` comes from the check invocation (a gate-only parameter, the
    ``on_between_scans`` precedent): ``slow_boolean_s`` sleeps here — where
    the §5.8 ceiling must catch it — and ``null_boolean`` returns ``None``,
    which the child files as ``removal_boolean_failed`` rather than reporting
    a partial solid (Gate G14C clause 14).
    """
    delay = fault.get("slow_boolean_s")
    if isinstance(delay, int | float) and delay > 0:
        time.sleep(float(delay))
    if fault.get("null_boolean"):
        return None
    return stock - swept


def _balanced_fuse(shapes: list[Any]) -> Any:
    """Pairwise-tree fuse: the same union as a linear fold, in O(log n) depth."""
    layer = shapes
    while len(layer) > 1:
        merged: list[Any] = []
        for index in range(0, len(layer) - 1, 2):
            merged.append(layer[index] + layer[index + 1])
        if len(layer) % 2:
            merged.append(layer[-1])
        layer = merged
    return layer[0]


def _sim_child(conn: Any, spec: Mapping[str, Any]) -> None:  # pragma: no cover
    from hephaestus.geom.step_io import quiet_messenger

    quiet_messenger()
    try:
        _sim_child_run(conn, spec)
    except Exception as exc:
        conn.send(("refusal", ("removal_boolean_failed", str(exc))))
    finally:
        conn.close()


def _sim_child_run(conn: Any, spec: Mapping[str, Any]) -> None:  # pragma: no cover
    """One setup's removal simulation, where a kill cannot take the session down.

    Runs in a spawned subprocess (the ``COMPARE.md`` §5 pattern, the
    ``_diff_child``/``_sweep_child`` shape). Message protocol, in order: one
    ``("op", {...})`` per operation AS ITS SWEEP COMPLETES — a ceiling kill
    after the n-th send still leaves the caller holding n operations'
    progress (the moves already simulated) — then exactly one of
    ``("full", record)`` or ``("refusal", (reason, detail))``.
    """
    from build123d import Align, Box, Cylinder, Pos
    from build123d.topology import Shape
    from hephaestus.core.executor.artifact_geometry import load_brep_shape
    from hephaestus.geom.compare import solid_diff

    fault_early: Mapping[str, JSONValue] = spec.get("fault") or {}
    pid_file = fault_early.get("pid_file")
    if isinstance(pid_file, str) and pid_file:
        # Gate seam (clause G14C-13): the parent's kill must leave a DEAD
        # subprocess, and the gate proves it by pid rather than by trust.
        Path(pid_file).write_text(str(os.getpid()), encoding="utf-8")
    if fault_early.get("child_exit"):
        os._exit(23)  # gate-only worker-death seam, never a tool argument
    target = load_brep_shape(Path(str(spec["target_brep"])).read_bytes())
    if not isinstance(target, Shape):
        raise ValueError("CAM target is not a BRep shape")
    stock_min: Sequence[float] = spec["stock_min"]
    stock_max: Sequence[float] = spec["stock_max"]
    extents = [stock_max[axis] - stock_min[axis] for axis in range(3)]
    stock = Pos(*stock_min) * Box(
        extents[0], extents[1], extents[2], align=(Align.MIN, Align.MIN, Align.MIN)
    )
    fault: Mapping[str, JSONValue] = spec.get("fault") or {}

    swept_parts: list[Any] = []
    samples_total = 0
    for op_spec in cast("Sequence[Mapping[str, Any]]", spec["ops"]):
        cutter = Cylinder(
            float(op_spec["cutter_diameter_mm"]) / 2.0,
            float(op_spec["cutter_flute_length_mm"]),
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        )
        moves = tuple(
            Move(
                kind=item["kind"],
                x=float(item.get("x", 0.0)),
                y=float(item.get("y", 0.0)),
                z=float(item.get("z", 0.0)),
                i=item.get("i"),
                j=item.get("j"),
            )
            for item in cast("Sequence[Mapping[str, Any]]", op_spec["moves"])
        )
        placements = grid_placements(moves, float(op_spec["step_mm"]))
        placed = [Pos(*point) * cutter for _, point in placements]
        if placed:
            swept_op = _balanced_fuse(placed)
            if not swept_op.is_valid:
                raise ValueError(f"operation {op_spec['op']}: sampled tool union is invalid")
            swept_parts.append(swept_op)
        samples_total += len(placements)
        conn.send(
            (
                "op",
                {
                    "op": str(op_spec["op"]),
                    "samples": len(placements),
                    "moves": len(moves),
                },
            )
        )
    if not swept_parts:
        conn.send(("refusal", ("removal_boolean_failed", "no cutting moves to simulate")))
        conn.close()
        return
    swept = _balanced_fuse(swept_parts)
    if not swept.is_valid:
        raise ValueError("sampled tool union is invalid")
    removed = _removal_boolean(stock, swept, fault)
    volume = 0.0
    if removed is not None:
        try:
            volume = float(removed.volume)
        except Exception:
            volume = 0.0
    if removed is None or volume <= 0.0 or not removed.is_valid:
        conn.send(
            (
                "refusal",
                (
                    "removal_boolean_failed",
                    "the stock-minus-swept boolean produced no solid; a partial solid is "
                    "never reported as a result (CAM.md §5.3, Gate G14C clause 14)",
                ),
            )
        )
        conn.close()
        return
    diff = solid_diff(removed, target, align="as_posed")
    conn.send(
        (
            "full",
            {
                "a_only_mm3": diff.volume.a_only_mm3,
                "b_only_mm3": diff.volume.b_only_mm3,
                "common_mm3": diff.volume.common_mm3,
                "iou": diff.volume.iou,
                "max_deviation_mm": diff.surface.max_deviation_mm,
                "samples_evaluated": samples_total,
            },
        )
    )
    conn.close()


def _inline_contained_sim(spec: dict[str, Any], **_kwargs: Any) -> Any:
    """Same native computation inside the manager-owned worker; no nested owner.

    Controller deadline kills the whole cgroup. No pickle transport, guardian,
    process group, numeric signal, child projection or disk program.
    """
    messages: list[tuple[str, Any]] = []

    class Sink:
        def send(self, value: tuple[str, Any]) -> None:
            messages.append(value)

        def close(self) -> None:
            pass

    try:
        _sim_child_run(Sink(), spec)
    except Exception:
        return None, ("removal_boolean_failed", "native removal refused"), ()
    ops = tuple(payload for kind, payload in messages if kind == "op")
    terminal = [(kind, payload) for kind, payload in messages if kind != "op"]
    if len(terminal) != 1:
        return None, ("removal_boolean_failed", "native removal incomplete"), ops
    kind, payload = terminal[0]
    return (payload, None, ops) if kind == "full" else (None, payload, ops)


def _bounded_sim(
    spec: dict[str, Any],
    *,
    setup_id: str,
    timeout_s: float,
    cheap: Mapping[str, JSONValue] | None,
    on_progress: Callable[[tuple[Mapping[str, JSONValue], ...]], None] | None = None,
) -> tuple[
    dict[str, JSONValue] | None, tuple[str, str] | None, tuple[Mapping[str, JSONValue], ...]
]:
    """Run the removal simulation under the wall-clock ceiling (§5.8).

    Returns ``(record, refusal, per_op progress)``. A ceiling kill or child
    death raises :class:`CamSimTimeout` carrying the per-op progress that
    streamed in, the names of the lost halves, and the cheap facts the
    parent already holds.
    """
    from hephaestus.core.executor.bounded_pass import run_bounded_pass

    ops: list[Mapping[str, JSONValue]] = []
    outcome: tuple[str, Any] | None = None
    cut_short = f"did not finish within {timeout_s:g}s and was killed"

    def _receive(kind: str, payload: Any) -> bool:
        nonlocal outcome
        if kind == "op":
            ops.append(cast("Mapping[str, JSONValue]", payload))
            if on_progress is not None:
                on_progress(tuple(ops))
            return False
        outcome = (kind, payload)
        return True

    pass_outcome = run_bounded_pass(_sim_child, (spec,), timeout_s=timeout_s, on_message=_receive)
    if pass_outcome.died:
        return (
            None,
            (
                "cam_sim_child_died",
                f"subprocess died (exit code {pass_outcome.exit_code})",
            ),
            tuple(ops),
        )

    if outcome is not None:
        kind, payload = outcome
        if kind == "full":
            return cast("dict[str, JSONValue]", payload), None, tuple(ops)
        reason, detail = cast("tuple[str, str]", payload)
        return None, (reason, detail), tuple(ops)
    moves_simulated = sum(int(cast("int", op.get("moves", 0))) for op in ops)
    raise CamSimTimeout(
        f"setup {setup_id}: removal simulation {cut_short} (CAM.md §5.8, ceiling "
        f"{timeout_s:g}s via {CAM_SIM_TIMEOUT_ENV}); lost: removal_boolean, "
        "surface_sampling",
        setup_id=setup_id,
        timeout_s=timeout_s,
        moves_simulated=moves_simulated,
        ops_simulated=tuple(ops),
        lost=("removal_boolean", "surface_sampling"),
        cheap=cheap,
    )


# --------------------------------------------------------------------------
# the per-setup record (§5.9)


@dataclass(frozen=True)
class ProgramStatus:
    """The §5.9 per-setup result record ``check_program`` returns.

    ``state`` follows the ``MotionStatus`` rule (``KINEMATICS.md`` §2): an
    unresolvable setup makes every check on it unresolvable — named, never
    skipped, never conflated with a failing check. No field anywhere in this
    record carries program text.
    """

    setup_id: str
    state: str
    source_artifact_ref: str | None = None
    records: Mapping[str, JSONValue] = field(default_factory=dict[str, "JSONValue"])
    operations: tuple[Mapping[str, JSONValue], ...] = ()
    coverage: CoverageReport | None = None
    round_trip: RoundTripReport | None = None
    simulation: SimulationReport | None = None
    collision: CollisionReport | None = None
    refusals: tuple[Mapping[str, JSONValue], ...] = ()
    findings: tuple[Mapping[str, JSONValue], ...] = ()
    reason: str | None = None
    detail: str | None = None
    stale: tuple[str, ...] = ()

    def blocking(self) -> tuple[str, ...]:
        """Incomplete, refused or non-success checks block (CAM.md §9)."""
        from hephaestus.core.cam_status import program_blockers

        return tuple(identifier for identifier, _ in program_blockers(self.to_json()))

    def to_json(self) -> dict[str, JSONValue]:
        return {
            "setup": self.setup_id,
            "state": self.state,
            "stale": list(self.stale),
            "source_artifact_ref": self.source_artifact_ref,
            "records": dict(self.records),
            "operations": [dict(op) for op in self.operations],
            "coverage": None if self.coverage is None else self.coverage.to_json(),
            "round_trip": None if self.round_trip is None else self.round_trip.to_json(),
            "simulation": None if self.simulation is None else self.simulation.to_json(),
            "collision": None if self.collision is None else self.collision.to_json(),
            "refusals": [dict(refusal) for refusal in self.refusals],
            "findings": [dict(finding) for finding in self.findings],
            "reason": self.reason,
            "detail": self.detail,
        }


def _feed_facts(resolved: ResolvedSetup, program: SetupProgram) -> list[dict[str, JSONValue]]:
    """Per-operation cheap facts: feeds with sources, ladder facts, samples."""
    facts: list[dict[str, JSONValue]] = []
    by_id = {op.entry.id: op for op in resolved.operations}
    for op_program in program.operations:
        entry = by_id.get(op_program.op_id)
        fact: dict[str, JSONValue] = {
            "op": op_program.op_id,
            "tool": op_program.tool_id,
            "moves": len(op_program.moves),
            "loops_emitted": op_program.loops_emitted,
            "refusals": [dict(refusal) for refusal in op_program.refusals],
        }
        if op_program.feeds is not None:
            fact["feeds"] = op_program.feeds.to_json()
        if entry is not None:
            fact["step_mm"] = entry.step_mm
            fact["floor_mm3"] = entry.floor_mm3
        facts.append(fact)
    return facts


def _simulation_report(
    resolved: ResolvedSetup,
    record: Mapping[str, JSONValue],
    per_op: tuple[Mapping[str, JSONValue], ...],
) -> SimulationReport:
    """Assemble the §5.3 record and decide the verdict from the directed halves."""
    for name in ("a_only_mm3", "b_only_mm3", "common_mm3", "iou", "max_deviation_mm"):
        value = record.get(name)
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
            or value < 0
        ):
            raise CamCheckError(
                f"simulation produced invalid {name}", reason="removal_boolean_failed"
            )
    budgets = {name: float(resolved.setup.tolerance[name]) for name in resolved.setup.tolerance}
    a_only = float(cast("float", record["a_only_mm3"]))
    b_only = float(cast("float", record["b_only_mm3"]))
    binding = None
    for operation in resolved.operations:
        if operation.entry.id == resolved.binding_floor_operation:
            binding = operation
    if binding is None and resolved.operations:
        binding = resolved.operations[0]
    floor_inputs: dict[str, JSONValue] = {}
    if binding is not None:
        floor_inputs = {
            "operation": binding.entry.id,
            "step_mm": binding.step_mm,
            "r_mm": binding.tool.diameter_mm / 2.0,
            "doc_mm": binding.feeds.doc_mm,
        }
    findings: list[Mapping[str, JSONValue]] = []
    verdict = "matches_at_samples"
    if b_only > budgets.get("gouge_budget_mm3", math.inf):
        verdict = "gouge_at_samples"
        findings.append(
            {
                "id": f"gouge:{resolved.setup.id}",
                "severity": "part_risk",
                "reason": "gouge_at_samples",
                "b_only_mm3": b_only,
                "budget_mm3": budgets["gouge_budget_mm3"],
            }
        )
    if a_only > budgets.get("rest_budget_mm3", math.inf):
        if verdict == "matches_at_samples":
            verdict = "rest_at_samples"
        findings.append(
            {
                "id": f"rest:{resolved.setup.id}",
                "severity": "part_risk",
                "reason": "rest_at_samples",
                "a_only_mm3": a_only,
                "budget_mm3": budgets["rest_budget_mm3"],
            }
        )
    deviation = float(cast("float", record["max_deviation_mm"]))
    if deviation > budgets["max_deviation_mm"]:
        if verdict == "matches_at_samples":
            # Deviation has no directed sign. Do not mislabel it as gouge/rest.
            verdict = "unverifiable"
        findings.append(
            {
                "id": f"deviation:{resolved.setup.id}",
                "severity": "part_risk",
                "reason": "max_deviation_exceeded_at_samples",
                "max_deviation_mm": deviation,
                "budget_mm": budgets["max_deviation_mm"],
            }
        )
    return SimulationReport(
        verdict=verdict,
        a_only_mm3=a_only,
        b_only_mm3=b_only,
        common_mm3=float(cast("float", record["common_mm3"])),
        iou=float(cast("float", record["iou"])),
        max_deviation_mm=float(cast("float", record["max_deviation_mm"])),
        samples_evaluated=int(cast("int", record["samples_evaluated"])),
        per_op=per_op,
        floor_mm3=resolved.floor_mm3,
        floor_inputs=floor_inputs,
        budgets=budgets,
        findings=tuple(findings),
    )


def _check_setup_local(
    layout: ProjectLayout,
    store: OpStore,
    setup_id: str,
    *,
    tools: Any = None,
    materials: Any | None = None,
    post: CamPost = REFERENCE_POST,
    collision_subsample: int | None = None,
    timeout_s: float | None = None,
    scratch: Path | None = None,
    resolver: AnchorResolver | None = None,
    states: Mapping[str, CamLedgerState] | None = None,
    fault: Mapping[str, JSONValue] | None = None,
    simulate: bool = True,
    raise_timeout: bool = False,
    progress: Callable[[ProgramStatus], None] | None = None,
) -> ProgramStatus:
    """One setup's §5.9 record: resolve, generate, then check every half.

    Order is the §5.8 discipline: the cheap, exhaustive halves (coverage,
    round-trip, feed sources, ladder facts) are computed FIRST, so a
    simulation ceiling kill still returns everything that did not need the
    kernel — the :class:`CamSimTimeout` refusal is filed in the record with
    the cheap facts present, never raised past this function.

    ``collision_subsample`` may only refine the grid downward (§5.5); a
    coarser override is refused ``invalid_collision_subsample`` and an
    override to ``1`` is accepted. ``fault`` is the gate's injection seam.
    """
    scratch_dir = scratch or Path(tempfile.mkdtemp(prefix="heph-cam-check-"))
    if not isinstance(resolver, _PinnedResolver):
        _states, resolver, _revision, _registries = _capture(layout, store, scratch_dir)
    status = _check_captured_setup(
        layout,
        store,
        setup_id,
        resolver=resolver,
        scratch=scratch_dir,
        post=post,
        collision_subsample=collision_subsample,
        timeout_s=timeout_s,
        fault=fault,
        simulate=simulate,
        raise_timeout=raise_timeout,
        progress=progress,
    )
    status = replace(status, records={**status.records, "input_refs": dict(resolver.input_refs)})
    _phase_gate(fault or {}, "setup_return")
    # Supplying a captured resolver changes computation inputs, never the
    # authority of this public live API. Historical replay uses the private
    # computation below explicitly, not a resolver-class authority switch.
    return current_statuses(layout, store, (status,))[0]


def _check_captured_setup(
    layout: ProjectLayout,
    store: OpStore,
    setup_id: str,
    *,
    resolver: _PinnedResolver,
    scratch: Path,
    post: CamPost = REFERENCE_POST,
    collision_subsample: int | None = None,
    timeout_s: float | None = None,
    fault: Mapping[str, JSONValue] | None = None,
    simulate: bool = True,
    raise_timeout: bool = False,
    progress: Callable[[ProgramStatus], None] | None = None,
    _contained: bool = False,
) -> ProgramStatus:
    """Immutable computation only; never supplies current publication authority.

    Full runs guard publication and return separately; SnapshotProgramContext
    deliberately exposes historical facts. No public live path bypasses its
    current guard merely because these inputs have already been captured.
    """
    from hephaestus.core.executor.artifact_geometry import write_brep_shape

    ceiling = cam_sim_timeout_s() if timeout_s is None else _timeout(timeout_s)
    scratch_dir = scratch
    # All consumers belong to the resolver's single captured epoch.
    if resolver.registries is None:
        return ProgramStatus(
            setup_id=setup_id, state="unresolvable", reason="incomplete_cam_snapshot"
        )
    states = resolver.states
    tools, materials = resolver.registries.tools, resolver.registries.materials
    subsample = CAM_COLLISION_SUBSAMPLE if collision_subsample is None else collision_subsample
    if collision_subsample is not None:
        if type(collision_subsample) is not int or collision_subsample < 1:
            raise CamCheckError(
                f"setup {setup_id}: collision subsample must be a positive integer "
                f"(got {collision_subsample!r})",
                reason="invalid_collision_subsample",
                data={"setup": setup_id},
            )
        if collision_subsample > CAM_COLLISION_SUBSAMPLE:
            raise CamCheckError(
                f"setup {setup_id}: collision subsample {collision_subsample} is coarser "
                f"than CAM_COLLISION_SUBSAMPLE = {CAM_COLLISION_SUBSAMPLE}; the override is "
                "downward only — an operator may pay for a finer grid, nothing may declare "
                "a coarser one (CAM.md §5.5)",
                reason="invalid_collision_subsample",
                data={
                    "setup": setup_id,
                    "subsample": collision_subsample,
                    "max": CAM_COLLISION_SUBSAMPLE,
                },
            )

    try:
        resolved = resolve_setup(
            layout,
            store,
            setup_id,
            tools=tools,
            materials=materials,
            scratch=scratch_dir,
            resolver=resolver,
            states=states,
        )
    except MachiningError as exc:
        return ProgramStatus(
            setup_id=setup_id,
            state="unresolvable",
            refusals=(exc.to_json(),),
            reason=exc.reason,
            detail=exc.message,
        )

    _phase_gate(fault or {}, "generation")
    program, trip = _parsed_program(generate_setup(resolved), post)
    refusals, refused_ops, collision_capped = _generation_census(resolved, program, subsample)

    # -- the cheap, exhaustive halves FIRST (§5.8) --------------------------
    active_ops = tuple(entry.entry for entry in resolved.operations)
    active_setups = {entry.id for entry in states["setup"].active}
    all_ops = tuple(
        cast("OperationEntry", entry)
        for entry in states["operation"].active
        if cast("OperationEntry", entry).setup in active_setups
    )
    # Positive claims, like duplicate claims, are project-wide. Merely seeing
    # another setup's declaration is insufficient: resolve and generate it
    # against this same frozen epoch so a refused/withdrawn claimant cannot
    # manufacture coverage. This is a declaration census, not stock simulation.
    for other_setup in sorted(
        (cast("SetupEntry", entry) for entry in states["setup"].active),
        key=lambda entry: entry.order,
    ):
        other_id = other_setup.id
        if other_id == setup_id:
            continue
        other_ops = tuple(op for op in all_ops if op.setup == other_id)
        if not other_ops:
            continue
        try:
            other = resolve_setup(
                layout,
                store,
                other_id,
                tools=tools,
                materials=materials,
                scratch=scratch_dir,
                resolver=resolver,
                states=states,
            )
            other_program, _other_trip = _parsed_program(generate_setup(other), post)
        except MachiningError as exc:
            refused_ops.update({op.id: exc.to_json() for op in other_ops})
            continue
        _other_refusals, other_refused, _other_capped = _generation_census(
            other, other_program, subsample
        )
        refused_ops.update(other_refused)
    coverage = coverage_check(resolved, active_ops, refused_ops, resolver, all_operations=all_ops)
    op_facts = _feed_facts(resolved, program)
    findings: list[Mapping[str, JSONValue]] = []
    for occlusion in coverage.occlusions:
        findings.append(
            {
                "id": f"occlusion:{occlusion['operation']}",
                "severity": "part_risk",
                **dict(occlusion),
            }
        )

    tools_records: list[JSONValue] = []
    for operation in resolved.operations:
        tools_records.append(
            {
                "id": operation.tool.id,
                "registry": getattr(operation.tool, "registry", ""),
                "registry_digest": getattr(operation.tool, "digest", ""),
            }
        )
    records: dict[str, JSONValue] = {
        "stock": resolved.stock.to_json(),
        "wcs_frame": resolved.frame.to_json(),
        "declaration_refs": dict(resolved.declaration_refs),
        "wcs": resolved.wcs.to_json(),
        "fixture": resolved.fixture.to_json(),
        "material": dict(resolved.material_record),
        "tools": tools_records,
        "post": post.to_json(),
        "generations": dict(resolved.declaration_generations),
    }
    cheap: dict[str, JSONValue] = {
        "coverage": coverage.verdict,
        "round_trip": None if trip is None else trip.verdict,
        "moves": len(program.move_list),
        "feed_sources": [
            {
                "op": fact["op"],
                "sources": cast("Mapping[str, JSONValue]", fact["feeds"]).get("sources"),
            }
            for fact in op_facts
            if "feeds" in fact
        ],
    }
    # Program text never leaves RAM, including in a failed result or traceback.
    import hashlib

    records["program_sha256"] = hashlib.sha256(emit_program(program.move_list, post)).hexdigest()
    records["artifact_refs"] = dict(resolver.artifact_refs())
    records["input_refs"] = dict(resolver.input_refs)
    source_ref = resolved.wcs_artifact_ref
    collision: CollisionReport | None = None

    def report_progress(
        sim_ops: tuple[Mapping[str, JSONValue], ...] = (),
    ) -> None:
        if progress is None:
            return
        progress_records = dict(records)
        if sim_ops:
            progress_records["_timeout_ops"] = [dict(op) for op in sim_ops]
        progress(
            ProgramStatus(
                setup_id=setup_id,
                state="checked",
                source_artifact_ref=source_ref,
                records=progress_records,
                operations=tuple(op_facts),
                coverage=coverage,
                round_trip=trip,
                collision=collision,
                refusals=tuple(refusals),
                findings=tuple(findings),
            )
        )

    report_progress()

    # -- collision (declared scene only, §5.5) ------------------------------
    if not collision_capped and trip is not None and trip.verdict == "round_trip_identical":
        fixture = resolved.fixture
        try:
            scene = resolve_scene(resolved, fixture, resolver)
            collision = collision_check(resolved, program, scene, subsample=subsample, fault=fault)
        except CamCheckError as exc:
            refusals.append(exc.to_json())
            collision = CollisionReport(
                state="unresolvable",
                verdict=None,
                samples_evaluated=int(exc.data.get("samples_evaluated", 0)),
                subsample=subsample,
                booleans_evaluated=int(exc.data.get("booleans_evaluated", 0)),
                checked_bodies=tuple(cast("Sequence[str]", exc.data.get("checked_bodies", []))),
                scene=tuple(cast("Sequence[str]", exc.data.get("scene", []))),
                potential_booleans=int(exc.data.get("potential_booleans", 0)),
                work_by_operation=tuple(
                    cast(
                        "Sequence[Mapping[str, JSONValue]]",
                        exc.data.get("work_by_operation", []),
                    )
                ),
                reason=exc.reason,
                detail=exc.message,
            )
        findings.extend(collision.findings)
        if collision.state == "unresolvable":
            refusals.append(
                {
                    "reason": collision.reason,
                    "message": collision.detail,
                    "data": {"setup": setup_id},
                }
            )
        report_progress()

    # -- the removal simulation, bounded (§5.3/§5.8) ------------------------
    simulation: SimulationReport | None = None
    if (
        simulate
        and trip is not None
        and trip.verdict == "round_trip_identical"
        and program.move_list.moves
        and not any(r.get("reason") == "sample_cap_exceeded" for r in refusals)
    ):
        target_part = resolved.stock.origin_anchor.partition(":")[0]
        try:
            geometry, _ = resolver.locate(target_part, "part")
            target_path = scratch_dir / f"cam-target-{setup_id}.brep"
            write_brep_shape(resolved.frame.local_shape(geometry.shape), target_path)
            spec: dict[str, Any] = {
                "target_brep": str(target_path),
                "stock_min": list(resolved.stock_wcs_min_mm),
                "stock_max": list(resolved.stock_wcs_max_mm),
                "fault": dict(fault or {}),
                "ops": [
                    {
                        "op": op_program.op_id,
                        "step_mm": next(
                            op.step_mm
                            for op in resolved.operations
                            if op.entry.id == op_program.op_id
                        ),
                        "cutter_diameter_mm": next(
                            op.tool.diameter_mm
                            for op in resolved.operations
                            if op.entry.id == op_program.op_id
                        ),
                        "cutter_flute_length_mm": next(
                            op.tool.flute_length_mm
                            for op in resolved.operations
                            if op.entry.id == op_program.op_id
                        ),
                        # Parsed coordinates, not the pre-post internal path.
                        # A rounded sliver may refuse; it must not be hidden by
                        # simulating a different path than the round-trip read.
                        "moves": [
                            {
                                "kind": move.kind,
                                "x": move.x,
                                "y": move.y,
                                "z": move.z,
                                "i": move.i,
                                "j": move.j,
                            }
                            for move in op_program.moves
                        ],
                    }
                    for op_program in program.operations
                    if op_program.moves
                ],
            }
            simulate_fn = _inline_contained_sim if _contained else _bounded_sim
            record, sim_refusal, per_op = simulate_fn(
                spec,
                setup_id=setup_id,
                timeout_s=ceiling,
                cheap=cheap,
                on_progress=None if progress is None else report_progress,
            )
            if sim_refusal is not None:
                reason, detail = sim_refusal
                refusals.append(
                    {
                        "reason": reason,
                        "message": detail,
                        "data": {
                            "setup": setup_id,
                            "ops_simulated": [dict(op) for op in per_op],
                            "cheap": cheap,
                        },
                    }
                )
            elif record is not None:
                simulation = _simulation_report(resolved, record, per_op)
                findings.extend(simulation.findings)
        except CamSimTimeout as exc:
            # Inside a CHECKS predicate the timeout must reach the checks
            # engine, which records the check as unverifiable (§5.8); on the
            # tool/CLI path it is FILED, cheap facts riding it, so one killed
            # simulation never empties the rest of the record.
            if raise_timeout:
                raise
            refusals.append(exc.to_json())
        except CamCheckError as exc:
            refusals.append(exc.to_json())
        except UnresolvableAnchorError as exc:  # pragma: no cover - resolution passed above
            refusals.append({"reason": exc.reason, "message": exc.detail, "data": {}})

    status = ProgramStatus(
        setup_id=setup_id,
        state="checked",
        source_artifact_ref=source_ref,
        records=records,
        operations=tuple(op_facts),
        coverage=coverage,
        round_trip=trip,
        simulation=simulation,
        collision=collision,
        refusals=tuple(refusals),
        findings=tuple(findings),
    )
    if progress is not None:
        progress(replace(status, records={**status.records, "_check_complete": True}))
    return status


def current_statuses(
    layout: ProjectLayout,
    store: OpStore,
    statuses: tuple[ProgramStatus, ...],
    *,
    complete: bool = False,
) -> tuple[ProgramStatus, ...]:
    """Current return boundary; never changes captured measurement fields."""
    from hephaestus.core.cam_epoch import current_programs

    with current_programs(
        layout, store, [status.to_json() for status in statuses], complete=complete
    ) as rows:
        return tuple(
            replace(statuses[index], stale=tuple(cast("list[str]", row["stale"])))
            if index < len(statuses)
            else ProgramStatus(
                setup_id=str(row["setup"]),
                state="unresolvable",
                reason="input_epoch_changed",
                stale=tuple(cast("list[str]", row["stale"])),
            )
            for index, row in enumerate(rows)
        )


def _check_program_local(
    layout: ProjectLayout,
    store: OpStore,
    setup_ids: Sequence[str] | None = None,
    *,
    tools: Any = None,
    materials: Any | None = None,
    post: CamPost = REFERENCE_POST,
    collision_subsample: int | None = None,
    timeout_s: float | None = None,
    scratch: Path | None = None,
    record: bool = True,
    fault: Mapping[str, JSONValue] | None = None,
    progress: Callable[[ProgramStatus], None] | None = None,
    census: Callable[[tuple[str, ...], bool], None] | None = None,
    prepared: Callable[[tuple[tuple[ProgramStatus, ...], bool]], None] | None = None,
    request_id: str = "",
) -> tuple[tuple[ProgramStatus, ...], bool]:
    """``check_program(setup_ids?)``: every active setup's §5.9 record.

    A full run (``setup_ids is None``) is recorded onto the program-status
    projection so a later read — and the reviewer — sees it; a named subset
    is evaluated but deliberately not projected (``partial``, the
    ``check_assembly``/``check_motion`` rule). Returns ``(statuses,
    partial)``.
    """
    from hephaestus.core.errors import AddressingError

    cam = CamState(layout, store)
    scratch_dir = scratch or Path(tempfile.mkdtemp(prefix="heph-cam-check-"))
    states, resolver, revision, _registries = _capture(layout, store, scratch_dir)
    # Compatibility arguments confer no live authority. Computation consumes
    # the resolver's captured registries, not the caller's indexes.
    active = [entry.id for entry in states["setup"].active]
    partial = setup_ids is not None
    targets: Sequence[str]
    if setup_ids is None:
        targets = active
    else:
        unknown = sorted(set(setup_ids) - set(active))
        if unknown:
            raise AddressingError(
                f"no setup {unknown[0]!r} is declared",
                selector=unknown[0],
                candidates=tuple(active),
            )
        targets = list(setup_ids)

    # The ordered request census is authoritative only after capture and
    # selection validation, and is published before any per-setup work. It is
    # private supervision transport, never a public ProgramStatus field.
    target_census = tuple(targets)
    if census is not None:
        census(target_census, partial)
    _phase_gate(fault or {}, "census")

    statuses = tuple(
        _check_captured_setup(
            layout,
            store,
            setup_id,
            post=post,
            collision_subsample=collision_subsample,
            timeout_s=timeout_s,
            scratch=scratch_dir,
            resolver=resolver,
            fault=fault,
            progress=progress,
        )
        for setup_id in target_census
    )
    # Even a resolution refusal names the captured epoch. Do not stamp the
    # current refs here: they may already belong to a different request.
    statuses = tuple(
        replace(status, records={**status.records, "input_refs": dict(resolver.input_refs)})
        for status in statuses
    )
    # Prepare the candidate before either fault gate. Publication revalidates
    # it under the authority locks and commits only these exact status bytes.
    result = (current_statuses(layout, store, statuses, complete=not partial), partial)
    if prepared is not None:
        prepared(result)
    if record and not partial:
        _phase_gate(fault or {}, "publication")
        _native_fault_delay(
            fault or {},
            "slow_publication_native_s",
            entered_key="publication_entered_file",
        )
        result = (
            _project(
                store,
                cam,
                result[0],
                resolver,
                states,
                revision,
                request_id=request_id,
            ),
            False,
        )
    _phase_gate(fault or {}, "return")
    # Preserve the established last-moment return boundary. A mutation after
    # projection makes both the direct rows and the projection stale; it never
    # turns prepared bytes into live success.
    return current_statuses(layout, store, result[0], complete=not partial), partial


def _project(
    store: OpStore,
    cam: CamState,
    statuses: tuple[ProgramStatus, ...],
    resolver: AnchorResolver,
    states: Mapping[str, CamLedgerState],
    revision: int,
    *,
    request_id: str,
    require_current: bool = False,
    deadline: float | None = None,
    on_commit: Callable[[], None] | None = None,
) -> tuple[ProgramStatus, ...]:
    """Record one full run onto the program-status projection (§11 item 26)."""
    from hephaestus.core.cam_epoch import native_integrity, stale_epoch
    from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager, part_lock
    from hephaestus.core.project_store.projections import ProgramProjection, Projections

    document = canonical_json([status.to_json() for status in statuses]).encode("utf-8")
    blob = store.blobs.put(document)
    completion_blob = store.blobs.put(
        canonical_json(
            {
                "version": 1,
                "request_id": request_id,
                "statuses_blob": blob,
                "complete": True,
            }
        ).encode("utf-8")
    )
    store.gc.pin(blob)
    store.gc.pin(completion_blob)
    if isinstance(resolver, _PinnedResolver):
        resolver.link_inputs(blob)
    locks = LockManager(store)
    projections = Projections(store, locks=locks)
    layout = resolver.layout
    refs = resolver.input_refs if isinstance(resolver, _PinnedResolver) else {}
    native = native_integrity(store, refs)
    native_toolchain = None
    if statuses and statuses[0].records.get("native_aggregate_only") is True:
        from hephaestus.core.native_cam_public import audited_toolchain

        try:
            native_toolchain = audited_toolchain()  # bounded closure reads before locks
            if native_toolchain != statuses[0].records.get("native_toolchain"):
                raise ValueError("native toolchain identity changed")
        except Exception:
            native_toolchain = None
            native = type(native)(
                tuple(sorted({*native.stale, "native_toolchain_unavailable"})),
                native.signatures,
            )
    with (
        locks.holding(PROJECT_CONFIG_LOCK),
        locks.holding(*(part_lock(name) for name in sorted(layout.part_names()))),
    ):
        stale = set(
            stale_epoch(layout, store, refs, native=native, native_toolchain=native_toolchain)
        )
        try:
            active = {entry.id for entry in cam.setups.state().active}
        except Exception:
            active = set()
            stale.add("declarations:setup:unavailable")
        reported = {status.setup_id for status in statuses}
        if active != reported:
            stale.update(("declarations:setup", "declarations"))
        if require_current and (stale or (deadline is not None and time.monotonic() >= deadline)):
            # A completed native job is historical evidence, not authority to
            # replace the current projection after epoch drift or expiry.
            return statuses
        projections.record_program(
            ProgramProjection(
                statuses_blob=blob,
                setup_generation=states["setup"].generation,
                operation_generation=states["operation"].generation,
                audit_revision=revision,
                parts=resolver.artifact_refs(),
                stale=tuple(sorted(stale)),
                input_refs=refs,
                request_id=request_id,
                completion_blob=completion_blob,
            )
        )
        if on_commit is not None:
            on_commit()
    return statuses


def projected_statuses(store: OpStore) -> tuple[Mapping[str, JSONValue], ...] | None:
    """The last projected full run's records, or ``None`` for never evaluated."""
    import json

    from hephaestus.core.project_store.locks import LockManager
    from hephaestus.core.project_store.projections import Projections

    state = Projections(store, locks=LockManager(store)).state()
    if state.program is None:
        return None
    if not store.blobs.has(state.program.statuses_blob):
        return (
            ProgramStatus(
                setup_id="<all>",
                state="unresolvable",
                stale=("completion_evidence_unavailable",),
                detail="committed CAM status bytes are unavailable",
            ).to_json(),
        )
    try:
        raw = json.loads(store.blobs.get(state.program.statuses_blob).decode("utf-8"))
    except (OSError, UnicodeError, ValueError):
        return (
            ProgramStatus(
                setup_id="<all>",
                state="unresolvable",
                stale=("completion_evidence_unavailable",),
                detail="committed CAM status bytes are corrupt",
            ).to_json(),
        )
    rows: tuple[Mapping[str, JSONValue], ...] = tuple(
        cast("Sequence[Mapping[str, JSONValue]]", raw)
    )
    if state.program.stale:
        rows = tuple({**row, "stale": cast("JSONValue", list(state.program.stale))} for row in rows)
    # Old projections without a complete epoch remain readable but cannot
    # regain live authority through this read channel.
    from hephaestus.core.cam_epoch import current_programs
    from hephaestus.core.project_store.layout import load_project

    path = state.program.input_refs.get("config_path")
    if not isinstance(path, str):
        return tuple(
            {**row, "stale": cast("JSONValue", ["incomplete_input_epoch"])} for row in rows
        )
    try:
        layout = load_project(Path(path).parent)
    except (OSError, ValidationError):
        return tuple({**row, "stale": cast("JSONValue", ["inputs_unavailable"])} for row in rows)
    with current_programs(layout, store, rows) as current:
        return current


# --------------------------------------------------------------------------
# one killable whole-check boundary (§5.8)


@dataclass(frozen=True)
class _CamProgress:
    """Private streamed facts plus supervision-only completion metadata."""

    status: ProgramStatus
    check_complete: bool = False
    simulation_ops: tuple[Mapping[str, JSONValue], ...] = ()


@dataclass(frozen=True)
class _CamCensus:
    """Captured ordered request scope; private to whole-request supervision."""

    setup_ids: tuple[str, ...]
    partial: bool


def _cam_check_child(conn: Any, request: Mapping[str, Any]) -> None:  # pragma: no cover
    """Run capture through publication/return authority in one process group."""
    os.setsid()
    from hephaestus.geom.step_io import quiet_messenger

    quiet_messenger()
    try:
        from hephaestus.core.project_store.cam_snapshot import restore
        from hephaestus.core.project_store.layout import load_project, open_store

        layout = load_project(Path(str(request["root"])))
        scratch_value = request.get("scratch")
        scratch = (
            Path(str(scratch_value))
            if isinstance(scratch_value, str)
            else Path(tempfile.mkdtemp(prefix="heph-cam-check-"))
        )
        scratch.mkdir(parents=True, exist_ok=True)
        fault = cast("Mapping[str, JSONValue]", request.get("fault") or {})
        pid_file = fault.get("check_pid_file")
        if isinstance(pid_file, str) and pid_file:
            Path(pid_file).write_text(str(os.getpid()), encoding="utf-8")

        def report_census(setup_ids: tuple[str, ...], partial: bool) -> None:
            conn.send(("census", _CamCensus(setup_ids=setup_ids, partial=partial)))

        def report_prepared(result: tuple[tuple[ProgramStatus, ...], bool]) -> None:
            conn.send(("prepared", (str(request.get("request_id", "")), result)))

        def report(status: ProgramStatus) -> None:
            # Completion and simulation-progress fields are transport facts,
            # never part of the public §5.9 record. Strip them before the
            # process boundary and carry them in a private envelope instead.
            records = dict(status.records)
            check_complete = bool(records.pop("_check_complete", False))
            raw_ops = records.pop("_timeout_ops", [])
            simulation_ops = (
                tuple(cast("Mapping[str, JSONValue]", op) for op in raw_ops if isinstance(op, dict))
                if isinstance(raw_ops, list)
                else ()
            )
            conn.send(
                (
                    "progress",
                    _CamProgress(
                        status=replace(status, records=records),
                        check_complete=check_complete,
                        simulation_ops=simulation_ops,
                    ),
                )
            )

        with open_store(layout) as store:
            _native_fault_delay(
                fault,
                "slow_capture_native_s",
                entered_key="capture_entered_file",
            )
            if request["kind"] == "setup":
                resolver = None
                captured = request.get("captured")
                if isinstance(captured, dict):
                    refs = cast("Mapping[str, Any]", captured["input_refs"])
                    states, registries = restore(layout, store, refs)
                    resolver = _PinnedResolver(
                        layout,
                        store,
                        Publisher(layout, store),
                        scratch,
                        pinned=cast(
                            "Mapping[str, Mapping[str, JSONValue]]",
                            captured.get("pinned", refs.get("parts", {})),
                        ),
                        snapshot_ref="captured CAM run",
                        input_refs=cast("Mapping[str, JSONValue]", refs),
                        states=states,
                        registries=registries,
                    )
                post = cast("CamPost", request["post"])
                subsample = cast("int | None", request.get("collision_subsample"))
                child_timeout = float(request["timeout_s"])
                simulate = bool(request.get("simulate", True))
                raise_timeout = bool(request.get("raise_timeout", False))
                if request.get("historical"):
                    if resolver is None:
                        raise ValueError("historical CAM check requires a captured resolver")
                    result = _check_captured_setup(
                        layout,
                        store,
                        str(request["setup_id"]),
                        resolver=resolver,
                        scratch=scratch,
                        post=post,
                        collision_subsample=subsample,
                        timeout_s=child_timeout,
                        fault=fault,
                        simulate=simulate,
                        raise_timeout=raise_timeout,
                        progress=report,
                    )
                else:
                    result = _check_setup_local(
                        layout,
                        store,
                        str(request["setup_id"]),
                        post=post,
                        collision_subsample=subsample,
                        timeout_s=child_timeout,
                        scratch=scratch,
                        resolver=resolver,
                        fault=fault,
                        simulate=simulate,
                        raise_timeout=raise_timeout,
                        progress=report,
                    )
            else:
                result = _check_program_local(
                    layout,
                    store,
                    cast("Sequence[str] | None", request.get("setup_ids")),
                    post=cast("CamPost", request["post"]),
                    collision_subsample=cast("int | None", request.get("collision_subsample")),
                    timeout_s=float(request["timeout_s"]),
                    scratch=scratch,
                    record=bool(request.get("record", True)),
                    fault=fault,
                    progress=report,
                    census=report_census,
                    prepared=report_prepared,
                    request_id=str(request.get("request_id", "")),
                )
        conn.send(("result", result))
    except CamCheckError as exc:
        conn.send(("cam_error", exc.to_json()))
    except AddressingError as exc:
        conn.send(
            (
                "addressing_error",
                {
                    "message": exc.message,
                    "selector": exc.selector,
                    "candidates": exc.candidates,
                    "reason": exc.reason,
                },
            )
        )
    except BaseException as exc:
        conn.send(("exception", (type(exc).__name__, str(exc))))
    finally:
        conn.close()


def _timeout_status(
    status: ProgramStatus | None,
    setup_id: str,
    timeout_s: float,
    *,
    check_complete: bool = False,
    sim_ops: tuple[Mapping[str, JSONValue], ...] = (),
) -> ProgramStatus:
    cheap: dict[str, JSONValue] = {}
    if status is not None:
        cheap = {
            "coverage": None if status.coverage is None else status.coverage.verdict,
            "round_trip": None if status.round_trip is None else status.round_trip.verdict,
            "moves": sum(int(op.get("moves", 0)) for op in status.operations),
            "feed_sources": [
                {
                    "op": op.get("op"),
                    "sources": cast("Mapping[str, JSONValue]", op.get("feeds", {})).get("sources"),
                }
                for op in status.operations
                if "feeds" in op
            ],
        }
    clean_records: Mapping[str, JSONValue] | None = None
    if status is not None:
        clean_records = dict(status.records)
    if check_complete:
        lost = ("publication", "return_authority")
    elif sim_ops:
        lost = ("removal_boolean", "surface_sampling")
    else:
        lost = ("unfinished_check_phases", "publication", "return_authority")
    refusal = CamSimTimeout(
        f"setup {setup_id}: CAM check did not finish within {timeout_s:g}s and its process "
        f"group was killed (CAM.md §5.8, ceiling {timeout_s:g}s via "
        f"{CAM_SIM_TIMEOUT_ENV}); lost: {', '.join(lost)}",
        setup_id=setup_id,
        timeout_s=timeout_s,
        moves_simulated=sum(int(op.get("moves", 0)) for op in sim_ops),
        ops_simulated=sim_ops,
        lost=lost,
        cheap=cheap,
    ).to_json()
    if status is None:
        return ProgramStatus(
            setup_id=setup_id,
            state="unresolvable",
            refusals=(refusal,),
            reason="cam_sim_timeout",
            detail=str(refusal["message"]),
        )
    return replace(
        status,
        state="unresolvable",
        records=cast("Mapping[str, JSONValue]", clean_records),
        collision=status.collision,
        simulation=status.simulation,
        refusals=(*status.refusals, refusal),
        reason="cam_sim_timeout",
        detail=str(refusal["message"]),
    )


def _run_cam_request(request: dict[str, Any], *, timeout_s: float) -> Any:
    """All public native checks share the detached controller and host authority."""
    from hephaestus.core.native_cam_public import run_request

    return run_request(request, timeout_s=timeout_s)


def _legacy_run_cam_request(request: dict[str, Any], *, timeout_s: float) -> Any:
    # Migration preimage retained; no feature caller routes here.
    from hephaestus.core.executor.bounded_pass import run_bounded_pass

    deadline = time.monotonic() + timeout_s
    request["deadline"] = deadline
    progress: dict[str, ProgramStatus] = {}
    progress_complete: dict[str, bool] = {}
    progress_ops: dict[str, tuple[Mapping[str, JSONValue], ...]] = {}
    census: _CamCensus | None = None
    prepared: tuple[tuple[ProgramStatus, ...], bool] | None = None
    terminal: tuple[str, Any] | None = None

    def receive(kind: str, payload: Any) -> bool:
        nonlocal census, prepared, terminal
        if kind == "census":
            census = cast("_CamCensus", payload)
            return False
        if kind == "progress":
            streamed = cast("_CamProgress", payload)
            status = streamed.status
            progress[status.setup_id] = status
            progress_complete[status.setup_id] = streamed.check_complete
            progress_ops[status.setup_id] = streamed.simulation_ops
            return False
        if kind == "prepared":
            prepared_request_id, candidate = cast(
                "tuple[str, tuple[tuple[ProgramStatus, ...], bool]]", payload
            )
            if prepared_request_id == request.get("request_id"):
                prepared = candidate
            return False
        terminal = (kind, payload)
        return True

    outcome = run_bounded_pass(
        _cam_check_child,
        (request,),
        timeout_s=timeout_s,
        deadline=deadline,
        on_message=receive,
        kill_process_group=True,
    )
    if terminal is not None:
        kind, payload = terminal
        if kind == "cam_error":
            data = cast("Mapping[str, Any]", payload)
            raise CamCheckError(
                str(data["message"]),
                reason=str(data["reason"]),
                data=cast("Mapping[str, JSONValue]", data.get("data", {})),
            )
        if kind == "addressing_error":
            data = cast("Mapping[str, Any]", payload)
            raise AddressingError(
                str(data["message"]),
                selector=str(data["selector"]),
                candidates=tuple(cast("Sequence[str]", data["candidates"])),
                reason=cast("Any", data["reason"]),
            )
        if kind == "exception":
            name, message = cast("tuple[str, str]", payload)
            raise RuntimeError(f"CAM check child raised {name}: {message}")
        return payload

    # A full run whose result acknowledgement was lost after the projection
    # CAS is complete, not failed. Recover only the exact prepared request from
    # immutable completion evidence; no streamed progress or unrelated current
    # projection can authorize this branch.
    if (
        request.get("kind") == "program"
        and request.get("record", True)
        and request.get("setup_ids") is None
        and prepared is not None
    ):
        from hephaestus.core.project_store.layout import load_project, open_store
        from hephaestus.core.project_store.locks import LockManager
        from hephaestus.core.project_store.projections import Projections

        from opstore import sha256_bytes

        with open_store(load_project(Path(str(request["root"])))) as recovery_store:
            projection = (
                Projections(recovery_store, locks=LockManager(recovery_store)).state().program
            )
            if (
                projection is not None
                and projection.request_id == request.get("request_id")
                and not projection.stale
                and prepared[1] is False
                and sha256_bytes(
                    canonical_json([status.to_json() for status in prepared[0]]).encode("utf-8")
                )
                == projection.statuses_blob
            ):
                return prepared

    requested = str(request.get("setup_id", "<all>"))

    def census_unavailable(status: ProgramStatus) -> ProgramStatus:
        refusal: Mapping[str, JSONValue] = {
            "reason": "cam_setup_census_unavailable",
            "message": "CAM setup census was not captured before the request was interrupted",
            "data": {
                "requested_selection": request.get("setup_ids"),
                "complete_active_census": False,
            },
        }
        return replace(status, refusals=(*status.refusals, refusal))

    if outcome.died:

        def died_status(status: ProgramStatus | None, setup_id: str) -> ProgramStatus:
            cheap: dict[str, JSONValue] = {}
            if status is not None:
                cheap = {
                    "coverage": None if status.coverage is None else status.coverage.verdict,
                    "round_trip": (
                        None if status.round_trip is None else status.round_trip.verdict
                    ),
                    "moves": sum(int(cast("int", op.get("moves", 0))) for op in status.operations),
                }
            message = f"CAM check process died (exit code {outcome.exit_code})"
            refusal: Mapping[str, JSONValue] = {
                "reason": "cam_sim_child_died",
                "message": message,
                "data": {
                    "exit_code": outcome.exit_code,
                    "cheap": cheap,
                    "lost": ["terminal_result", "publication", "return_authority"],
                    "progress_is_historical": True,
                    "setup_census": "captured" if census is not None else "unavailable",
                },
            }
            if status is None:
                return ProgramStatus(
                    setup_id=setup_id,
                    state="unresolvable",
                    refusals=(refusal,),
                    reason="cam_sim_child_died",
                    detail=message,
                )
            # Retain every measured field byte-for-byte, but make the lost
            # terminal/publication authority explicit. Streamed progress is
            # historical evidence, never a live successful result.
            return replace(
                status,
                state="unresolvable",
                refusals=(*status.refusals, refusal),
                reason="cam_sim_child_died",
                detail=message,
            )

        if request["kind"] == "setup":
            return died_status(progress.get(requested), requested)
        if census is None:
            return (census_unavailable(died_status(None, requested)),), (
                request.get("setup_ids") is not None
            )
        rows = tuple(died_status(progress.get(setup_id), setup_id) for setup_id in census.setup_ids)
        if not rows:
            rows = (died_status(None, requested),)
        return rows, census.partial

    timed = _timeout_status(
        progress.get(requested),
        requested,
        timeout_s,
        check_complete=progress_complete.get(requested, False),
        sim_ops=progress_ops.get(requested, ()),
    )
    if request.get("raise_timeout"):
        refusal = timed.refusals[-1]
        raise CamSimTimeout(
            str(refusal["message"]),
            setup_id=requested,
            timeout_s=timeout_s,
            moves_simulated=int(cast("int", refusal["moves_simulated"])),
            ops_simulated=tuple(
                cast("Sequence[Mapping[str, JSONValue]]", refusal["ops_simulated"])
            ),
            lost=tuple(cast("Sequence[str]", refusal["lost"])),
            cheap=cast("Mapping[str, JSONValue]", refusal["cheap"]),
        )
    if request["kind"] == "setup":
        return timed
    if census is None:
        return (census_unavailable(timed),), request.get("setup_ids") is not None
    rows = tuple(
        _timeout_status(
            progress.get(setup_id),
            setup_id,
            timeout_s,
            check_complete=progress_complete.get(setup_id, False),
            sim_ops=progress_ops.get(setup_id, ()),
        )
        for setup_id in census.setup_ids
    )
    if not rows:
        rows = (timed,)
    return rows, census.partial


def check_setup(
    layout: ProjectLayout,
    store: OpStore,
    setup_id: str,
    *,
    tools: Any = None,
    materials: Any | None = None,
    post: CamPost = REFERENCE_POST,
    collision_subsample: int | None = None,
    timeout_s: float | None = None,
    scratch: Path | None = None,
    resolver: AnchorResolver | None = None,
    states: Mapping[str, CamLedgerState] | None = None,
    fault: Mapping[str, JSONValue] | None = None,
    simulate: bool = True,
    raise_timeout: bool = False,
) -> ProgramStatus:
    """Run one complete CAM check behind one killable wall-clock boundary."""
    del tools, materials, states
    ceiling = cam_sim_timeout_s() if timeout_s is None else _timeout(timeout_s)
    captured = None
    if isinstance(resolver, _PinnedResolver):
        captured = {
            "input_refs": dict(resolver.input_refs),
            "pinned": dict(resolver.pinned),
        }
    return cast(
        "ProgramStatus",
        _run_cam_request(
            {
                "kind": "setup",
                "root": str(layout.root),
                "setup_id": setup_id,
                "post": post,
                "collision_subsample": collision_subsample,
                "timeout_s": ceiling,
                "scratch": None if scratch is None else str(scratch),
                "captured": captured,
                "fault": dict(fault or {}),
                "simulate": simulate,
                "raise_timeout": raise_timeout,
            },
            timeout_s=ceiling,
        ),
    )


def _check_historical_setup(
    layout: ProjectLayout,
    setup_id: str,
    *,
    resolver: _PinnedResolver,
    timeout_s: float | None,
    scratch: Path,
    raise_timeout: bool,
    fault: Mapping[str, JSONValue] | None = None,
) -> ProgramStatus:
    ceiling = cam_sim_timeout_s() if timeout_s is None else _timeout(timeout_s)
    return cast(
        "ProgramStatus",
        _run_cam_request(
            {
                "kind": "setup",
                "historical": True,
                "root": str(layout.root),
                "setup_id": setup_id,
                "post": REFERENCE_POST,
                "collision_subsample": None,
                "timeout_s": ceiling,
                "scratch": str(scratch),
                "captured": {
                    "input_refs": dict(resolver.input_refs),
                    "pinned": dict(resolver.pinned),
                },
                "fault": dict(fault or {}),
                "simulate": True,
                "raise_timeout": raise_timeout,
            },
            timeout_s=ceiling,
        ),
    )


def check_program(
    layout: ProjectLayout,
    store: OpStore,
    setup_ids: Sequence[str] | None = None,
    *,
    tools: Any = None,
    materials: Any | None = None,
    post: CamPost = REFERENCE_POST,
    collision_subsample: int | None = None,
    timeout_s: float | None = None,
    scratch: Path | None = None,
    record: bool = True,
    fault: Mapping[str, JSONValue] | None = None,
) -> tuple[tuple[ProgramStatus, ...], bool]:
    """Run capture, checking, projection and return authority under one ceiling."""
    del store, tools, materials
    ceiling = cam_sim_timeout_s() if timeout_s is None else _timeout(timeout_s)
    return cast(
        "tuple[tuple[ProgramStatus, ...], bool]",
        _run_cam_request(
            {
                "kind": "program",
                "root": str(layout.root),
                "setup_ids": None if setup_ids is None else list(setup_ids),
                "post": post,
                "collision_subsample": collision_subsample,
                "timeout_s": ceiling,
                "scratch": None if scratch is None else str(scratch),
                "record": record,
                "fault": dict(fault or {}),
                "request_id": uuid.uuid4().hex,
            },
            timeout_s=ceiling,
        ),
    )


# --------------------------------------------------------------------------
# the CHECKS read surface over one frozen snapshot (§9, script_contract §6)


def _capture(
    layout: ProjectLayout, store: OpStore, scratch: Path, *, native_strict: bool = False
) -> tuple[Mapping[str, CamLedgerState], _PinnedResolver, int, RegistrySet]:
    """Capture declarations and build/bundle identities under the writer lock.

    Missing builds stay missing, even if published before their first lazy read.
    Geometry is loaded later from immutable blobs, never from CURRENT.
    """
    from hephaestus.core.project_store.cam_snapshot import capture
    from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager, part_lock

    publisher = Publisher(layout, store)
    locks = LockManager(store)
    with locks.holding(PROJECT_CONFIG_LOCK):
        input_refs, states, registries = capture(layout, store, native_strict=native_strict)
        names = sorted(layout.part_names())
        with locks.holding(*(part_lock(name) for name in names)):
            projection = publisher.projections.state()
            parts: dict[str, Mapping[str, JSONValue]] = {}
            for name in names:
                bundle = publisher.current_bundle(name)
                ref = None if bundle is None else bundle.get("artifact_ref")
                if isinstance(ref, str):
                    parts[name] = {
                        "artifact_ref": ref,
                        "bundle_ref": publisher.bundle_ref_for_artifact(name, ref),
                    }
                else:
                    parts[name] = {}
            input_refs["parts"] = {name: dict(part) for name, part in parts.items()}
    return (
        states,
        _PinnedResolver(
            layout,
            store,
            publisher,
            scratch,
            pinned=parts,
            snapshot_ref="captured CAM run",
            input_refs=input_refs,
            states=states,
            registries=registries,
        ),
        projection.audit_revision,
        registries,
    )


class _PinnedResolver(AnchorResolver):
    """The 8C anchoring path pinned to one frozen project snapshot.

    The ``_SnapshotAnchorResolver`` rule (``motion.py``), restated for CAM:
    inside a project-scope check run every read comes from the SAME frozen
    snapshot the run's sources came from, never CURRENT mid-run. A part
    outside the manifest is ``missing_part``; missing captured bytes are
    ``missing_artifact``. Rebuilds never redirect a frozen read to CURRENT.
    """

    def __init__(
        self,
        layout: ProjectLayout,
        store: OpStore,
        publisher: Publisher,
        scratch: Path,
        *,
        pinned: Mapping[str, Mapping[str, JSONValue]],
        snapshot_ref: str,
        states: Mapping[str, CamLedgerState],
        registries: RegistrySet | None,
        input_refs: Mapping[str, JSONValue] | None = None,
    ) -> None:
        super().__init__(layout, store, publisher, scratch)
        self._pinned = dict(pinned)
        self._snapshot_ref = snapshot_ref
        self.input_refs = dict(input_refs or {})
        self.states = states
        self.registries = registries

    @property
    def pinned(self) -> Mapping[str, Mapping[str, JSONValue]]:
        """Captured part artifact and build-bundle identities."""
        return self._pinned

    def link_inputs(self, owner: str) -> None:
        from hephaestus.core.project_store.cam_snapshot import link
        from hephaestus.core.project_store.store import blob_hash_of_ref

        link(self._store, owner, self.input_refs)
        for part in self._pinned.values():
            for key in ("artifact_ref", "bundle_ref"):
                ref = part.get(key)
                if isinstance(ref, str):
                    self._store.gc.link(owner, blob_hash_of_ref(ref))

    def _load_part(self, part: str) -> PartGeometry:
        entry = self._pinned.get(part)
        if entry is None:
            names = ", ".join(sorted(self._pinned)) or "none"
            raise UnresolvableAnchorError(
                "missing_part",
                f"no part {part!r} in this run's frozen project snapshot "
                f"{self._snapshot_ref} (snapshot parts: {names})",
            )
        import json

        from hephaestus.core.executor.artifact_geometry import load_brep_shape
        from hephaestus.core.executor.published_geometry import part_geometry, published_index
        from hephaestus.core.project_store.cam_snapshot import required_blob
        from hephaestus.core.project_store.store import blob_hash_of_ref
        from hephaestus.core.types import BuildResult

        ref = entry.get("artifact_ref")
        bundle_ref = entry.get("bundle_ref")
        if not isinstance(ref, str) or not isinstance(bundle_ref, str):
            raise UnresolvableAnchorError("no_current_build", f"no captured build for {part!r}")
        try:
            bundle_blob = blob_hash_of_ref(bundle_ref)
            artifact_blob = blob_hash_of_ref(ref)
            bundle = json.loads(required_blob(self._store, bundle_blob))
            result = BuildResult.from_json(bundle["result"])
            if result.artifact_ref != ref:
                raise ValueError("captured bundle does not name captured geometry")
            shape = load_brep_shape(
                required_blob(self._store, artifact_blob), scratch_dir=self._scratch
            )
        except Exception as exc:
            raise UnresolvableAnchorError(
                "missing_artifact", f"captured artifact for {part!r} is unavailable: {exc}"
            ) from exc
        return part_geometry(
            part=part,
            artifact_ref=ref,
            shape=shape,
            index=published_index(bundle, result),
            placements=self._placements(result),
            result=result,
        )


class SnapshotProgramContext:
    """``m.program(setup_id)`` bound to one frozen snapshot (CAM.md §9).

    The project-scope facade's program resolver: evaluates
    :func:`check_setup` against the run's pinned artifact refs, memoized per
    setup id (one run has one program state, so re-asking restates the same
    facts). A :class:`CamSimTimeout` inside a predicate propagates to the
    checks engine, which records that check as **unverifiable** — not a pass
    and not a crash.
    """

    def __init__(
        self,
        layout: ProjectLayout,
        store: OpStore,
        *,
        snapshot_ref: str,
        scratch: Path,
        tools: Any,
        materials: Any | None = None,
        timeout_s: float | None = None,
        fault: Mapping[str, JSONValue] | None = None,
    ) -> None:
        import json

        from hephaestus.core.project_store.store import blob_hash_of_ref

        self.snapshot_ref = snapshot_ref
        self._layout = layout
        self._store = store
        self._scratch = scratch
        self._tools = tools
        self._materials = materials
        self._timeout_s = timeout_s
        self._fault = fault
        manifest = json.loads(store.blobs.get(blob_hash_of_ref(snapshot_ref)).decode("utf-8"))
        parts = cast("Mapping[str, Mapping[str, JSONValue]]", manifest.get("parts", {}))
        from hephaestus.core.project_store.cam_snapshot import restore

        self._input_refs = manifest.get("cam_inputs")
        self._states: Mapping[str, CamLedgerState] = {}
        registries = None
        if isinstance(self._input_refs, dict):
            try:
                self._states, registries = restore(layout, store, self._input_refs)
                self._tools, self._materials = registries.tools, registries.materials
            except Exception:
                # A missing/corrupted captured dependency cannot be repaired
                # with today's bytes. Expose the existing typed refusal, not
                # a raw filesystem/parser exception from historical reads.
                self._input_refs = None
        self._resolver = _PinnedResolver(
            layout,
            store,
            Publisher(layout, store),
            scratch,
            pinned=parts,
            snapshot_ref=snapshot_ref,
            input_refs=self._input_refs,
            states=self._states,
            registries=registries,
        )
        self._results: dict[str, Mapping[str, JSONValue]] = {}

    def program(self, setup_id: str) -> Mapping[str, JSONValue]:
        if not isinstance(self._input_refs, dict):
            return ProgramStatus(
                setup_id=setup_id,
                state="unresolvable",
                reason="incomplete_cam_snapshot",
                detail="historical snapshot has no captured CAM declarations/config/registries",
            ).to_json()
        result = self._results.get(setup_id)
        if result is None:
            result = _check_historical_setup(
                self._layout,
                setup_id,
                scratch=self._scratch,
                resolver=self._resolver,
                timeout_s=self._timeout_s,
                raise_timeout=True,
                fault=self._fault,
            ).to_json()
            self._results[setup_id] = result
        return result
