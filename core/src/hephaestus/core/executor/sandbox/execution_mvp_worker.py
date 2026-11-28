# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Detached worker using exact existing pure CAM modules, not native geometry."""

from __future__ import annotations

import base64
import sys
from typing import Any

# -I disables environment and cwd imports; this is the sole frozen source root.
sys.path.insert(0, "/app")
from execution_mvp_protocol import canonical, decode, digest, geometry
from hephaestus.core.cam_text import CamPost, emit_program, round_trip
from hephaestus.geom.toolpath import MoveList, profile_moves


def compute(req: dict[str, Any]) -> dict[str, Any]:
    data = base64.b64decode(req["input_b64"], validate=True)
    if digest(data) != req["binding"]["input_sha256"]:
        raise ValueError("input digest mismatch")
    g = geometry(data)
    w, h = g["width_mm"], g["height_mm"]
    moves = MoveList(
        profile_moves(
            ((0, 0), (w, 0), (w, h), (0, h)),
            z_mm=-g["depth_mm"],
            safe_z_mm=5,
            tab_count=0,
            tab_width_mm=0,
            tab_top_z_mm=0,
            feed_mm_min=g["feed_mm_min"],
            plunge_mm_min=g["feed_mm_min"] / 2,
            feed_source="authored-mvp-fixture",
            op_id="rectangle",
        )
    )
    post = CamPost("execution-mvp-not-machining-approved")
    program = emit_program(moves, post)
    report = round_trip(moves, post)
    return {
        "binding": req["binding"],
        "result": {
            "geometry": g,
            "verification_scope": "pure_rectangle_round_trip_only",
            "program_sha256": digest(program),
            "moves": len(moves.moves),
            "round_trip": report.verdict,
        },
    }


def main() -> None:
    req = decode(sys.stdin.buffer.read(16385))
    sys.stdout.buffer.write(canonical(compute(req)))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        # Exceptions can contain parser input. Never serialize them or a traceback.
        sys.stderr.write("worker_refused\n")
        raise SystemExit(2) from None
