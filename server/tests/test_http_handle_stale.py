"""Checks cannot certify last-good geometry after a script edit without rebuild."""
from __future__ import annotations

from pathlib import Path

from hephaestus.testing.workspace import workspace


def test_project_checks_refuse_stale_build_and_recover_after_rebuild(tmp_path: Path) -> None:
    with workspace(tmp_path / "project") as web:
        (web.root / "checks" / "handle_probe.py").write_text(
            'CHECKS = {"widget_has_width": lambda m: m.bbox("widget/part")[0] >= 1.0}\n',
            encoding="utf-8",
        )
        first = web.runtime.cad.build_part("widget")
        assert first["status"] == "ok", first
        clean = web.get("/parts/widget/checks")
        assert clean.status_code == 200, clean.text
        assert clean.json()["badges"]
        source = web.runtime.project_store.read_part("widget")
        changed = source.content.replace("20.0", "24.0")
        assert changed != source.content
        web.runtime.project_store.write_part(
            "widget", changed, base_hash=source.content_hash, op_id="handle-stale-source-edit"
        )
        build = web.get("/parts/widget/build").json()
        assert build["stale"] is True and "script" in build["stale_inputs"]
        for route in ("/parts/widget/checks", "/checks"):
            refused = web.get(route)
            assert refused.status_code >= 400, refused.text
            assert refused.json()["reason"] == "incoherent_project_snapshot"
            assert "stale" in refused.json()["message"]
        rebuilt = web.runtime.cad.build_part("widget")
        assert rebuilt["status"] == "ok", rebuilt
        recovered = web.get("/parts/widget/checks")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["badges"] == clean.json()["badges"]
