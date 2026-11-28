# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Deterministic handle/latch author for the synthetic scenario fixture.

This is **fixture tooling, not a model**. It does one narrow, fully
deterministic job for the integration scenario:

1. Read a registered blueprint reference through the same stored text the
   ``read_reference`` tool serves (:class:`ReferenceRegistry` pages — the
   extraction happened at ``heph reference add`` time, ``INGEST.md`` §2).
2. Parse the blueprint's markdown dimension table.
3. If any compatibility-critical dimension is absent, REFUSE by naming the
   missing keys (:class:`MissingDimensionsError`) and write nothing — a
   needs-information outcome, never an invented fit.
4. Otherwise render the part scripts and the cross-part check module with the
   dimensions inlined as literals, each file stamped with the blueprint's
   content hash so the provenance chain is inspectable.

The geometry is analytic by design (boxes and one cylinder), so the scenario
test can carry an independent oracle: every volume, clearance and engagement
the checks assert is re-derived from the blueprint table in the test module
without importing this tool's arithmetic.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Final

__all__ = [
    "BLUEPRINT_NAME",
    "REQUIRED_DIMENSIONS",
    "MissingDimensionsError",
    "author",
    "main",
    "parse_dimension_table",
]

#: Reference name the scenario registers the blueprint under.
BLUEPRINT_NAME: Final[str] = "handle-blueprint"

#: Every dimension a compatible handle+latch needs. The under-specified
#: blueprint variant omits ``latch_socket_diameter``/``latch_socket_depth``,
#: which is exactly the refusal lane.
REQUIRED_DIMENSIONS: Final[tuple[str, ...]] = (
    "spindle_section",
    "spindle_length",
    "spindle_protrude",
    "hub_bore",
    "hub_size",
    "hub_height",
    "lever_length",
    "lever_width",
    "lever_height",
    "latch_offset_x",
    "latch_pin_diameter",
    "latch_pin_reach",
    "latch_pin_embed",
    "socket_standoff",
    "socket_block",
    "socket_height",
    "latch_socket_diameter",
    "latch_socket_depth",
)


class MissingDimensionsError(Exception):
    """The blueprint does not dimension a compatible handle; nothing is written."""

    def __init__(self, missing: list[str]) -> None:
        self.missing = tuple(missing)
        super().__init__(
            "blueprint is under-specified; missing dimensions: "
            + ", ".join(missing)
            + " — needs information, not an assumed fit"
        )


def parse_dimension_table(text: str) -> dict[str, float]:
    """``{key: value_mm}`` from the blueprint's markdown table.

    Rows are ``| key | value | meaning |``; the header and separator rows are
    skipped. A malformed value cell is a parse error, not a skipped row —
    silently dropping a declared dimension would be the same class of
    fabrication as inventing a missing one.
    """
    dimensions: dict[str, float] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 2 or cells[0] in ("key", "") or set(cells[0]) <= {"-", ":"}:
            continue
        key, raw = cells[0], cells[1]
        try:
            dimensions[key] = float(raw)
        except ValueError as exc:
            raise ValueError(f"dimension row {key!r} has a non-numeric value cell {raw!r}") from exc
    return dimensions


_HEADER = (
    "# Authored deterministically from reference {name!r} (sha256 {digest}).\n"
    "# Dimensions are blueprint measurements inlined by the scenario fixture\n"
    "# author tool; this file is not model output.\n"
)

_SPINDLE = (
    "spindle = Pos(0.0, 0.0, {spindle_cz!r}) * Box({section!r}, {section!r}, {length!r})\n"
    "part.geometry = spindle\n"
    'part.description = "square spindle bar, {section!r} mm section"\n'
)

