"""Private synthetic CAM read projection: authorization, absence and fail closed facts."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from hephaestus.http.app import API_PREFIX
from hephaestus.http.cam_projection import _row
from hephaestus.testing.workspace import workspace


def test_cam_get_authorized_absent_no_engine_execution(tmp_path: Path) -> None:
    with (
        workspace(tmp_path / "private") as web,
        patch(
            "hephaestus.core.native_cam_public.run_request",
            side_effect=AssertionError("native job"),
        ),
        patch.object(web.runtime.store.blobs, "put", side_effect=AssertionError("GET wrote blob")),
    ):
        before = web.runtime.store.blobs.read_pointer("project-state")
        response = web.client.get(API_PREFIX + "/cam/status")
        assert response.status_code == 401
        assert response.json()["status"] == "error"
        assert web.get("/cam/status").json() == {
            "status": "not_checked",
            "reason": "no_full_program_projection",
            "partial": False,
            "scope": "sampled_native_cam_not_manufacturing_certification",
            "setups": [],
        }
        assert web.runtime.store.blobs.read_pointer("project-state") == before


def test_serializer_never_echoes_program_paths_or_untrusted_text() -> None:
    row = {
        "setup": "setup",
        "state": "checked",
        "source_artifact_ref": "artifact:build:sha256:" + "a" * 64,
        "records": {
            "program_sha256": "b" * 64,
            "native_toolchain": "sha256:" + "c" * 64,
            "input_refs": {
                "config_path": "/private/token",
                "config": "sha256:" + "d" * 64,
                "parts": {"widget": {"artifact_ref": "artifact:build:sha256:" + "a" * 64}},
            },
        },
        "coverage": {
            "verdict": "covered",
            "covered": [{"tag": "widget:hole", "operation": "drill", "secret": "/private/token"}],
            "uncovered": [],
            "occlusions": [],
        },
        "simulation": {"verdict": "matches_at_samples", "samples_evaluated": 10, "a_only_mm3": 0.1},
        "collision": {
            "verdict": "no_collision_at_samples_in_declared_scene",
            "scene": ["fixture:clamp"],
            "not_checked": ["spindle_nose"],
            "checked_bodies": ["shank", "holder"],
            "events": [],
        },
        "round_trip": {"verdict": "round_trip_identical", "moves": 3, "parsed_moves": 3},
        "operations": [{"op": "drill", "tool": "t1", "moves": 3, "samples": 10}],
        "refusals": [],
        "findings": [],
        "detail": "G0 X0 /private/token",
    }
    setup_facts = {"stock_id": "stock", "fixture_id": "fixture", "wcs_id": "wcs"}
    result = _row(row, stale=[], freshness="unverified", setup_facts=setup_facts)
    assert result["status"] == "unknown"
    assert result["reason"] == "native_identity_not_verified_on_get"
    assert result["coverage"]["covered"] == [
        {"tag": "widget:hole", "operation": "drill", "reason": None}
    ]
    assert result["collision"]["scene"] == ["fixture:clamp"]
    assert result["collision"]["not_checked"] == ["spindle_nose"]
    assert result["operations"][0]["samples"] == 10
    assert "/private/token" not in json.dumps(result) and "G0 X0" not in json.dumps(result)
    assert (
        _row(
            {**row, "refusals": [{"reason": "native_check_unavailable"}], "state": "unresolvable"},
            stale=[],
            freshness="unverified",
        )["status"]
        == "refused"
    )
    assert _row(row, stale=["source:widget"], freshness="unverified")["status"] == "stale"
    assert _row(row, stale=[], freshness="unverified")["status"] == "partial"
    assert (
        _row({**row, "collision": None}, stale=[], freshness="unverified", setup_facts=setup_facts)[
            "status"
        ]
        == "partial"
    )


def test_malformed_machine_codes_and_lists_do_not_become_private_paths_or_empty() -> None:
    from copy import deepcopy

    from hephaestus.http.cam_projection import _id

    assert _id("fixture:clamp/one") == "fixture:clamp/one"
    assert _id("feature:qualified/one") == "feature:qualified/one"
    assert _id("file:/private/reviewer-sentinel/credential") is None
    assert _id("file:private/reviewer-sentinel/credential") is None

    base = {
        "setup": "setup", "state": "checked", "reason": "native_identity_not_verified_on_get",
        "source_artifact_ref": "artifact:build:sha256:" + "a" * 64,
        "records": {"program_sha256": "b" * 64, "native_toolchain": "c" * 64,
                    "input_refs": {"parts": {"work": {} }}},
        "operations": [{"op": "op:qualified/one", "tool": "tool:qualified/one"}],
        "coverage": {"verdict": "covered", "covered": [{"tag": "feature:qualified/one",
                       "operation": "op:qualified/one", "reason": "no_operation"}],
                     "uncovered": [], "occlusions": []},
        "round_trip": {"verdict": "round_trip_identical", "moves": 1, "parsed_moves": 1},
        "simulation": {"verdict": "matches_at_samples", "samples_evaluated": 1},
        "collision": {"verdict": "no_collision_at_samples_in_declared_scene",
                      "scene": ["fixture:clamp/one"], "checked_bodies": [],
                      "not_checked": [], "events": []},
        "refusals": [], "findings": [],
    }
    facts = {"stock_id": "stock"}
    clean = _row(base, stale=[], freshness="unverified", setup_facts=facts)
    assert clean["status"] == "unknown"
    assert clean["coverage"]["uncovered"] == []
    assert clean["coverage"]["covered"][0]["tag"] == "feature:qualified/one"
    assert clean["collision"]["scene"] == ["fixture:clamp/one"]
    for path in (
        "file:/private/reviewer-sentinel/credential",
        "/private/reviewer-sentinel/credential",
    ):
        row = deepcopy(base)
        row["reason"] = path
        row["coverage"]["verdict"] = path
        row["coverage"]["covered"][0]["reason"] = path
        row["refusals"] = [{"reason": path}]
        result = _row(row, stale=[], freshness="unverified", setup_facts=facts)
        assert "reviewer-sentinel" not in json.dumps(result)
        assert result["coverage"]["verdict"] is None
        assert result["coverage"]["covered"] is None
        assert result["refusal_reasons"] is None
    for field, bad in (("coverage", 17), ("operations", None), ("events", 17),
                       ("refusals", 17), ("findings", 17)):
        row = deepcopy(base)
        if field == "coverage":
            row["coverage"]["uncovered"] = [{"tag": "valid"}, bad]
        elif field == "events":
            row["collision"]["events"] = [{"body": "holder"}, bad]
        else:
            row[field] = [
                {"reason": "valid"} if field in ("refusals", "findings") else {"op": "valid"},
                bad,
            ]
        result = _row(row, stale=[], freshness="unverified", setup_facts=facts)
        assert result["status"] == ("refused" if field == "refusals" else "partial"), field
        key = {"coverage": "coverage", "events": "collision_events",
               "operations": "operations", "refusals": "refusal_reasons",
               "findings": "finding_reasons"}[field]
        assert (result[key]["uncovered"] if field == "coverage" else result[key]) is None


def test_private_projection_census_and_config_freshness(tmp_path: Path) -> None:
    """Fabricated *UI-only* record; never evidence of a native run."""
    from hephaestus.core.project_store.cam_snapshot import capture
    from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager
    from hephaestus.core.project_store.projections import ProgramProjection, Projections

    from opstore import canonical_json

    with workspace(tmp_path / "private") as web:
        store, layout = web.runtime.store, web.runtime.layout
        with LockManager(store).holding(PROJECT_CONFIG_LOCK):
            refs, states, _ = capture(layout, store)
        refs["parts"] = {}  # native capture normally adds bound parts; this fixture has none
        row = {
            "setup": "fabricated-ui-test",
            "state": "unresolvable",
            "reason": "native_check_unavailable",
            "records": {"input_refs": refs},
            "refusals": [{"reason": "native_check_unavailable"}],
            "findings": [],
            "coverage": None,
            "simulation": None,
            "collision": None,
            "round_trip": None,
        }
        blob = store.blobs.put(canonical_json([row]).encode())
        completion = store.blobs.put(
            canonical_json(
                {
                    "version": 1,
                    "request_id": "synthetic-ui-only",
                    "statuses_blob": blob,
                    "complete": True,
                }
            ).encode()
        )
        Projections(store, locks=LockManager(store)).record_program(
            ProgramProjection(
                statuses_blob=blob,
                setup_generation=states["setup"].generation,
                operation_generation=states["operation"].generation,
                audit_revision=0,
                request_id="synthetic-ui-only",
                completion_blob=completion,
                input_refs=refs,
            )
        )
        before = store.blobs.read_pointer("project-state")
        result = web.get("/cam/status").json()
        assert result["partial"] is True, result
        assert result["status"] == "stale"
        assert result["setups"][0]["status"] == "stale"  # census mismatch dominates
        assert result["setups"][0]["refusal_reasons"] == ["native_check_unavailable"]
        assert str(layout.root) not in json.dumps(result)
        assert store.blobs.read_pointer("project-state") == before
        config = layout.root / "hephaestus.toml"
        config.write_text(config.read_text() + "\n# synthetic mutation\n")
        changed = web.get("/cam/status").json()
        assert "config" in changed["setups"][0]["stale_inputs"]
        assert store.blobs.read_pointer("project-state") == before

        # Even a valid completion digest does not authorize rows captured
        # against a *different* epoch than their ProgramProjection.
        other = store.blobs.put(canonical_json([{**row, "records": {"input_refs": {}}}]).encode())
        other_completion = store.blobs.put(
            canonical_json(
                {
                    "version": 1,
                    "request_id": "synthetic-mismatch",
                    "statuses_blob": other,
                    "complete": True,
                }
            ).encode()
        )
        Projections(store, locks=LockManager(store)).record_program(
            ProgramProjection(
                statuses_blob=other,
                setup_generation=0,
                operation_generation=0,
                audit_revision=0,
                request_id="synthetic-mismatch",
                completion_blob=other_completion,
                input_refs=refs,
            )
        )
        current = store.blobs.read_pointer("project-state")
        assert web.get("/cam/status").json()["reason"] == "status_epoch_mismatch"
        assert store.blobs.read_pointer("project-state") == current


def test_broken_completion_unknown_not_empty_green(tmp_path: Path) -> None:
    from hephaestus.core.project_store.cam_snapshot import capture
    from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager
    from hephaestus.core.project_store.projections import ProgramProjection, Projections

    from opstore import canonical_json

    with workspace(tmp_path / "private") as web:
        store = web.runtime.store
        with LockManager(store).holding(PROJECT_CONFIG_LOCK):
            refs, _, _ = capture(web.runtime.layout, store)
        refs["parts"] = {}
        blob = store.blobs.put(
            canonical_json(
                [{"setup": "synthetic", "state": "checked", "records": {"input_refs": refs}}]
            ).encode()
        )
        Projections(store, locks=LockManager(store)).record_program(
            ProgramProjection(
                statuses_blob=blob,
                setup_generation=0,
                operation_generation=0,
                audit_revision=0,
                request_id="synthetic",
                completion_blob="sha256:" + "0" * 64,
                input_refs=refs,
            )
        )
        before = store.blobs.read_pointer("project-state")
        result = web.get("/cam/status").json()
        assert result["status"] == "unknown"
        assert result["reason"] == "completion_evidence_unavailable"
        assert result["setups"] == []
        assert store.blobs.read_pointer("project-state") == before
