"""Detached native CAM computation; all input bytes frozen, all text stays in RAM."""

from __future__ import annotations

import base64
import os
import sys
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, "/native-site")
sys.path.insert(0, "/app")

from hephaestus.core.executor.sandbox.execution_mvp_protocol import canonical, decode, digest
from hephaestus.core.executor.sandbox.native_cam_input import EPOCH_MAX, FrozenStore, validate


def compute(req: dict[str, Any]) -> dict[str, Any]:
    descriptor = decode(base64.b64decode(req["input_b64"], validate=True))
    if digest(base64.b64decode(req["input_b64"])) != req["binding"]["input_sha256"]:
        raise ValueError("binding")
    data = Path("/input/epoch.json").read_bytes()
    if len(data) > EPOCH_MAX or digest(data) != descriptor["epoch_sha256"]:
        raise ValueError("epoch binding")
    epoch = validate(data)
    from hephaestus.core import cam_check as cam
    from hephaestus.core.project_store.cam import OperationEntry, SetupEntry
    from hephaestus.core.project_store.cam_snapshot import restore
    from hephaestus.core.project_store.layout import ProjectLayout, parse_manifest
    from hephaestus.geom.step_io import quiet_messenger

    quiet_messenger()
    store: Any = FrozenStore(epoch["blobs"])  # Read-only, deliberately no write/projection API.
    # No project directory is mounted. Captured code uses only the supplied
    # ledgers/registries and the resolver; any accidental live read must fail.
    config = store.blobs.get(epoch["input_refs"]["config"]).decode()
    layout = ProjectLayout(Path("/unavailable-project"), parse_manifest(config))
    states, registries = restore(layout, store, epoch["input_refs"])
    active = {entry.id for entry in states["setup"].active}
    if not set(epoch["setup_ids"]) <= active:
        raise ValueError("setup census")
    # Private immutable engine seams, intentionally reused rather than duplicated.
    publisher: Any = None
    resolver = cam._PinnedResolver(  # pyright: ignore[reportPrivateUsage]
        layout,
        store,
        publisher,
        Path("/tmp"),
        pinned=epoch["input_refs"]["parts"],
        snapshot_ref=descriptor["epoch_sha256"],
        states=states,
        registries=registries,
        input_refs=epoch["input_refs"],
    )
    rows = []
    for setup in epoch["setup_ids"]:
        status = cam._check_captured_setup(  # pyright: ignore[reportPrivateUsage]
            layout,
            store,
            setup,
            resolver=resolver,
            scratch=Path("/tmp"),
            collision_subsample=epoch["collision_subsample"],
            timeout_s=120,
            _contained=True,
        )
        # Incomplete/refused native work is not a successful partial result.
        if (
            status.state != "checked"
            or status.refusals
            or any(
                x is None
                for x in (status.coverage, status.round_trip, status.simulation, status.collision)
            )
        ):
            raise ValueError("native_check_incomplete")
        assert status.coverage is not None and status.round_trip is not None
        simulation, collision = status.simulation, status.collision
        assert simulation is not None and collision is not None
        if collision.state != "checked":
            raise ValueError("native_scene_incomplete")
        from hephaestus.core.executor.sandbox.native_cam_coverage import pack, relevant_parts

        setup_entry = states["setup"].by_id[setup]
        if not isinstance(setup_entry, SetupEntry):
            raise ValueError("native setup type")
        stock = states["stock"].by_id[setup_entry.stock]
        ops = [
            op
            for op in states["operation"].active
            if isinstance(op, OperationEntry) and op.setup == setup
        ]
        coverage_details = pack(status.coverage, resolver, relevant_parts(stock, ops))
        rows.append(
            {
                "setup": setup,
                "program_sha256": status.records["program_sha256"],
                "coverage": status.coverage.verdict,
                "coverage_counts": {
                    "covered": len(status.coverage.covered),
                    "uncovered": len(status.coverage.uncovered),
                    "occlusions": len(status.coverage.occlusions),
                },
                "coverage_details": coverage_details,
                "collision_details": [dict(event) for event in collision.events],
                "round_trip": status.round_trip.verdict,
                "moves": status.round_trip.moves,
                "parsed_moves": status.round_trip.parsed_moves,
                "simulation": {
                    key: simulation.to_json()[key]
                    for key in (
                        "verdict",
                        "a_only_mm3",
                        "b_only_mm3",
                        "common_mm3",
                        "max_deviation_mm",
                        "samples_evaluated",
                        "min_resolvable_mm3",
                        "min_resolvable_inputs",
                        "budgets",
                        "per_op",
                    )
                },
                "collision": {
                    key: collision.to_json()[key]
                    for key in (
                        "verdict",
                        "samples_evaluated",
                        "subsample",
                        "booleans_evaluated",
                        "potential_booleans",
                        "work_by_operation",
                        "checked_bodies",
                        "scene",
                        "not_checked",
                        "in_process_stock_not_modelled",
                    )
                },
                "collision_events": len(collision.events),
                "max_overlap_mm3": max(
                    (float(cast("float", event["overlap_mm3"])) for event in collision.events),
                    default=0.0,
                ),
                "blocking": bool(status.blocking()),
            }
        )
    return {
        "binding": req["binding"],
        "result": {
            "epoch_sha256": descriptor["epoch_sha256"],
            "scope": "native_sampled_evidence_only",
            "setups": rows,
        },
    }


def main() -> None:
    req = decode(sys.stdin.buffer.read(8193))
    # Native libraries may write diagnostics to either fd. Never send those to
    # persisted streams: hold only the closed canonical summary output channel.
    result_fd = os.dup(1)
    null = os.open("/dev/null", os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)
    os.close(null)
    try:
        result = canonical(compute(req))
        if len(result) > 1024**2:
            raise ValueError("result cap")
        with os.fdopen(result_fd, "wb") as out:
            out.write(result)
    except BaseException:
        os.close(result_fd)
        os._exit(2)  # No exception repr, traceback, parser input or native stderr.


if __name__ == "__main__":
    main()
