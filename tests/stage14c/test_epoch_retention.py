"""CAM snapshots/results retain all consumed immutable input bundles and epochs."""

import shutil
from typing import Any

import pytest
from _g14c import REGISTRIES, declare_drill_setup
from hephaestus.agent_bridge.cad_ops import CadOps
from hephaestus.core.cam_check import check_program, projected_statuses
from hephaestus.core.executor.sandbox.unsafe import UnsafeLocalBackend
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.store import blob_hash_of_ref
from hephaestus.core.registry import RegistryIntegrityError, merkle_digest
from hephaestus.core.registry._pins import RegistryPin, read_pins, write_pins


def test_registry_edit_invalidates_projection_and_reused_bridge_authority(bench_copy: Any) -> None:
    layout, store = bench_copy
    local = layout.root / "local-tools"
    shutil.copytree(REGISTRIES / "tools", local)
    pins = read_pins(layout.root)
    pins["tools"] = RegistryPin("tools", "local-tools", merkle_digest(local))
    write_pins(layout.root, pins)
    declare_drill_setup(CamState(layout, store))
    cad = CadOps(layout, store, backend=UnsafeLocalBackend())
    cad.registries()  # prime old advisory indexes
    cad.check_program()
    path = next(local.rglob("*.json"))
    path.write_text(path.read_text() + "\n")
    assert "registry:tools" in projected_statuses(store)[0]["stale"]
    with pytest.raises(RegistryIntegrityError):
        cad.check_program()
    pins["tools"] = RegistryPin("tools", "local-tools", merkle_digest(local))
    write_pins(layout.root, pins)
    result = cad.check_program()["programs"][0]
    assert result["simulation"]["verdict"] == "matches_at_samples"
    assert result["records"]["tools"][0]["registry_digest"] == pins["tools"].digest


def test_result_and_snapshot_have_input_gc_edges(bench_copy: Any) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    publisher = Publisher(layout, store)
    snapshot = publisher.projections.assemble_snapshot(layout.part_names())
    statuses, _ = check_program(layout, store)
    projection = publisher.projections.state().program
    links = store.gc.links()
    for owner, refs in (
        (blob_hash_of_ref(snapshot.ref), snapshot.manifest["cam_inputs"]),
        (projection.statuses_blob, statuses[0].records["input_refs"]),
    ):
        assert (owner, refs["config"]) in links
        assert (owner, refs["registries"]) in links
        for blob in refs["declarations"].values():
            assert (owner, blob) in links
        for part in snapshot.manifest["parts"].values():
            assert (owner, blob_hash_of_ref(part["artifact_ref"])) in links
            assert (owner, blob_hash_of_ref(part["bundle_ref"])) in links
