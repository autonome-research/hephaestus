# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Deterministic rack-scenario renderer (fixture tooling, not a model).

Reads ``envelopes.json`` — SYNTHETIC placeholder envelopes with explicit
non-vendor provenance — and renders:

* the rack part scripts (``rack_frame``, one per component, and the
  ``service_corridor`` keepout volume), all axis-aligned boxes so every
  clearance the scenario asserts is exact arithmetic; and
* the assembly constraint entries to declare through
  :class:`~hephaestus.core.project_store.constraints.ConstraintSet` (the same
  engine path the ``declare_constraint`` tool writes through).

The scenario test re-derives every expected residual from ``envelopes.json``
itself; it never trusts this module's arithmetic. Thermal, structural,
airflow and vendor-compliance claims are out of scope by declaration in the
envelope file, and any constraint kind outside the engine's closed vocabulary
(e.g. a fabricated ``thermal_load``) is refused by the engine itself.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Final

__all__ = ["ENVELOPES", "constraint_entries", "main", "render_scripts"]

ENVELOPES: Final[Path] = Path(__file__).with_name("envelopes.json")

_PROVENANCE: Final[dict[str, Any]] = {
    "assumed": True,
    "reason": "synthetic fixture placeholder envelopes (see envelopes.json "
    "provenance; no vendor data traced)",
}


def _box(name: str, lo: list[float], hi: list[float], tag_front: bool) -> str:
    size = [hi[k] - lo[k] for k in range(3)]
    centre = [(hi[k] + lo[k]) / 2.0 for k in range(3)]
    lines = [
        f"body = Pos({centre[0]!r}, {centre[1]!r}, {centre[2]!r}) * "
        f"Box({size[0]!r}, {size[1]!r}, {size[2]!r})",
    ]
    if tag_front:
        lines += [
            "fronts = [f for f in body.faces().filter_by(Axis.Y) "
            f"if abs(f.center().Y - {lo[1]!r}) < 1e-6]",
            'tag(fronts[0], "front_face")',
        ]
    lines.append("part.geometry = body")
    return "\n".join(lines) + "\n"


def render_scripts(spec: dict[str, Any]) -> dict[str, str]:
    """``{relative path: script}`` for the whole rack scene."""
    frame = spec["frame"]
    ox, oy, oz = frame["outer_mm"]
    panel = frame["panel_mm"]
    shelf = frame["shelf_mm"]
    header = (
        "# Rendered from tests/fixtures/synthetic_scenarios/rack/envelopes.json\n"
        "# (synthetic placeholder envelopes, NOT vendor data) by render_rack.py.\n"
    )
    scripts: dict[str, str] = {}
    # Frame: two side panels plus the bottom shelf; the front is open.
    scripts["parts/rack_frame.py"] = header + (
        f"left = Pos({panel / 2!r}, {oy / 2!r}, {oz / 2!r}) * Box({panel!r}, {oy!r}, {oz!r})\n"
        f"right = Pos({ox - panel / 2!r}, {oy / 2!r}, {oz / 2!r}) * "
        f"Box({panel!r}, {oy!r}, {oz!r})\n"
        f"shelf = Pos({ox / 2!r}, {oy / 2!r}, {shelf / 2!r}) * Box({ox!r}, {oy!r}, {shelf!r})\n"
        "part.geometry = left + right + shelf\n"
    )
    for name, component in spec["components"].items():
        lo = list(component["origin_mm"])
        size = list(component["envelope_mm"])
        hi = [lo[k] + size[k] for k in range(3)]
        scripts[f"parts/{name}.py"] = header + _box(
            name, lo, hi, tag_front=component.get("connector_face") == "front_face"
        )
    corridor = spec["service_corridor"]
    scripts["parts/service_corridor.py"] = header + _box(
        "service_corridor",
        [corridor["x_mm"][0], corridor["y_mm"][0], corridor["z_mm"][0]],
        [corridor["x_mm"][1], corridor["y_mm"][1], corridor["z_mm"][1]],
        tag_front=False,
    )
    datum = spec["front_datum"]
    datum_lo = [datum["x_mm"][0], datum["y_mm"][0], datum["z_mm"][0]]
    datum_hi = [datum["x_mm"][1], datum["y_mm"][1], datum["z_mm"][1]]
    datum_c = [(datum_lo[k] + datum_hi[k]) / 2.0 for k in range(3)]
    datum_size = [datum_hi[k] - datum_lo[k] for k in range(3)]
    scripts["parts/front_datum.py"] = header + (
        "# Reference plate, NOT a physical part: its rear face is the rack front\n"
        "# plane y=0, the datum connector setback is measured against.\n"
        f"plate = Pos({datum_c[0]!r}, {datum_c[1]!r}, {datum_c[2]!r}) * "
        f"Box({datum_size[0]!r}, {datum_size[1]!r}, {datum_size[2]!r})\n"
        "rears = [f for f in plate.faces().filter_by(Axis.Y) "
        f"if abs(f.center().Y - {datum_hi[1]!r}) < 1e-6]\n"
        'tag(rears[0], "front_plane")\n'
        "part.geometry = plate\n"
    )
    return scripts