_HANDLE = (
    "hub = Pos(0.0, 0.0, {hub_cz!r}) * Box({hub_size!r}, {hub_size!r}, "
    "{hub_height!r})\n"
    "bore = Pos(0.0, 0.0, {hub_cz!r}) * Box({hub_bore!r}, {hub_bore!r}, {hub_height!r})\n"
    "lever = Pos({lever_cx!r}, 0.0, {hub_cz!r}) * Box("
    "{lever_length!r}, {lever_width!r}, {lever_height!r})\n"
    "pin = Pos({pin_x!r}, 0.0, {pin_cz!r}) * Cylinder("
    "radius={pin_r!r}, height={pin_h!r})\n"
    "handle = (hub - bore) + lever + pin\n"
    "tips = [f for f in handle.faces().filter_by(Axis.Z) "
    "if abs(f.center().Z - {pin_tip_z!r}) < 1e-6]\n"
    'tag(tips[0], "latch_pin_tip")\n'
    "part.geometry = handle\n"
    'part.description = "replacement handle: hub, lever, latch pin (synthetic)"\n'
    "CHECKS = {{\n"
    '    "envelope_within_blueprint": lambda m: m.bbox("part") '
    "<= ({bbox_x!r}, {bbox_y!r}, {bbox_z!r}),\n"
    '    "manifold": lambda m: m.sealed("part"),\n'
    "}}\n"
)

_SOCKET = (
    "block = Pos({pin_x!r}, 0.0, {block_cz!r}) * Box("
    "{socket_block!r}, {socket_block!r}, {socket_height!r})\n"
    "bore = Pos({pin_x!r}, 0.0, {bore_cz!r}) * Cylinder("
    "radius={socket_r!r}, height={socket_depth!r})\n"
    "socket = block - bore\n"
    "floors = [f for f in socket.faces().filter_by(Axis.Z) "
    "if abs(f.center().Z - {floor_z!r}) < 1e-6]\n"
    'tag(floors[0], "latch_socket_floor")\n'
    "part.geometry = socket\n"
    'part.description = "fixed latch socket block (synthetic)"\n'
)

_CHECKS = (
    "# Cross-part fit checks for the synthetic handle/latch assembly. Every\n"
    "# threshold is blueprint arithmetic, restated in the scenario test's\n"
    "# independent oracle.\n"
    "CHECKS = {{\n"
    '    "spindle_hub_radial_clearance": lambda m: m.clearance("spindle/part", "handle/part")'
    " == approx({spindle_clearance!r}, abs=1e-6),\n"
    '    "pin_socket_radial_clearance": lambda m: m.clearance("handle/part", "latch_socket/part")'
    " == approx({pin_clearance!r}, abs=1e-6),\n"
    '    "pin_tip_clearance": lambda m: m.distance('
    '"handle/latch_pin_tip", "latch_socket/latch_socket_floor")'
    " == approx({tip_clearance!r}, abs=1e-6),\n"
    '    "spindle_does_not_foul_handle": lambda m: m.interference('
    '"spindle/part", "handle/part") == approx(0.0, abs=1e-9),\n'
    '    "handle_does_not_foul_socket": lambda m: m.interference('
    '"handle/part", "latch_socket/part") == approx(0.0, abs=1e-9),\n'
    '    "spindle_does_not_foul_socket": lambda m: m.interference('
    '"spindle/part", "latch_socket/part") == approx(0.0, abs=1e-9),\n'
    "}}\n"
)


