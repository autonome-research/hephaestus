# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Scenario 1: dimensioned handle + latch from a registered blueprint file.

The product path under test: ``heph reference add`` registers the dimensioned
blueprint FILE; the deterministic fixture author tool reads the same stored
extraction the ``read_reference`` tool serves and renders part scripts;
``heph build`` builds them; ``heph check`` measures the declared fits;
``heph render`` produces 3D inspection evidence.

Independence: this module parses the blueprint file itself and re-derives
every expected volume/clearance/engagement analytically. It never imports the
author tool's arithmetic — if the tool and this oracle disagree, the test
fails. This is a deterministic regression anchor over explicit dimensions,
not evidence of natural-language interpretation. Printable geometry does not
certify load or material performance.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from _helpers import (
    FIXTURES,
    GCODE_PATTERNS,
    build_part,
    init_project,
    project_cwd,
    run_cli,
)

HANDLE_FIXTURES = FIXTURES / "handle"
BLUEPRINT = HANDLE_FIXTURES / "blueprint-handle-v1.md"
UNDERSPECIFIED = HANDLE_FIXTURES / "blueprint-handle-underspecified.md"


def blueprint_dims(path: Path) -> dict[str, float]:
    """This test's OWN parse of the blueprint dimension table."""
    dims: dict[str, float] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 2 or cells[0] in ("key", "") or set(cells[0]) <= {"-", ":"}:
            continue
        dims[cells[0]] = float(cells[1])
    return dims


def analytic_handle_volume(d: dict[str, float]) -> float:
    """Hub-minus-bore plus lever-minus-embed plus pin-minus-embed (mm^3).

    The lever starts at the bore wall (x = hub_bore/2), so the lever/hub
    overlap is exactly ``(hub_size - hub_bore)/2 x lever section``; the pin
    embeds ``latch_pin_embed`` into the hub's solid annulus.
    """
    hub = d["hub_size"] ** 2 * d["hub_height"]
    bore = d["hub_bore"] ** 2 * d["hub_height"]
    lever = d["lever_length"] * d["lever_width"] * d["lever_height"]
    overlap = (d["hub_size"] - d["hub_bore"]) / 2.0 * d["lever_width"] * d["lever_height"]
    pin_r = d["latch_pin_diameter"] / 2.0
    pin = math.pi * pin_r**2 * (d["latch_pin_reach"] + d["latch_pin_embed"])
    embed = math.pi * pin_r**2 * d["latch_pin_embed"]
    return hub - bore + lever - overlap + pin - embed


def analytic_expectations(d: dict[str, float]) -> dict[str, float]:
    """Every number the scenario asserts, from the blueprint alone."""
    return {
        "handle_volume_mm3": analytic_handle_volume(d),
        "handle_bbox": (  # not a float; unpacked by the caller
            d["hub_bore"] / 2.0 + d["lever_length"] + d["hub_size"] / 2.0,
            d["hub_size"],
            d["latch_pin_reach"] + d["hub_height"],
        ),
        "socket_volume_mm3": d["socket_block"] ** 2 * d["socket_height"]
        - math.pi * (d["latch_socket_diameter"] / 2.0) ** 2 * d["latch_socket_depth"],
        "spindle_volume_mm3": d["spindle_section"] ** 2 * d["spindle_length"],
        "spindle_clearance_mm": (d["hub_bore"] - d["spindle_section"]) / 2.0,
        "pin_clearance_mm": (d["latch_socket_diameter"] - d["latch_pin_diameter"]) / 2.0,
        "pin_tip_clearance_mm": d["socket_standoff"]
        + d["latch_socket_depth"]
        - d["latch_pin_reach"],
    }


