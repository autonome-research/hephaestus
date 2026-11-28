"""An inert GLB export keeps the addressed part's scene identity after BRep reload."""
from __future__ import annotations

from pathlib import Path

from hephaestus.testing.workspace import uuid7, workspace
from pygltflib import GLTF2


def test_downloaded_glb_names_its_pinned_part_not_generic_gltf(tmp_path: Path) -> None:
    with workspace(tmp_path / "project") as web:
        built = web.post("/parts/widget/build", json={}, key=uuid7())
        assert built.status_code == 200, built.text
        pin = built.json()["artifact_ref"]
        submitted = web.post(
            "/parts/widget/export",
            json={"artifact_ref": pin, "format": "gltf"},
            key=uuid7(),
        )
        assert submitted.status_code == 200, submitted.text
        result = submitted.json()
        assert result["source_artifact_ref"] == pin
        blob = next(iter(result["export_hashes"].values()))
        response = web.get(f"/exports/{blob}/bytes")
        assert response.status_code == 200 and response.content[:4] == b"glTF"
        scene = GLTF2().load_from_bytes(response.content)
        assert scene.meshes
        assert any((mesh.name or "").startswith("widget") for mesh in scene.meshes)
        assert not all((mesh.name or "").startswith("GLTF") for mesh in scene.meshes)
