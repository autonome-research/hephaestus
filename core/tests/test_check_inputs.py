# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Geometry-free unit regressions for the ordinary report's complete input read."""
import json
from types import SimpleNamespace

import pytest
from opstore import OpStore, sha256_bytes, sha256_canonical_json
from hephaestus.core.checks import inputs, report
from hephaestus.core.project_store.layout import load_project
from hephaestus.core.project_store.publication import current_pointer, last_failure_pointer
from hephaestus.core.project_store.projections import SnapshotRejectedError
from hephaestus.core.types import BuildFreshness


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / 'hephaestus.toml').write_text('name="fixture"\n')
    (tmp_path / 'globals.py').write_text('')
    (tmp_path / 'parts').mkdir(); (tmp_path / 'checks').mkdir()
    for part in ('handle', 'socket'):
        (tmp_path / 'parts' / (part + '.py')).write_text('# ' + part)
    (tmp_path / 'checks' / 'fit.py').write_text('CHECKS = {"fit": lambda m: True}\n')
    layout = load_project(tmp_path)
    store = OpStore.create(tmp_path / '.heph')
    def publish(part, **extra):
        result = {'status': 'ok', 'artifact_ref': 'artifact:build:' + store.blobs.put(b'unit placeholder; geometry is mocked'),
                  'input_hashes': {'script': sha256_bytes(layout.part_path(part).read_bytes()), 'imports': {}},
                  'audit_hashes': {'globals_source': sha256_bytes(b''), 'project_param_state': sha256_canonical_json({})}}
        bundle = {'result': result, 'consumed_hc': {}, **extra}
        pointer = current_pointer(part)
        store.blobs.cas_swap(pointer, store.blobs.read_pointer(pointer), store.blobs.put(json.dumps(bundle).encode()))
    for part in ('handle', 'socket'): publish(part)
    class Publisher:
        def __init__(self, *args): self.projections = SimpleNamespace(state=lambda: SimpleNamespace(hc_state={}))
        def freshness(self, part): return BuildFreshness()
        def current_result(self, part): return SimpleNamespace(artifact_ref='fixture')
    monkeypatch.setattr(inputs, 'Publisher', Publisher)
    monkeypatch.setattr(report, 'Publisher', Publisher)
    yield layout, store, publish
    store.close()


def test_crosspart_source_and_successful_rebuild_are_distinct(project):
    layout, store, publish = project
    before = inputs.project_check_inputs(layout, store)
    layout.part_path('socket').write_text('# incompatible socket')
    stale = inputs.project_check_inputs(layout, store)
    assert stale.identity != before.identity and not stale.fresh
    publish('socket')
    rebuilt = inputs.project_check_inputs(layout, store)
    assert rebuilt.fresh and rebuilt.identity not in (before.identity, stale.identity)


@pytest.mark.parametrize('change', ['add', 'remove', 'declaration', 'failure', 'globals', 'manifest'])
def test_full_census_and_declarations(project, change):
    layout, store, publish = project
    before = inputs.project_check_inputs(layout, store)
    if change == 'add': layout.part_path('new').write_text('# absent build')
    elif change == 'remove': layout.part_path('socket').unlink()
    elif change == 'declaration': (layout.checks_dir / 'new.py').write_text('CHECKS={"negative": lambda m: False}')
    elif change == 'failure': store.blobs.cas_swap(last_failure_pointer('socket'), None, store.blobs.put(b'{}'))
    elif change == 'globals': layout.globals_path.write_text('# config edit')
    else: layout.manifest_path.write_text('name="renamed"\n[params]\nwidth=12\n')
    assert inputs.project_check_inputs(layout, store).identity != before.identity


def test_acquisition_race_and_read_error_fail_closed(project, monkeypatch):
    layout, store, publish = project
    scan = inputs._scan
    def racing(*args):
        value = scan(*args)
        layout.part_path('socket').write_text(layout.part_path('socket').read_text() + '#')
        return value
    monkeypatch.setattr(inputs, '_scan', racing)
    with pytest.raises(SnapshotRejectedError): inputs.project_check_inputs(layout, store)
    monkeypatch.setattr(inputs, '_scan', lambda *args: (_ for _ in ()).throw(OSError('read failed')))
    with pytest.raises(OSError): inputs.project_check_inputs(layout, store)


@pytest.mark.parametrize('change', ['rebuild', 'declaration', 'remove'])
def test_report_rejects_changes_during_measurement_even_when_all_builds_fresh(project, monkeypatch, change):
    layout, store, publish = project
    import hephaestus.core.executor.artifact_geometry as geometry
    monkeypatch.setattr(geometry, 'published_source_for', lambda *args, **kwargs: object())
    original = report.run_bundle
    def raced(*args, **kwargs):
        result = original(*args, **kwargs)
        if change == 'rebuild': publish('socket', new_namespace='changed')
        elif change == 'declaration': (layout.checks_dir / 'fit.py').write_text('CHECKS={"fit":lambda m:False}')
        else: layout.part_path('socket').unlink()
        return result
    monkeypatch.setattr(report, 'run_bundle', raced)
    with pytest.raises(SnapshotRejectedError): report.project_check_report(layout, store)


def test_report_has_exact_identity_and_check_bundle(project, monkeypatch):
    layout, store, publish = project
    import hephaestus.core.executor.artifact_geometry as geometry
    monkeypatch.setattr(geometry, 'published_source_for', lambda *args, **kwargs: object())
    before = inputs.project_check_inputs(layout, store)
    result = report.project_check_report(layout, store)
    assert result.input_identity == before.identity
    assert result.file_hashes == before.checks
    assert result.to_json()['input_identity'] == before.identity


def test_parameter_defaults_and_direct_manifest_edit(project):
    layout, store, publish = project
    bundle = {'consumed_hc': {'width': 10}, 'project_params_declaration': {'width': {'default': 10}}}
    publish('socket', **bundle)
    assert not inputs.project_check_inputs(layout, store).fresh
    def bind_effective(value):
        pointer = current_pointer('socket')
        old = store.blobs.read_pointer(pointer)
        data = json.loads(store.blobs.get(old))
        data['result']['audit_hashes']['project_param_state'] = sha256_canonical_json({'width': value})
        store.blobs.cas_swap(pointer, old, store.blobs.put(json.dumps(data).encode()))
    bind_effective(10)
    assert inputs.project_check_inputs(layout, store).fresh
    layout.manifest_path.write_text('name="fixture"\n[params]\nwidth=12\n')
    assert not inputs.project_check_inputs(layout, store).fresh
    bind_effective(12)
    assert inputs.project_check_inputs(layout, store).fresh
    layout.manifest_path.write_text('name="fixture"\n')
    assert not inputs.project_check_inputs(layout, store).fresh
    bind_effective(10)
    layout.globals_path.write_text('# changed globals')
    assert not inputs.project_check_inputs(layout, store).fresh
    # An unaudited legacy consumer is never guessed fresh.
    publish('socket', consumed_hc={'width': 10})
    assert not inputs.project_check_inputs(layout, store).fresh
