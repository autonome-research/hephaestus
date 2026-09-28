"""Hostile declared CAM numbers are refused before they reach geometry."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _g14a import REGISTRIES
from hephaestus.core.errors import ValidationError
from hephaestus.core.registry import MaterialsIndex, load_registry
from hephaestus.core.registry._tools import parse_tool_record


@pytest.mark.parametrize(
    "field",
    [
        "diameter_mm",
        "flute_length_mm",
        "shank_diameter_mm",
        "overall_length_mm",
        "stickout_mm",
        "corner_radius_mm",
        "max_doc_mm",
        "max_woc_mm",
        "holder.diameter_mm",
        "holder.length_mm",
        "holder.taper_deg",
        "feed.rpm",
        "feed.feed_mm_min",
        "feed.plunge_mm_min",
        "feed.doc_mm",
        "feed.woc_mm",
    ],
)
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf"), -1.0, True, 10**400])
def test_tool_numbers_are_finite_and_in_domain(field: str, value: Any) -> None:
    record = json.loads((REGISTRIES / "tools/em_6mm_3fl_carbide.json").read_text())
    container = record
    key = field
    if field.startswith("holder."):
        container, key = record["holder"], field.split(".")[1]
    elif field.startswith("feed."):
        container, key = record["feeds"][0], field.split(".")[1]
    container[key] = value
    with pytest.raises(ValidationError, match=key):
        parse_tool_record(record, source="hostile fixture")


def test_valid_tool_zeros_remain_valid() -> None:
    record = json.loads((REGISTRIES / "tools/em_6mm_3fl_carbide.json").read_text())
    record["corner_radius_mm"] = 0.0
    record["holder"]["taper_deg"] = 0.0
    parsed = parse_tool_record(record, source="flat cylindrical fixture")
    assert parsed.corner_radius_mm == 0.0
    assert parsed.holder.taper_deg == 0.0


@pytest.mark.parametrize(
    "field",
    ["diameter_mm", "flute_length_mm", "shank_diameter_mm", "overall_length_mm", "stickout_mm"],
)
def test_required_tool_dimensions_cannot_be_zero(field: str) -> None:
    record = json.loads((REGISTRIES / "tools/em_6mm_3fl_carbide.json").read_text())
    record[field] = 0
    with pytest.raises(ValidationError, match=field):
        parse_tool_record(record, source="zero dimension")


@pytest.mark.parametrize(
    "field", ["min_internal_radius_mm", "max_depth_diameter_ratio", "min_web_mm"]
)
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0, True])
def test_material_machining_numbers_are_finite_and_nonnegative(
    tmp_path: Path, field: str, value: Any
) -> None:
    (tmp_path / "registry.toml").write_text(
        '[registry]\nname="fixture"\nkind="materials"\nversion="1"\nlicense="Apache-2.0"\n'
        '[[materials]]\nid="fixture"\n'
    )
    (tmp_path / "fixture.json").write_text(
        json.dumps({"density": 2700, "machining": {field: value}})
    )
    with pytest.raises(ValidationError, match=field):
        MaterialsIndex(load_registry(tmp_path))


def test_zero_material_minimum_is_not_a_nonfinite_or_negative_number(tmp_path: Path) -> None:
    (tmp_path / "registry.toml").write_text(
        '[registry]\nname="fixture"\nkind="materials"\nversion="1"\nlicense="Apache-2.0"\n'
        '[[materials]]\nid="fixture"\n'
    )
    (tmp_path / "fixture.json").write_text(
        json.dumps({"density": 2700, "machining": {"min_internal_radius_mm": 0, "min_web_mm": 0}})
    )
    material = MaterialsIndex(load_registry(tmp_path)).get("fixture")
    assert material is not None
    assert material.machining == {"min_internal_radius_mm": 0.0, "min_web_mm": 0.0}