def constraint_entries(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """The assembly constraints the scenario declares (engine vocabulary only)."""
    req = spec["requirements"]
    components = sorted(spec["components"])
    entries: list[dict[str, Any]] = [
        {
            "id": "c-node-vertical-gap",
            "kind": "clearance_min",
            "a": "node_a",
            "b": "node_b",
            "value_mm": req["node_vertical_gap_min_mm"],
            "provenance": dict(_PROVENANCE),
            "note": "stacked-node air/service gap (synthetic requirement)",
        },
        {
            "id": "c-cable-side-gap",
            "kind": "clearance_min",
            "a": "node_a",
            "b": "psu",
            "value_mm": req["cable_side_gap_min_mm"],
            "provenance": dict(_PROVENANCE),
            "note": "side channel between node and PSU envelopes for cabling",
        },
    ]
    for name in components:
        entries.append(
            {
                "id": f"c-{name.replace('_', '-')}-connector-setback",
                "kind": "distance",
                "a": f"{name}:front_face",
                "b": "front_datum:front_plane",
                "value_mm": req["connector_setback_mm"],
                "tol_mm": req["connector_setback_tol_mm"],
                "provenance": dict(_PROVENANCE),
                "note": f"{name} connector faces sit at the declared setback "
                "behind the rack front plane (service reach)",
            }
        )
    for name in components:
        entries.append(
            {
                "id": f"c-{name.replace('_', '-')}-frame-clear",
                "kind": "no_interference",
                "a": name,
                "b": "rack_frame",
                "provenance": dict(_PROVENANCE),
                "note": f"{name} envelope does not foul the frame",
            }
        )
        # Distance-to-shape floors at zero on overlap: a zero-minimum
        # clearance alone cannot prove a kept-empty volume. Require BOTH
        # positive separation and no shared volume (the latter catches an
        # obstruction even when clearance_min reports measured=0).
        entries.append(
            {
                "id": f"c-corridor-no-interference-{name.replace('_', '-')}",
                "kind": "no_interference",
                "a": "service_corridor",
                "b": name,
                "provenance": dict(_PROVENANCE),
                "note": "synthetic kept-empty connector approach volume",
            }
        )
        entries.append(
            {
                "id": f"c-corridor-keeps-{name.replace('_', '-')}",
                "kind": "clearance_min",
                "a": "service_corridor",
                "b": name,
                "value_mm": req["corridor_clearance_min_mm"],
                "provenance": dict(_PROVENANCE),
                "note": "service corridor in front of connector faces stays empty",
            }
        )
    return entries


def main(argv: list[str] | None = None) -> int:
    """``render_rack.py PROJECT_ROOT`` — write scripts and declare constraints."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_root", type=Path)
    args = parser.parse_args(argv)
    from hephaestus.core.project_store.constraints import ConstraintSet
    from hephaestus.core.project_store.layout import load_project, open_store

    spec = json.loads(ENVELOPES.read_text(encoding="utf-8"))
    scripts = render_scripts(spec)
    for relative, content in scripts.items():
        path = args.project_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"wrote {relative}")
    layout = load_project(args.project_root)
    store = open_store(layout)
    try:
        constraints = ConstraintSet(layout, store)
        for entry in constraint_entries(spec):
            constraints.declare(entry)
            print(f"declared {entry['id']} ({entry['kind']})")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
