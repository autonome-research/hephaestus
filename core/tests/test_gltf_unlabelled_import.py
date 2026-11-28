"""Regression: unlabelled secure mesh imports still have measured solids."""
from types import SimpleNamespace

import pytest
from hephaestus.core.errors import ValidationError
from hephaestus.core.render.gltf_publish import _check_solid_count


def _source(rows: tuple, measured: int | None):
    result = SimpleNamespace(
        geometries=rows,
        metrics=None if measured is None else SimpleNamespace(solids=measured),
    )
    return SimpleNamespace(result=result, source_artifact_ref='artifact:build:sha256:test')


def test_unlabelled_import_uses_measured_worker_solids() -> None:
    _check_solid_count(_source((), 1), 1)
    with pytest.raises(ValidationError, match='declares 1 solid'):
        _check_solid_count(_source((), 1), 2)
    with pytest.raises(ValidationError, match='declares 0 solid'):
        _check_solid_count(_source((), None), 1)


def test_label_partition_and_measured_solids_still_enforced() -> None:
    row = SimpleNamespace(solids=1)
    _check_solid_count(_source((row,), 1), 1)
    with pytest.raises(ValidationError):
        _check_solid_count(_source((row,), 2), 1)
    with pytest.raises(ValidationError):
        _check_solid_count(_source((row,), 1), 2)
