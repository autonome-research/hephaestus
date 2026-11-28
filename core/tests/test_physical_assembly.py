"""Physical instance graph: authoring, CAS snapshot, and live-input invalidation."""

from __future__ import annotations

import json

import pytest
from _assembly_project import build_part, make_assembly_project
from hephaestus.core.errors import ValidationError
from hephaestus.core.physical_assembly import PhysicalAssembly
from hephaestus.core.project_store.constraints import ConstraintSet
from hephaestus.core.project_store.layout import open_store
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.references import ReferenceRegistry

IDENTITY = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]


def test_roles_census_not_cad_features() -> None:
    spec = {
        "instances": [
            {
                "id": "node-1",
                "definition": "node",
                "role": "physical",
                "component_class": "compute_node",
            },
            {
                "id": "node-2",
                "definition": "node",
                "role": "physical",
                "component_class": "compute_node",
            },
            {
                "id": "frame-1",
                "definition": "fused_frame",
                "role": "physical",
                "component_class": "frame",
            },
            {
                "id": "datum-1",
                "definition": "datum",
                "role": "reference",
                "component_class": "datum",
            },
        ]
    }
    rows = PhysicalAssembly.bom(spec)
    assert {r["definition"]: r["quantity"] for r in rows} == {"node": 2, "fused_frame": 1}
    assert all(r["material"] is None and r["vendor"] is None for r in rows)


@pytest.mark.parametrize(
    "bad",
    [
        [[2, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]],
        [[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]],
        [[1, 0, 0, float("nan")], [0, 1, 0, 0], [0, 0, 1, 0]],
    ],
)
def test_only_right_handed_rigid_mm_placements(bad) -> None:
    with pytest.raises(ValidationError):
        PhysicalAssembly.transform({"transform": bad})


def test_snapshot_frozen_and_reference_script_placement_census_stale(tmp_path, monkeypatch) -> None:
    layout = make_assembly_project(tmp_path / "project")
    store = open_store(layout)
    try:
        source = tmp_path / "synthetic.txt"
        source.write_text("synthetic reference, mm; not vendor data")
        entry = ReferenceRegistry(layout, store).add_file(source, name="synthetic")
        for name in ("base", "pin"):
            path = layout.part_path(name)
            path.write_text(f"# assembly_reference_sha256: {entry.sha256}\n" + path.read_text())
        publisher = Publisher(layout, store)
        for name in ("base", "pin"):
            build_part(publisher, layout, name)
        ConstraintSet(layout, store).declare(
            {
                "id": "c",
                "kind": "no_interference",
                "a": "base",
                "b": "pin",
                "provenance": {"assumed": True, "reason": "synthetic noninterference"},
            }
        )
        spec = {
            "rack_id": "synthetic",
            "units": "mm",
            "provenance": "test-only synthetic",
            "references": {"synthetic": entry.sha256},
            "sources": {"base": "synthetic", "pin": "synthetic"},
            "instances": [
                {
                    "id": name,
                    "definition": name,
                    "role": "physical",
                    "component_class": name,
                    "transform": IDENTITY,
                }
                for name in ("base", "pin")
            ],
        }
        rack = PhysicalAssembly(layout, store)
        rack.path.write_text(json.dumps(spec))
        captured = rack.capture()
        assert not captured["stale"]
        assert len(captured["snapshot"]["bom"]) == 2
        old_ref = captured["artifact_ref"]
        # An authored transform alone changes status: same published part refs.
        spec["instances"][1]["transform"] = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 1]]
        rack.path.write_text(json.dumps(spec))
        assert rack.current()["stale"]
        rack.path.write_text(json.dumps({**spec, "instances": spec["instances"][:1]}))
        assert rack.current()["stale"]
        rack.path.write_text(json.dumps(spec))
        # Simulate a filesystem edit after input capture but before publication.
        original_inputs = rack.inputs
        calls = 0
        pin_path = layout.part_path("pin")
        pin_bytes = pin_path.read_bytes()

        def raced(candidate):
            nonlocal calls
            calls += 1
            if calls == 2:
                pin_path.write_bytes(pin_bytes + b"\n# late source edit\n")
            return original_inputs(candidate)

        monkeypatch.setattr(rack, "inputs", raced)
        with pytest.raises(ValidationError):
            rack.capture()
        assert rack.current()["artifact_ref"] == old_ref
        monkeypatch.setattr(rack, "inputs", original_inputs)
        pin_path.write_bytes(pin_bytes)
        reference_copy = layout.references_dir / "synthetic"
        reference_copy.write_bytes(reference_copy.read_bytes() + b" edited")
        assert rack.current()["stale"]
        with pytest.raises(ValidationError):
            rack.capture()
        reference_copy.write_bytes(source.read_bytes())
        layout.part_path("pin").write_text(
            layout.part_path("pin").read_text() + "\n# same geometry\n"
        )
        assert rack.current()["stale"]
        with pytest.raises(ValidationError):
            rack.capture()
        assert store.blobs.has(old_ref.split("artifact:physical-assembly:", 1)[1])
    finally:
        store.close()
