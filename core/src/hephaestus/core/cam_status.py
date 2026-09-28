"""Fail-closed CAM result policy shared by the engine and termination review.

CAM.md §5.9/§9: success requires every check, not merely absence of a crash
finding. This module reads evidence only; it performs no geometry or I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from opstore.types import JSONValue

PROGRAM_SUCCESS = {
    "coverage": "covered",
    "round_trip": "round_trip_identical",
    "simulation": "matches_at_samples",
    "collision": "no_collision_at_samples_in_declared_scene",
}


def program_blockers(program: Mapping[str, JSONValue]) -> tuple[tuple[str, str], ...]:
    """Return stable finding ids and reasons; missing/unknown evidence blocks."""
    setup = str(program.get("setup") or "*setup*")
    out: list[tuple[str, str]] = []
    if program.get("stale"):
        out.append((f"{setup}:stale", "captured program inputs have changed"))
    if program.get("state") != "checked":
        out.append(
            (setup, f"could NOT be checked: {program.get('reason') or program.get('state')}")
        )
    for section, success in PROGRAM_SUCCESS.items():
        raw = program.get(section)
        block: Mapping[str, JSONValue] = (
            cast("Mapping[str, JSONValue]", raw) if isinstance(raw, dict) else {}
        )
        verdict = block.get("verdict")
        if verdict != success:
            out.append(
                (f"{setup}:{section}", f"{section} verdict {verdict!r}; expected {success!r}")
            )
    refusals = program.get("refusals")
    if refusals != []:
        out.append((f"{setup}:refusals", "unresolved refusals or missing refusal evidence"))
    findings = program.get("findings")
    if not isinstance(findings, list):
        out.append((f"{setup}:findings", "missing finding evidence"))
    else:
        for raw in cast("list[JSONValue]", findings):
            if not isinstance(raw, dict):
                out.append((f"{setup}:findings", "malformed finding evidence"))
                continue
            finding = cast("Mapping[str, JSONValue]", raw)
            severity = finding.get("severity")
            if severity in ("crash_risk", "part_risk"):
                out.append(
                    (
                        str(finding.get("id") or f"{setup}:finding"),
                        f"{severity} finding {finding.get('reason')!r}",
                    )
                )
            elif severity != "advisory":
                out.append((f"{setup}:findings", "unknown finding severity"))
    return tuple(out)
