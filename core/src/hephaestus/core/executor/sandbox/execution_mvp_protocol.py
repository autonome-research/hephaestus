# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Closed, bounded execution-MVP wire format. No worker-selected paths."""

from __future__ import annotations

import base64
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from typing import Any

PROTOCOL = "heph-execution-mvp-2-no-emission"
INPUT_MAX = 4096
OUTPUT_MAX = 1024 * 1024
ERROR_MAX = 65536


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def decode(data: bytes) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    obj = json.loads(
        data,
        object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")),
    )
    if type(obj) is not dict:
        raise ValueError("expected object")
    return obj


@dataclass(frozen=True)
class Profile:
    memory: int = 256 * 1024 * 1024
    tasks: int = 32
    seconds: int = 15
    cpu_percent: int = 100

    def validate(self) -> None:
        for value, low, high in (
            (self.memory, 32 * 1024 * 1024, 1024**3),
            (self.tasks, 8, 256),
            (self.seconds, 2, 60),
            (self.cpu_percent, 1, 200),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError("profile outside bounded MVP range")


def geometry(data: bytes) -> dict[str, Any]:
    if len(data) > INPUT_MAX:
        raise ValueError("input exceeds 4096 bytes")
    obj = decode(data)
    if set(obj) != {"width_mm", "height_mm", "depth_mm", "feed_mm_min"}:
        raise ValueError("input must contain width_mm, height_mm, depth_mm, feed_mm_min only")
    for key, value in obj.items():
        # Range-check integers before isfinite's float conversion can overflow.
        if type(value) not in (int, float) or not 0 < value <= 1000 or not math.isfinite(value):
            raise ValueError(f"invalid finite dimension/feed: {key}")
    return obj


def request(data: bytes, job: str, profile: Profile, source_sha256: str) -> dict[str, Any]:
    geometry(data)
    profile.validate()
    config = asdict(profile)
    return {
        "binding": {
            "protocol": PROTOCOL,
            "job": job,
            "input_sha256": digest(data),
            "config_sha256": digest(canonical(config)),
            "source_sha256": source_sha256,
        },
        "config": config,
        "input_b64": base64.b64encode(data).decode("ascii"),
    }


def validate_result(
    data: bytes, binding: dict[str, Any], input_data: bytes | None = None
) -> dict[str, Any]:
    if not data or len(data) > OUTPUT_MAX:
        raise ValueError("empty/oversized result")
    obj = decode(data)
    if canonical(obj) != data or set(obj) != {"binding", "result"} or obj["binding"] != binding:
        raise ValueError("noncanonical, unexpected fields or binding mismatch")
    result = obj["result"]
    if type(result) is not dict or set(result) != {
        "program_sha256",
        "moves",
        "round_trip",
        "geometry",
        "verification_scope",
    }:
        raise ValueError("unexpected result schema (paths are forbidden)")
    program_hash = result["program_sha256"]
    if (
        type(program_hash) is not str
        or len(program_hash) != 64
        or any(c not in "0123456789abcdef" for c in program_hash)
    ):
        raise ValueError("invalid program digest")
    if result["verification_scope"] != "pure_rectangle_round_trip_only":
        raise ValueError("unsupported verification scope")
    if type(result["moves"]) is not int or not 1 <= result["moves"] <= 512:
        raise ValueError("invalid move count")
    if result["round_trip"] != "round_trip_identical":
        raise ValueError("CAM round trip failed")
    if input_data is None:
        raise ValueError("frozen input required")
    g = geometry(input_data)
    if digest(input_data) != binding["input_sha256"]:
        raise ValueError("host input binding mismatch")

    # Independent analytic oracle for this deliberately narrow seven-move
    # rectangle fixture, not a second general CAM implementation. RAM only.
    def number(value: float) -> str:
        text = f"{round(value, 6):.6f}".rstrip("0").rstrip(".")
        return "0" if text in ("", "-0") else text

    w, h, z = (
        number(g[k] * sign) for k, sign in (("width_mm", 1), ("height_mm", 1), ("depth_mm", -1))
    )
    plunge, feed = number(g["feed_mm_min"] / 2), number(g["feed_mm_min"])
    expected = (
        "(execution-mvp-not-machining-approved)\nG0 X0 Y0 Z5\n"
        f"G1 X0 Y0 Z{z} F{plunge}\nG1 X{w} Y0 Z{z}"
        + (f" F{feed}" if feed != plunge else "")
        + f"\nG1 X{w} Y{h} Z{z}\nG1 X0 Y{h} Z{z}\nG1 X0 Y0 Z{z}\nG0 X0 Y0 Z5\n"
    )
    if program_hash != digest(expected.encode("ascii")) or result["moves"] != 7:
        raise ValueError("program digest does not match the frozen rectangle geometry")
    if canonical(result["geometry"]) != canonical(g):
        raise ValueError("summary does not match the frozen rectangle geometry")
    return obj