def test_dimensioned_blueprint_builds_and_measures(tmp_path: Path) -> None:
    """Full headless lane: reference file -> authored parts -> measured fits."""
    import author_handle

    dims = blueprint_dims(BLUEPRINT)
    expect = analytic_expectations(dims)

    root = init_project(tmp_path / "proj")
    with project_cwd(root):
        code, out, err = run_cli(
            "reference", "add", str(BLUEPRINT), "--name", "handle-blueprint", "--json"
        )
    assert code == 0, err
    entry = json.loads(out)
    assert entry["kind"] == "document"
    assert entry["mime_type"] == "text/markdown"

    # Deterministic authoring from the registered reference (real registry read).
    scripts = author_handle.author(root, reference_name="handle-blueprint")
    assert sorted(scripts) == [
        "checks/handle_fit.py",
        "parts/handle.py",
        "parts/latch_socket.py",
        "parts/spindle.py",
    ]
    # Provenance: every rendered file names the registered reference's hash.
    for content in scripts.values():
        assert entry["sha256"] in content

    builds = {part: build_part(root, part) for part in ("spindle", "handle", "latch_socket")}

    # Independent analytic geometry oracle against build metrics.
    handle_metrics = builds["handle"]["metrics"]
    assert handle_metrics["volume_mm3"] == pytest.approx(expect["handle_volume_mm3"], abs=1e-6)
    assert handle_metrics["bbox_mm"] == pytest.approx(expect["handle_bbox"], abs=1e-9)
    assert handle_metrics["sealed"] is True
    assert builds["spindle"]["metrics"]["volume_mm3"] == pytest.approx(
        expect["spindle_volume_mm3"], abs=1e-9
    )
    assert builds["latch_socket"]["metrics"]["volume_mm3"] == pytest.approx(
        expect["socket_volume_mm3"], abs=1e-6
    )
    # Part-scope CHECKS ran on the build and passed.
    assert builds["handle"]["checks"]["envelope_within_blueprint"]["pass"] is True
    assert builds["handle"]["checks"]["manifold"]["pass"] is True

    # Cross-part measured fits through `heph check`.
    with project_cwd(root):
        code, out, err = run_cli("check", "--json")
    assert code == 0, err
    report = json.loads(out)
    checks = report["checks"]
    expected_checks = {
        "handle_fit:spindle_hub_radial_clearance": expect["spindle_clearance_mm"],
        "handle_fit:pin_socket_radial_clearance": expect["pin_clearance_mm"],
        "handle_fit:pin_tip_clearance": expect["pin_tip_clearance_mm"],
        "handle_fit:spindle_does_not_foul_handle": 0.0,
        "handle_fit:handle_does_not_foul_socket": 0.0,
        "handle_fit:spindle_does_not_foul_socket": 0.0,
    }
    for name, expected in expected_checks.items():
        outcome = checks[name]
        assert outcome["pass"] is True, f"{name}: {outcome}"
        assert outcome["measured"] == pytest.approx(expected, abs=1e-6)

    # The check surface prints no machine-program text.
    blob = json.dumps(report)
    for pattern in GCODE_PATTERNS:
        assert pattern not in blob

    # 3D inspection evidence through the real render verb.
    with project_cwd(root):
        code, out, err = run_cli("render", "handle", "--out", "render", "--json")
    assert code == 0, err
    render = json.loads(out)
    assert render["status"] == "ok"
    images = render["images"]
    assert images, "no views rendered"
    for image in images:
        png = root / image["file"]
        assert png.is_file() and png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert str(image["render_artifact_ref"]).startswith("artifact:render:sha256:")


def test_underspecified_blueprint_refuses_and_writes_nothing(tmp_path: Path) -> None:
    """Missing compatibility dimensions -> named needs-information refusal."""
    import author_handle

    root = init_project(tmp_path / "proj")
    with project_cwd(root):
        code, _out, err = run_cli(
            "reference", "add", str(UNDERSPECIFIED), "--name", "handle-blueprint"
        )
    assert code == 0, err

    with pytest.raises(author_handle.MissingDimensionsError) as caught:
        author_handle.author(root, reference_name="handle-blueprint")
    assert set(caught.value.missing) == {"latch_socket_diameter", "latch_socket_depth"}
    # Nothing was fabricated: no scenario part scripts exist.
    for relative in ("handle", "spindle", "latch_socket"):
        assert not (root / "parts" / f"{relative}.py").exists()
    assert not (root / "checks" / "handle_fit.py").exists()

    # The CLI form of the author tool reports the same refusal (exit 1).
    import subprocess

    completed = subprocess.run(
        [
            sys_executable(),
            str(HANDLE_FIXTURES / "author_handle.py"),
            str(root),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "missing_dimensions" in completed.stderr
    assert "latch_socket_diameter" in completed.stderr
    assert "latch_socket_depth" in completed.stderr


def sys_executable() -> str:
    import sys

    return sys.executable


def test_incompatible_reference_inputs_are_refused(tmp_path: Path) -> None:
    """Unsupported suffix and magic-mismatched payload are named refusals."""
    root = init_project(tmp_path / "proj")
    weird = tmp_path / "notes.docx"
    weird.write_bytes(b"PK\x03\x04 not a real docx")
    with project_cwd(root):
        code, _out, err = run_cli("reference", "add", str(weird))
    assert code == 1
    assert "unsupported extension" in err

    fake_png = tmp_path / "fake.png"
    fake_png.write_bytes(b"this is not a png")
    with project_cwd(root):
        code, _out, err = run_cli("reference", "add", str(fake_png))
    assert code == 1
    assert "png" in err.lower()

    # The registry carries nothing after the refusals.
    with project_cwd(root):
        code, out, err = run_cli("reference", "list", "--json")
    assert code == 0, err
    assert json.loads(out)["references"] == []