def render_scripts(dims: dict[str, float], *, name: str, digest: str) -> dict[str, str]:
    """The four project files for a fully dimensioned blueprint.

    Derived placements (all analytic, all in mm):

    * hub occupies z in [0, ``hub_height``], centred on the axis;
    * lever starts at the bore wall (x = ``hub_bore/2``) so it can never
      refill the bore void, and embeds ``hub_size/2 - hub_bore/2`` into the
      hub material; the bbox x extent is ``hub_bore/2 + lever_length +
      hub_size/2``;
    * pin spans z in [-``latch_pin_reach``, ``latch_pin_embed``];
    * spindle spans z in [-``spindle_protrude``,
      ``spindle_length - spindle_protrude``];
    * socket top face at z = -``socket_standoff``; bore floor at
      -(``socket_standoff`` + ``latch_socket_depth``).
    """
    missing = [key for key in REQUIRED_DIMENSIONS if key not in dims]
    if missing:
        raise MissingDimensionsError(missing)
    hub_half = dims["hub_size"] / 2.0
    hub_cz = dims["hub_height"] / 2.0
    pin_h = dims["latch_pin_reach"] + dims["latch_pin_embed"]
    pin_cz = (dims["latch_pin_embed"] - dims["latch_pin_reach"]) / 2.0
    socket_top = -dims["socket_standoff"]
    header = _HEADER.format(name=name, digest=digest)
    return {
        "parts/spindle.py": header
        + _SPINDLE.format(
            section=dims["spindle_section"],
            length=dims["spindle_length"],
            spindle_cz=dims["spindle_length"] / 2.0 - dims["spindle_protrude"],
        ),
        "parts/handle.py": header
        + _HANDLE.format(
            hub_size=dims["hub_size"],
            hub_height=dims["hub_height"],
            hub_cz=hub_cz,
            hub_bore=dims["hub_bore"],
            lever_length=dims["lever_length"],
            lever_width=dims["lever_width"],
            lever_height=dims["lever_height"],
            lever_cx=dims["hub_bore"] / 2.0 + dims["lever_length"] / 2.0,
            pin_x=dims["latch_offset_x"],
            pin_r=dims["latch_pin_diameter"] / 2.0,
            pin_h=pin_h,
            pin_cz=pin_cz,
            pin_tip_z=-dims["latch_pin_reach"],
            bbox_x=dims["hub_bore"] / 2.0 + dims["lever_length"] + hub_half + 1e-6,
            bbox_y=dims["hub_size"] + 1e-6,
            bbox_z=dims["latch_pin_reach"] + dims["hub_height"] + 1e-6,
        ),
        "parts/latch_socket.py": header
        + _SOCKET.format(
            pin_x=dims["latch_offset_x"],
            socket_block=dims["socket_block"],
            socket_height=dims["socket_height"],
            block_cz=socket_top - dims["socket_height"] / 2.0,
            socket_r=dims["latch_socket_diameter"] / 2.0,
            socket_depth=dims["latch_socket_depth"],
            bore_cz=socket_top - dims["latch_socket_depth"] / 2.0,
            floor_z=socket_top - dims["latch_socket_depth"],
        ),
        "checks/handle_fit.py": header
        + _CHECKS.format(
            spindle_clearance=(dims["hub_bore"] - dims["spindle_section"]) / 2.0,
            pin_clearance=(dims["latch_socket_diameter"] - dims["latch_pin_diameter"]) / 2.0,
            tip_clearance=dims["socket_standoff"]
            + dims["latch_socket_depth"]
            - dims["latch_pin_reach"],
        ),
    }


def author(project_root: Path, *, reference_name: str = BLUEPRINT_NAME) -> dict[str, str]:
    """Read the registered blueprint and write the scenario's project files.

    The read goes through :class:`ReferenceRegistry` — the stored,
    content-addressed extraction the ``read_reference`` tool pages — never
    through a private file side-channel, so what this tool interprets is
    byte-identical to what the model surface would have served.
    """
    from hephaestus.core.project_store.layout import load_project, open_store
    from hephaestus.core.project_store.references import ReferenceRegistry

    layout = load_project(project_root)
    store = open_store(layout)
    try:
        registry = ReferenceRegistry(layout, store)
        entry = registry.get(reference_name)
        pages = registry.pages(entry)
    finally:
        store.close()
    text = "\n".join(pages)
    dims = parse_dimension_table(text)
    scripts = render_scripts(dims, name=entry.name, digest=entry.sha256)
    for relative, content in scripts.items():
        path = project_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return scripts


def main(argv: list[str] | None = None) -> int:
    """CLI form: ``author_handle.py PROJECT_ROOT [REFERENCE_NAME]``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_root", type=Path)
    parser.add_argument("reference_name", nargs="?", default=BLUEPRINT_NAME)
    args = parser.parse_args(argv)
    try:
        scripts = author(args.project_root, reference_name=args.reference_name)
    except MissingDimensionsError as exc:
        print(f"missing_dimensions: {', '.join(exc.missing)}", file=sys.stderr)
        print("refused: the blueprint does not dimension a compatible handle", file=sys.stderr)
        return 1
    for relative in sorted(scripts):
        print(f"wrote {relative}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
