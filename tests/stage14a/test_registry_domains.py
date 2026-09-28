"""Malformed or ambiguous physical data never becomes CAM provenance."""

import json
from pathlib import Path

import pytest
from _g14a import REGISTRIES
from hephaestus.core.errors import ValidationError
from hephaestus.core.registry import MaterialsIndex, load_registry
from hephaestus.core.registry._dfm import load_pack
from hephaestus.core.registry._tools import parse_tool_record


@pytest.mark.parametrize(
    "patch",
    [
        {"flutes": -1},
        {"flutes": 0},
        {"kind": "unknown"},
        {"corner_radius_mm": 4},
        {"stickout_mm": 10},
        {"overall_length_mm": 21},
        {"max_doc_mm": 30},
        {"max_woc_mm": 7},
    ],
)
def test_inconsistent_tool_geometry_is_refused(patch) -> None:
    data = json.loads((REGISTRIES / "tools/em_6mm_3fl_carbide.json").read_text())
    data.update(patch)
    with pytest.raises(ValidationError):
        parse_tool_record(data, source="inconsistent tool")


@pytest.mark.parametrize(
    "mutation", ["blank_source", "duplicate", "unknown_op", "holder_shape", "holder_taper"]
)
def test_ambiguous_feed_or_unmodelled_holder_is_refused(mutation) -> None:
    data = json.loads((REGISTRIES / "tools/em_6mm_3fl_carbide.json").read_text())
    if mutation == "blank_source":
        data["feeds"][0]["source"] = "  \n"
    elif mutation == "duplicate":
        data["feeds"].append(data["feeds"][0])
    elif mutation == "unknown_op":
        data["feeds"][0]["op"] = "surfacing"
    elif mutation == "holder_shape":
        data["holder"]["envelope"] = "cone"
    else:
        data["holder"]["taper_deg"] = 5
    with pytest.raises(ValidationError):
        parse_tool_record(data, source="ambiguous tool")


@pytest.mark.parametrize(
    "patch",
    [
        {"density": float("nan")},
        {"density": float("inf")},
        {"density": 0},
        {"density": -1},
        {"density": 10**400},
        {"id": "different"},
        {"thicknesses": [True]},
        {"thicknesses": [0]},
        {"thicknesses": [float("inf")]},
        {"thicknesses": [10**400]},
    ],
)
def test_material_identity_and_physical_numbers_are_refused(tmp_path: Path, patch) -> None:
    (tmp_path / "registry.toml").write_text(
        '[registry]\nname="test"\nkind="materials"\nversion="1"\nlicense="Apache-2.0"\n'
        '[[materials]]\nid="test"\n'
    )
    (tmp_path / "test.json").write_text(json.dumps({"density": 2700, **patch}))
    with pytest.raises(ValidationError):
        MaterialsIndex(load_registry(tmp_path))


@pytest.mark.parametrize(
    "name,value",
    [
        ("tool_diameter_mm", 0),
        ("tool_diameter_mm", -1),
        ("max_depth_diameter_ratio", 0),
        ("max_bore_aspect", -1),
        ("approach_axis_tol_deg", 91),
        ("min_web_mm", -1),
    ],
)
@pytest.mark.parametrize("process", ["cnc_mill", "cnc_router"])
def test_machining_pack_parameter_domains(tmp_path: Path, name, value, process) -> None:
    (tmp_path / "pack.toml").write_text(
        f'[pack]\nprocess="{process}"\nversion="1"\n[params]\n{name}={value}\n'
    )
    with pytest.raises(ValidationError, match=name):
        load_pack(tmp_path)


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "{ value = nan }"])
def test_dfm_parameter_finiteness_is_enforced(tmp_path: Path, value: str) -> None:
    (tmp_path / "pack.toml").write_text(
        '[pack]\nprocess="cnc_mill"\nversion="1"\n[params]\nlimit=' + value + "\n"
    )
    with pytest.raises(ValidationError, match="finite"):
        load_pack(tmp_path)
