"""Consumed CAM registry bytes must be exactly those named by the digest."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from _g14a import REGISTRIES
from hephaestus.core.errors import ValidationError
from hephaestus.core.registry import DfmIndex, MaterialsIndex, load_registry, merkle_digest
from hephaestus.core.registry._tools import ToolsIndex


@pytest.mark.parametrize(
    "filename", [".hidden.json", "__pycache__/tool.json", "../outside.json", "linked.json"]
)
def test_excluded_or_unconfined_tool_bytes_are_never_consumed(
    tmp_path: Path, filename: str
) -> None:
    root = tmp_path / "tools"
    root.mkdir()
    data = (REGISTRIES / "tools/em_6mm_3fl_carbide.json").read_bytes()
    target = root / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    if filename == "linked.json":
        outside = tmp_path / "outside.json"
        outside.write_bytes(data)
        target.symlink_to(outside)
    else:
        target.write_bytes(data)
    (root / "registry.toml").write_text(
        '[registry]\nname="fixture"\nkind="tools"\nversion="1"\nlicense="Apache-2.0"\n'
        f'[[tools]]\nid="em_6mm_3fl_carbide"\nfile="{filename}"\n'
    )
    registry = load_registry(root, expected_digest=merkle_digest(root))
    with pytest.raises(ValidationError):
        ToolsIndex(registry)


@pytest.mark.parametrize("kind", ["tools", "materials", "dfm"])
def test_index_consumes_frozen_bytes_not_later_edits(tmp_path: Path, kind: str) -> None:
    root = tmp_path / kind
    shutil.copytree(REGISTRIES / kind, root)
    registry = load_registry(root, expected_digest=merkle_digest(root))
    if kind == "tools":
        path = root / "em_6mm_3fl_carbide.json"
        data = json.loads(path.read_text())
        data["diameter_mm"] = 7
        path.write_text(json.dumps(data))
        assert ToolsIndex(registry).get(data["id"]).diameter_mm == 6
    elif kind == "materials":
        path = root / "al-6061.json"
        data = json.loads(path.read_text())
        data["density"] = 1
        path.write_text(json.dumps(data))
        assert MaterialsIndex(registry).get("al-6061").density != 1
    else:
        pack = DfmIndex(registry).get("cnc_mill")
        rule = pack.rules[0]
        original = rule.read_predicate()
        rule.predicate_path.write_text("raise RuntimeError('changed after verification')")
        assert rule.read_predicate() == original
        assert DfmIndex(registry).get("cnc_mill").rules[0].read_predicate() == original


def test_material_machining_cannot_be_mutated_under_its_digest() -> None:
    material = MaterialsIndex(load_registry(REGISTRIES / "materials")).get("al-6061")
    with pytest.raises(TypeError):
        material.machining["min_web_mm"] = 123
