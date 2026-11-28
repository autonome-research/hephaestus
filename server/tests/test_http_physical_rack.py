"""Project-scoped physical HTTP boundary. Synthetic fixture; no real vendor evidence."""

from pathlib import Path

from hephaestus.testing.workspace import uuid7, workspace


def test_read_only_and_auth_without_assembly(tmp_path: Path) -> None:
    with workspace(tmp_path / "project") as web:
        assert web.get("/assembly/physical", token=None).status_code == 401
        current = web.get("/assembly/physical")
        assert current.status_code == 200 and current.json() == {
            "status": "ok",
            "state": "not_evaluated",
            "current": None,
        }
        assert current.headers["Cache-Control"] == "no-store"
        assert web.get("/assembly/physical/exports").json()["exports"] == []
        assert (
            web.get(
                "/assembly/physical/snapshots/artifact:physical-assembly:sha256:" + "0" * 64
            ).status_code
            == 404
        )
        assert web.get("/assembly/physical").json()["current"] is None
        assert (
            web.post("/assembly/physical/check", json={}).json()["reason"]
            == "idempotency_key_required"
        )
        assert (
            web.post("/assembly/physical/export", json={}).json()["reason"]
            == "idempotency_key_required"
        )
        # A keyed check cannot synthesize a spec, a reference, or a build.
        refusal = web.post("/assembly/physical/check", json={}, key=uuid7())
        assert refusal.status_code != 200
        assert web.get("/assembly/physical").json()["current"] is None
        assert web.get("/assembly/physical/exports").json()["exports"] == []


def test_physical_routes_reject_extra_mutation_fields(tmp_path: Path) -> None:
    with workspace(tmp_path / "project") as web:
        assert (
            web.post("/assembly/physical/check", json={"spec": {}}, key=uuid7()).status_code == 400
        )
        assert (
            web.post("/assembly/physical/export", json={"part": "widget"}, key=uuid7()).status_code
            == 400
        )
        assert web.get("/parts/physical_assembly/exports").status_code != 200
