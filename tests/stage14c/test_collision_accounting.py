# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0

"""C12: heterogeneous tool bodies retain truthful counted collision work."""

from __future__ import annotations

import json
import shutil
from collections import Counter
from typing import Any

import pytest
from _g14c import (
    CLAMPBAR_SRC,
    REGISTRIES,
    SIMPART_SRC,
    build_part,
    declare_drill_setup,
    drill_op,
    make_project,
)
from hephaestus.core import cam_check
from hephaestus.core.machining import generate_setup, resolve_setup
from hephaestus.core.project_store.cam import CamState
from hephaestus.core.project_store.layout import open_store
from hephaestus.core.registry import merkle_digest
from hephaestus.core.registry._pins import RegistryPin, read_pins, write_pins


@pytest.fixture
def heterogeneous_project(tmp_path: Any) -> Any:
    source = SIMPART_SRC.replace(
        "cyls = body.faces()",
        "body = body - Pos(22.0,10.0,4.0) * Cylinder(radius=2.5,height=4.0)\ncyls = body.faces()",
    ).replace(
        'tag(cyls[0], "drill_a")',
        "cyls = sorted(cyls, key=lambda f: f.center().X)\n"
        'tag(cyls[0], "drill_a")\n'
        'tag(cyls[1], "drill_b")',
    )
    layout = make_project(tmp_path / "heterogeneous", {"simpart": source, "clampbar": CLAMPBAR_SRC})
    with open_store(layout) as store:
        yield layout, store


def test_heterogeneous_tool_orders_report_weighted_35_and_40(
    heterogeneous_project: Any,
) -> None:
    layout, store = heterogeneous_project
    local = layout.root / "local-tools"
    shutil.copytree(REGISTRIES / "tools", local)
    tool = json.loads((local / "drill_5mm_hss.json").read_text(encoding="utf-8"))
    tool["id"] = "drill_5mm_noshank"
    tool["stickout_mm"] = tool["flute_length_mm"]
    (local / "drill_5mm_noshank.json").write_text(json.dumps(tool), encoding="utf-8")
    manifest = local / "registry.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8")
        + '\n[[tools]]\nid = "drill_5mm_noshank"\nfile = "drill_5mm_noshank.json"\n',
        encoding="utf-8",
    )
    pins = read_pins(layout.root)
    pins["tools"] = RegistryPin("tools", "local-tools", merkle_digest(local))
    write_pins(layout.root, pins)
    for part in layout.part_names():
        build_part(layout, store, part)
    cam = CamState(layout, store)
    declare_drill_setup(cam)
    cam.operations.declare(drill_op(tag="drill_b", id="op-b", tool="drill_5mm_noshank"))

    for swapped, expected in ((False, 35), (True, 40)):
        if swapped:
            cam.operations.update(
                "op-drill",
                {"tool": "drill_5mm_noshank"},
                reason="reverse heterogeneous body count",
            )
            cam.operations.update(
                "op-b",
                {"tool": "drill_5mm_hss"},
                reason="reverse heterogeneous body count",
            )
        states, resolver, _, registries = cam_check._capture(layout, store, layout.store_root)
        resolved = resolve_setup(
            layout,
            store,
            "s-op1",
            resolver=resolver,
            states=states,
            tools=registries.tools,
            materials=registries.materials,
        )
        program, trip = cam_check._parsed_program(
            generate_setup(resolved), cam_check.REFERENCE_POST
        )
        assert trip is not None and trip.verdict == "round_trip_identical"
        sampled = cam_check._collision_grid(resolved, program)[::8]
        samples = Counter(op_id for op_id, _move, _point in sampled)
        bodies = {
            operation.entry.id: 1 + int(operation.tool.stickout_mm > operation.tool.flute_length_mm)
            for operation in resolved.operations
        }
        weighted_oracle = sum(samples[op_id] * bodies[op_id] for op_id in samples)
        assert weighted_oracle == expected

        collision = cam_check.check_setup(
            layout, store, "s-op1", simulate=False
        ).collision.to_json()
        assert collision["booleans_evaluated"] == expected
        assert collision["potential_booleans"] == expected
        assert collision["checked_bodies"] == ["shank", "holder"]
        if not swapped:
            scene = cam_check.resolve_scene(resolved, resolved.fixture, resolver)
            doubled_scene = (
                scene[0],
                cam_check.SceneBody(name=f"{scene[0].name}:copy", shape=scene[0].shape),
            )
            doubled = cam_check.collision_check(
                resolved, program, doubled_scene, subsample=8
            ).to_json()
            assert doubled["potential_booleans"] == expected * 2
            assert doubled["booleans_evaluated"] == expected * 2
        by_operation = {item["operation"]: item for item in collision["work_by_operation"]}
        assert set(by_operation) == {"op-drill", "op-b"}
        for op_id in samples:
            assert by_operation[op_id]["samples_evaluated"] == samples[op_id]
            assert len(by_operation[op_id]["checked_bodies"]) == bodies[op_id]
            assert by_operation[op_id]["potential_booleans"] == samples[op_id] * bodies[op_id]
            assert by_operation[op_id]["booleans_evaluated"] == samples[op_id] * bodies[op_id]


def test_collision_refusal_separates_completed_calls_from_potential_work(
    bench_copy: Any,
) -> None:
    layout, store = bench_copy
    declare_drill_setup(CamState(layout, store))
    status = cam_check.check_setup(
        layout,
        store,
        "s-op1",
        simulate=False,
        fault={"collision_overlap": float("nan")},
    )
    assert status.collision is not None
    collision = status.collision.to_json()
    assert collision["state"] == "unresolvable"
    assert collision["booleans_evaluated"] == 1
    assert collision["potential_booleans"] > collision["booleans_evaluated"]
    assert (
        sum(item["booleans_evaluated"] for item in collision["work_by_operation"])
        == collision["booleans_evaluated"]
    )
    assert (
        sum(item["potential_booleans"] for item in collision["work_by_operation"])
        == collision["potential_booleans"]
    )
