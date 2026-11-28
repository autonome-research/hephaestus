"""WAL historical intent cannot be downgraded by HTTP's dynamic projection."""
import pytest
from hephaestus.core.physical_assembly import PhysicalAssembly
from hephaestus.testing.workspace import workspace, uuid7

pytest_plugins = ["test_physical_publication"]

@pytest.mark.parametrize("pointer", ["equal", "none", "moved"])
def test_explicit_historical_is_monotonic_in_receipt_history_and_replay(assembly, monkeypatch, pointer):
    layout, _, _ = assembly
    with workspace(layout.root, scaffold=False) as web:
        current = web.get("/assembly/physical").json()["current"]
        ref = current["artifact_ref"]
        if pointer == "none":
            monkeypatch.setattr(PhysicalAssembly, "current", lambda self: None)
        key = uuid7()
        receipt = web.post("/assembly/physical/export", json={"artifact_ref": ref}, key=key)
        assert receipt.status_code == 200
        original = receipt.json()
        assert original["historical"] is True and original["historical_at_commit"] is True
        if pointer == "moved":
            monkeypatch.setattr(PhysicalAssembly, "current", lambda self: {**current, "artifact_ref": "different"})
        row = web.get("/assembly/physical/exports").json()["exports"][0]
        assert row["historical"] is True
        replay = web.post("/assembly/physical/export", json={"artifact_ref": ref}, key=key).json()
        assert replay["historical"] is True and replay["historical_at_commit"] is True
        assert replay["replayed"] is True
        assert replay["snapshot_ref"] == ref and replay["export_hashes"] == original["export_hashes"]
        assert web.get("/assembly/physical/exports").json()["exports"][0]["outputs"] == row["outputs"]
