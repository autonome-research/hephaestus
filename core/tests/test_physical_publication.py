"""Publication linearization and actual STEP identity regressions."""

from __future__ import annotations

import json
import re

import pytest
from _assembly_project import build_part, make_assembly_project
from hephaestus.agent_bridge.cad_ops import CadOps
from hephaestus.core.executor.sandbox.unsafe import UnsafeLocalBackend
from hephaestus.core.physical_assembly import PhysicalAssembly
from hephaestus.core.project_store.constraints import ConstraintSet
from hephaestus.core.project_store.layout import open_store
from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.references import ReferenceRegistry
from physical_publication_probe import NormalWriter, schedules

from opstore import canonical_json


@pytest.fixture
def assembly(tmp_path):
    layout = make_assembly_project(tmp_path / "project")
    layout.globals_path.write_text("# synthetic publication fixture globals\n")
    store = open_store(layout)
    try:
        source = tmp_path / "reference.txt"
        source.write_text("synthetic reference mm")
        entry = ReferenceRegistry(layout, store).add_file(source, name="synthetic")
        for name in ("base", "pin"):
            path = layout.part_path(name)
            path.write_text(f"# assembly_reference_sha256: {entry.sha256}\n" + path.read_text())
            build_part(Publisher(layout, store), layout, name)
        ConstraintSet(layout, store).declare(
            {
                "id": "clear",
                "kind": "no_interference",
                "a": "base",
                "b": "pin",
                "provenance": {"assumed": True, "reason": "synthetic"},
            }
        )
        spec = {
            "rack_id": "publication-fixture",
            "units": "mm",
            "provenance": "synthetic",
            "references": {"synthetic": entry.sha256},
            "sources": {name: "synthetic" for name in ("base", "pin")},
            "instances": [
                {
                    "id": name + "-1",
                    "definition": name,
                    "role": "physical",
                    "component_class": name,
                    "transform": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]],
                }
                for name in ("base", "pin")
            ],
        }
        rack = PhysicalAssembly(layout, store)
        rack.write_spec(json.dumps(spec).encode())
        rack.capture()
        yield layout, store, CadOps(layout, store, backend=UnsafeLocalBackend())
    finally:
        store.close()


def test_late_capture_and_commit_serialized_schedules(assembly, tmp_path, monkeypatch):
    layout, store, cad = assembly
    result = schedules(layout, store, cad, tmp_path, monkeypatch)
    assert result["capture_commit_writer"]["blocked"]
    assert result["export_commit_writer"]["blocked"]


@pytest.mark.parametrize(
    "family", ["source", "reference", "params", "globals", "constraint", "failed-build"]
)
def test_normal_input_writers_share_boundary(assembly, tmp_path, family):
    layout, store, _ = assembly
    child = None
    try:
        with LockManager(store).holding(PROJECT_CONFIG_LOCK):
            child = NormalWriter(layout.root, tmp_path / family, family)
            child.blocked()
        assert child.finish() == {"exit_code": 0, "blocked": True}
        assert PhysicalAssembly(layout, store).current()["stale"]
    finally:
        if child:
            child.close()


def test_step_instance_labels_repeated_definition_and_reference_exclusion(assembly, tmp_path):
    from build123d import Axis, import_step

    layout, store, cad = assembly
    rack = PhysicalAssembly(layout, store)
    snapshot = rack.current()["snapshot"]
    # Export-level repeated definition regression. Definition-addressed checks
    # deliberately still refuse ambiguous repeated placements at capture.
    second = dict(
        snapshot["instances"][1],
        id="pin-2",
        transform=[[1, 0, 0, 41], [0, 0, -1, -23], [0, 1, 0, 17]],
    )
    reference = dict(second, id="reference-only", role="reference")
    snapshot["instances"] += [second, reference]
    snapshot["bom"] = rack.bom(snapshot)
    blob = store.blobs.put(canonical_json(snapshot).encode())
    ref = "artifact:physical-assembly:" + blob
    result = cad.export_physical_assembly(artifact_ref=ref, target="labels", op_id="labels")
    assert result["historical"]
    step = layout.exports_dir / "labels.step"
    names = re.findall(r"PRODUCT\('([^']*)'", step.read_text())
    for label in ("base-1/base/solid_1", "pin-1/pin/solid_1", "pin-2/pin/solid_1"):
        assert label in names
    assert not any("reference-only" in label for label in names)
    reopened = import_step(step)
    assert len(reopened.solids()) == 3
    assert {child.label for child in reopened.children} == set(names) - {snapshot["rack_id"]}
    by_label = {child.label: child for child in reopened.children}
    original = by_label["pin-1/pin/solid_1"]
    expected = original.rotate(Axis.X, 90).translate((41, -23, 17))
    actual = by_label["pin-2/pin/solid_1"]
    assert actual.volume == pytest.approx(expected.volume)
    assert tuple(actual.bounding_box().min) == pytest.approx(tuple(expected.bounding_box().min))
    assert tuple(actual.bounding_box().max) == pytest.approx(tuple(expected.bounding_box().max))
    for vertex in expected.vertices():
        assert actual.distance_to(vertex) < 1e-6
    import struct

    data = (layout.exports_dir / "labels.glb").read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    gltf = json.loads(data[20 : 20 + length])
    assert {mesh["name"] for mesh in gltf["meshes"]} == set(by_label)
    bom = json.loads((layout.exports_dir / "labels.bom.json").read_bytes())
    assert {r["definition"]: r["quantity"] for r in bom["rows"]} == {"base": 1, "pin": 2}
