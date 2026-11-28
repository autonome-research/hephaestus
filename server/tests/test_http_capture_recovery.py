"""Capture has no replayable WAL: reserve UNKNOWN durably before any effect."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from hephaestus.core.physical_assembly import PhysicalAssembly
from hephaestus.http.idempotency import RestLedger, rest_payload_hash
from hephaestus.testing.workspace import workspace, uuid7


def test_post_effect_receipt_gap_survives_new_app_and_changed_inputs(tmp_path, monkeypatch):
    root = tmp_path / "project"
    calls = []
    inputs = {"revision": "original"}
    def capture(self):
        calls.append(dict(inputs))
        return {"artifact_ref": "original", "snapshot": dict(inputs)}
    monkeypatch.setattr(PhysicalAssembly, "capture", capture)
    original = RestLedger.commit
    def interrupted(self, op_id, digest, result):
        raise RuntimeError("explicit post-effect/pre-REST-receipt seam")
    key = uuid7()
    with workspace(root) as web:
        monkeypatch.setattr(RestLedger, "commit", interrupted)
        with pytest.raises(RuntimeError, match="post-effect"):
            web.post("/assembly/physical/check", json={}, key=key)
        monkeypatch.setattr(RestLedger, "commit", original)
    inputs["revision"] = "changed"
    with workspace(root, scaffold=False) as web:
        # Normal new serves rotate their bearer. Key authority must remain project-scoped.
        web.runtime.token = "new-private-test-bearer"
        response = web.post("/assembly/physical/check", json={}, key=key, token=web.runtime.token)
        assert response.status_code == 409
        assert response.json()["reason"] == "capture_outcome_unknown"
        mismatch = web.post("/assembly/physical/check", json={"different": True}, key=key, token=web.runtime.token)
        assert mismatch.status_code == 409
        assert mismatch.json()["reason"] == "key_payload_mismatch"
    assert calls == [{"revision": "original"}]


def test_concurrent_duplicate_is_not_another_capture(tmp_path, monkeypatch):
    entered, release = Event(), Event()
    calls = []
    def capture(self):
        calls.append(1)
        entered.set()
        assert release.wait(10)
        return {"artifact_ref": "original"}
    monkeypatch.setattr(PhysicalAssembly, "capture", capture)
    with workspace(tmp_path / "project") as web, ThreadPoolExecutor(2) as pool:
        key = uuid7()
        first = pool.submit(web.post, "/assembly/physical/check", json={}, key=key)
        try:
            assert entered.wait(10)
            duplicate = web.post("/assembly/physical/check", json={}, key=key)
            assert duplicate.status_code == 409
            assert duplicate.json()["reason"] == "capture_outcome_unknown"
        finally:
            release.set()
        assert first.result().status_code == 200
        replay = web.post("/assembly/physical/check", json={}, key=key)
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        assert replay.json()["artifact_ref"] == "original"
    assert calls == [1]


@pytest.mark.parametrize("committed", [False, True])
def test_pre_repair_token_scoped_claim_is_never_recaptured(tmp_path, monkeypatch, committed):
    root = tmp_path / "project"
    key = uuid7()
    template = "/assembly/physical/check"
    with workspace(root) as web:
        legacy = f"{web.runtime.dispatch_principal().session_id}|rest-nontool:{template}:{key}|0|rest"
        digest = rest_payload_hash(project=str(root), method="POST", template=template, body={})
        assert web.runtime.ledger.begin(legacy, digest, key=key) is None
        if committed:
            web.runtime.ledger.commit(legacy, digest, {"status": "ok", "artifact_ref": "legacy-original"})
    def forbidden(self):
        raise AssertionError("legacy recognized capture must never execute again")
    monkeypatch.setattr(PhysicalAssembly, "capture", forbidden)
    with workspace(root, scaffold=False) as web:
        web.runtime.token = "new-test-serve"
        result = web.post(template, json={}, key=key, token=web.runtime.token)
        if committed:
            assert result.status_code == 200 and result.json()["replayed"]
            assert result.json()["artifact_ref"] == "legacy-original"
        else:
            assert result.status_code == 409 and result.json()["reason"] == "capture_outcome_unknown"
        mismatch = web.post(template, json={"changed": True}, key=key, token=web.runtime.token)
        assert mismatch.status_code == 409 and mismatch.json()["reason"] == "key_payload_mismatch"


def test_lost_response_replays_original_receipt_after_restart(tmp_path, monkeypatch):
    calls = []
    def capture(self):
        calls.append(1)
        return {"artifact_ref": "original"}
    monkeypatch.setattr(PhysicalAssembly, "capture", capture)
    root = tmp_path / "project"
    key = uuid7()
    with workspace(root) as web:
        assert web.post("/assembly/physical/check", json={}, key=key).status_code == 200
    with workspace(root, scaffold=False) as web:
        web.runtime.token = "rotated-test-bearer"
        result = web.post("/assembly/physical/check", json={}, key=key, token=web.runtime.token)
        assert result.status_code == 200 and result.json()["replayed"] is True
        assert result.json()["artifact_ref"] == "original"
    assert calls == [1]
