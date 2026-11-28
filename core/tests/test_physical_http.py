"""Synthetic in-process HTTP integration, not secure-build/browser acceptance."""

import hashlib
import json
from pathlib import Path

from build123d import import_step
from hephaestus.testing.workspace import uuid7, workspace

pytest_plugins = ["test_physical_publication"]  # reuse fresh real geometry fixture


def test_physical_http_package_auth_replay_history_and_stale(assembly, tmp_path: Path):
    layout, _, _ = assembly
    with workspace(layout.root, scaffold=False) as web:
        first = web.get("/assembly/physical").json()
        assert first["state"] == "current"
        ref = first["current"]["artifact_ref"]
        assert first["current"]["snapshot"]["checks"]["blocking"] == []
        assert len(first["current"]["snapshot"]["instances"]) == 2
        key = uuid7()
        response = web.post("/assembly/physical/export", json={}, key=key)
        assert response.status_code == 200, response.text
        outcome = response.json()
        assert outcome["snapshot_ref"] == ref and not outcome["historical"]
        assert len(outcome["export_hashes"]) == 5
        replay = web.post("/assembly/physical/export", json={}, key=key)
        assert replay.status_code == 200 and replay.json()["replayed"]
        history = web.get("/assembly/physical/exports").json()
        assert len(history["exports"]) == 1
        row = history["exports"][0]
        assert row["snapshot_ref"] == ref and not row["historical"]
        assert len(row["outputs"]) == 5
        assert (
            web.get(f"/assembly/physical/snapshots/{ref}").json()["snapshot"]["inputs"]
            == first["current"]["snapshot"]["inputs"]
        )
        for output in row["outputs"]:
            downloaded = web.get(f"/exports/{output['blob']}/bytes")
            assert downloaded.status_code == 200, (
                downloaded.text[:200] if downloaded.status_code != 200 else ""
            )
            assert "sha256:" + hashlib.sha256(downloaded.content).hexdigest() == output["blob"]
            if output["path"].endswith(".step"):
                step = tmp_path / "downloaded.step"
                step.write_bytes(downloaded.content)
                assert len(import_step(step).solids()) == 2
            elif output["path"].endswith(".renderer.glb"):
                from hephaestus.core.render.gltf import validate_gltf

                assert validate_gltf(downloaded.content, expected_solid_count=2).mesh_count == 2
            elif output["path"].endswith(".bom.json"):
                doc = json.loads(downloaded.content)
                assert doc["snapshot_ref"] == ref
                assert {x["definition"]: x["quantity"] for x in doc["rows"]} == {
                    "base": 1,
                    "pin": 1,
                }
        # Same geometry, different source bytes: no GET may silently capture again.
        source = layout.part_path("pin")
        source.write_text(source.read_text() + "\n# comment-only revision\n")
        assert web.get("/assembly/physical").json()["state"] == "stale"
        history = web.get("/assembly/physical/exports").json()
        assert history["exports"][0]["historical"]
        assert web.get(f"/assembly/physical/snapshots/{ref}").json()["historical"]
        assert web.post("/assembly/physical/export", json={}, key=uuid7()).status_code != 200
        historical_replay = web.post("/assembly/physical/export", json={}, key=key)
        assert historical_replay.status_code == 200
        assert historical_replay.json()["replayed"] and historical_replay.json()["historical"]
        assert historical_replay.json()["historical_at_commit"] is False
        assert web.post("/assembly/physical/check", json={}, key=uuid7()).status_code != 200
        assert web.get(f"/exports/{row['outputs'][0]['blob']}/bytes").status_code == 200
