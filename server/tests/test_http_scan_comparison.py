"""Declaration and no-build guards for the explicit read-only scan projection.

Positive geometry is proven separately by the normal secure CLI/browser scenario;
this unit test does not stand in for that geometry or use a mocked scan answer.
"""
from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace

import pytest

from hephaestus.testing.workspace import workspace


def test_scan_projection_refuses_inference_and_missing_build(tmp_path: Path) -> None:
    with workspace(tmp_path / "scan") as web:
        route = "/parts/widget/scan-comparison"
        for query in (
            {},
            {"scan": "limb.stl", "orientation": "as_posed_declared"},
            {"scan": "limb.stl", "units": "mm"},
            {"scan": "../limb.stl", "units": "mm", "orientation": "as_posed_declared"},
            {"scan": "limb.stl", "units": "mm", "orientation": "principal"},
        ):
            response = web.get(route, params=query)
            assert response.status_code == 400, response.text
            assert response.json()["reason"] == "scan_declaration_required"
        response = web.get(route, params={
            "scan": "limb.stl", "units": "mm", "orientation": "as_posed_declared",
        })
        assert response.status_code == 409, response.text
        assert response.json()["reason"] == "scan_build_unverified"
        assert web.get(route, token=None).status_code == 401


def test_same_artifact_new_source_changes_server_lease(tmp_path: Path) -> None:
    with workspace(tmp_path / "source-lease") as web:
        first = web.runtime.cad.build_part("widget")
        before = web.get("/parts/widget/build").json()
        source = web.runtime.project_store.read_part("widget")
        web.runtime.project_store.write_part("widget", source.content + "\n# same geometry\n",
                                             base_hash=source.content_hash, op_id="comment")
        second = web.runtime.cad.build_part("widget")
        after = web.get("/parts/widget/build").json()
        assert first["artifact_ref"] == second["artifact_ref"]
        assert before["stale"] is after["stale"] is False
        assert before["build_input_identity"] != after["build_input_identity"]
        assert after["build_input_identity"] == web.get("/parts/widget/build").json()["build_input_identity"]


@pytest.mark.parametrize("phase", ["request", "measure", "admission"])
def test_comparison_refuses_changed_input_lease(tmp_path: Path, monkeypatch, phase: str) -> None:
    # Control-flow seam only, never numerical evidence. Same artifact on both
    # sides deliberately defeats an artifact-only guard.
    from hephaestus.http import scan_identity
    from hephaestus.core.cli_import import AdmissionIndex
    from hephaestus.core.scan_compare import ProjectScanComparer
    from hephaestus.core.types import BuildFreshness
    with workspace(tmp_path / phase) as web:
        web.runtime.cad.build_part("widget")
        original = web.runtime.cad.current_build("widget")
        pinned = replace(original, input_hashes=replace(original.input_hashes, imports={"limb.stl": "mesh"}))
        calls = []
        def snapshot(*args):
            calls.append("snapshot")
            return pinned, BuildFreshness(), "new" if phase == "request" or len(calls) > 1 else "old"
        monkeypatch.setattr(scan_identity, "scan_build_snapshot", snapshot)
        monkeypatch.setattr(AdmissionIndex, "get", lambda *args: SimpleNamespace(units="mm", sha256="other" if phase == "admission" else "mesh"))
        measured = []
        def compare(self, *args, **kwargs):
            measured.append(kwargs["build"])
            assert kwargs["build"] is pinned
            return SimpleNamespace(part_artifact_ref=pinned.artifact_ref, scan=SimpleNamespace(sha256="mesh"))
        monkeypatch.setattr(ProjectScanComparer, "compare", compare)
        response = web.get("/parts/widget/scan-comparison", params={"scan":"limb.stl", "units":"mm",
                          "orientation":"as_posed_declared", "build_input_identity":"old"})
        assert response.status_code == 409, response.text
        assert response.json()["reason"] == ("scan_admission_mismatch" if phase == "admission" else "scan_inputs_changed")
        assert len(measured) == (1 if phase == "measure" else 0)
