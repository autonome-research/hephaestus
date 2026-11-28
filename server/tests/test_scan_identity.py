"""Geometry-free server lease coverage; no numerical answers are mocked as proof."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest
from opstore import sha256_bytes, sha256_canonical_json
from hephaestus.core.project_store.layout import load_project
from hephaestus.core.types import AuditHashes, BuildFreshness, BuildResult, InputHashes
from hephaestus.http import scan_identity as identity
from hephaestus.http.errors import HttpRefusal


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    (tmp_path / "hephaestus.toml").write_text('name="synthetic"\n')
    (tmp_path / "globals.py").write_text("")
    (tmp_path / "parts").mkdir()
    (tmp_path / "parts/leg.py").write_text("# same geometry")
    layout = load_project(tmp_path)
    inputs = InputHashes(sha256_bytes(layout.part_path("leg").read_bytes()), "hc", "params", "effective", "toolchain", {"leg.stl":"mesh"})
    build = BuildResult("leg", "ok", True, "same-artifact", None, inputs,
                        AuditHashes(sha256_bytes(b""), sha256_canonical_json({})),
                        None, {}, (), {}, None, (), None)
    state = {"build":build, "bundle":{"consumed_hc":{}}, "units":"mm", "mesh":"mesh"}
    class Publisher:
        def __init__(self, *args):
            self.locks = SimpleNamespace(holding=lambda *args: nullcontext())
            self.parts = SimpleNamespace(import_hash=lambda name: state["mesh"])
        def current_result(self, part): return state["build"]
        def current_bundle(self, part): return state["bundle"]
        def freshness(self, part): return BuildFreshness()
    monkeypatch.setattr(identity, "Publisher", Publisher)
    monkeypatch.setattr(identity, "AdmissionIndex", lambda *args: SimpleNamespace(get=lambda name: SimpleNamespace(to_json=lambda: {"sha256":state["mesh"], "units":state["units"]})))
    return SimpleNamespace(root=tmp_path, layout=layout, store=None), state


@pytest.mark.parametrize("field", ["script", "hc_dependencies", "part_params", "effective_params", "toolchain", "imports", "units", "mesh", "bundle"])
def test_every_consumed_leg_changes_identity_even_with_same_artifact(snapshot, field):
    runtime, state = snapshot
    before = identity.scan_build_snapshot(runtime, "leg")
    if field in ("units", "mesh", "bundle"):
        state[field] = {"consumed_hc":{}, "revision":2} if field == "bundle" else "changed"
    else:
        value = {"leg.stl":"different"} if field == "imports" else "changed"
        state["build"] = replace(state["build"], input_hashes=replace(state["build"].input_hashes, **{field:value}))
    after = identity.scan_build_snapshot(runtime, "leg")
    assert before[0].artifact_ref == after[0].artifact_ref
    assert before[2] != after[2]


def test_source_revert_does_not_reuse_a_pre_edit_lease(snapshot):
    runtime, state = snapshot
    path = runtime.layout.part_path("leg")
    source = path.read_text()
    before = identity.scan_build_snapshot(runtime, "leg")
    path.write_text(source + "\n# intervening edit")
    assert not identity.scan_build_snapshot(runtime, "leg")[1].fresh
    path.write_text(source)
    after = identity.scan_build_snapshot(runtime, "leg")
    assert after[1].fresh and after[2] != before[2]


def test_direct_consumed_config_cannot_renew_old_projection(snapshot):
    runtime, state = snapshot
    state["bundle"] = {"consumed_hc":{"width":10}, "project_params_declaration":{"width":{"default":10}}}
    state["build"] = replace(state["build"], audit_hashes=replace(state["build"].audit_hashes, project_param_state=sha256_canonical_json({"width":10})))
    before = identity.scan_build_snapshot(runtime, "leg")
    assert before[1].fresh
    runtime.layout.manifest_path.write_text('name="synthetic"\n[params]\nwidth=12\n')
    after = identity.scan_build_snapshot(runtime, "leg")
    assert not after[1].fresh and before[2] != after[2]
    runtime.layout.manifest_path.write_text('name="synthetic"\n')
    runtime.layout.globals_path.write_text("# same geometry config edit")
    assert not identity.scan_build_snapshot(runtime, "leg")[1].fresh


def test_acquisition_race_refuses_instead_of_retrying(snapshot, monkeypatch):
    runtime, state = snapshot
    original = identity.Publisher.current_result
    calls = []
    def raced(self, part):
        calls.append(part)
        runtime.layout.part_path(part).write_text("# changing " + str(len(calls)))
        return original(self, part)
    monkeypatch.setattr(identity.Publisher, "current_result", raced)
    with pytest.raises(HttpRefusal) as error: identity.scan_build_snapshot(runtime, "leg")
    assert error.value.reason == "scan_inputs_changed"
    assert len(calls) == 2
