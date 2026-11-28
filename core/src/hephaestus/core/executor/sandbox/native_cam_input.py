"""Bounded immutable CAM input closure. No native imports, CURRENT fallback or pickle."""

from __future__ import annotations

import base64
import os
import re
import stat
from pathlib import Path
from typing import Any, cast

from .execution_mvp_protocol import canonical, decode, digest

EPOCH_MAX = 32 * 1024**2
BLOB_MAX = 8 * 1024**2
BLOBS_MAX = 256
KINDS = {"setup", "stock", "fixture", "wcs", "operation"}


def read_regular(path: Path, maximum: int) -> bytes:
    """Bound bytes before allocation; no symlink, FIFO or device inputs."""
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError("native input requires bounded regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(maximum + 1)
        after = os.fstat(fd)
        if len(data) > maximum or (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        ):
            raise ValueError("native input changed during capture")
        return data
    finally:
        os.close(fd)


def blob_of(ref: str) -> str:
    if type(ref) is not str or not re.fullmatch(r"(?:artifact:[a-z_-]+:)?sha256:[0-9a-f]{64}", ref):
        raise ValueError("invalid captured reference")
    return "sha256:" + ref.rsplit(":", 1)[1]


class FrozenBlobs:
    def __init__(self, packed: dict[str, str]):
        self._data = {}
        for key, text in packed.items():
            if blob_of(key) != key or type(text) is not str or len(text) > BLOB_MAX * 2:
                raise ValueError("invalid captured blob")
            data = base64.b64decode(text, validate=True)
            if len(data) > BLOB_MAX or "sha256:" + digest(data) != key:
                raise ValueError("captured blob digest mismatch")
            self._data[key] = data

    def get(self, key: str) -> bytes:
        # Missing/corrupt-present is always fatal; no live-store resolution.
        return self._data[key]

    def has(self, key: str) -> bool:
        return key in self._data


class FrozenStore:
    def __init__(self, packed: dict[str, str]):
        self.blobs = FrozenBlobs(packed)


def validate(data: bytes) -> dict[str, Any]:
    if not data or len(data) > EPOCH_MAX:
        raise ValueError("native epoch byte cap")
    epoch = decode(data)
    if (
        canonical(epoch) != data
        or set(epoch)
        != {
            "version",
            "input_refs",
            "blobs",
            "setup_ids",
            "collision_subsample",
            "post",
            "historical",
        }
        or epoch["version"] != 1
        or type(epoch["version"]) is not int
    ):
        raise ValueError("invalid native epoch schema")
    refs = epoch["input_refs"]
    if type(refs) is not dict or set(refs) != {
        "config",
        "config_path",
        "pointers",
        "declarations",
        "registries",
        "parts",
    }:
        raise ValueError("incomplete native input binding")
    if type(epoch["historical"]) is not bool:
        raise ValueError("invalid historical flag")
    if type(epoch["collision_subsample"]) is not int or not 1 <= epoch["collision_subsample"] <= 8:
        raise ValueError("invalid collision sample rate")
    if type(epoch["blobs"]) is not dict or not 1 <= len(epoch["blobs"]) <= BLOBS_MAX:
        raise ValueError("native blob count cap")
    store = FrozenStore(epoch["blobs"])
    required = {blob_of(refs[key]) for key in ("config", "registries")}
    if set(refs["declarations"]) != KINDS or set(refs["pointers"]) != KINDS:
        raise ValueError("incomplete declaration census")
    # Compare against the engine's constants, not inferred path strings.
    from hephaestus.core.project_store.cam import (
        FixtureSet,
        OperationSet,
        SetupSet,
        StockSet,
        WcsSet,
    )

    expected_pointers = {
        ledger.KIND_LABEL: ledger.POINTER
        for ledger in (SetupSet, StockSet, FixtureSet, WcsSet, OperationSet)
    }
    if refs["pointers"] != expected_pointers:
        raise ValueError("declaration pointer binding mismatch")
    for ref in refs["declarations"].values():
        if ref is not None:
            required.add(blob_of(ref))
            ledger = decode(store.blobs.get(ref))
            entries = ledger.get("entries")
            if (
                type(entries) is not list
                or len(entries) > 1024
                or any(type(e) is not dict for e in entries)
            ):
                raise ValueError("invalid ledger census")
            ids = [e.get("id") for e in entries]
            if any(type(i) is not str for i in ids) or len(set(ids)) != len(ids):
                raise ValueError("invalid ledger identity census")
            change = ledger.get("change")
            if type(change) is dict and change.get("kind") in ("declare", "update"):
                patch = change.get("patch")
                matches = [entry for entry in entries if entry["id"] == change.get("id")]
                if (
                    type(patch) is not dict
                    or len(matches) != 1
                    or any(matches[0].get(key) != value for key, value in patch.items())
                ):
                    raise ValueError("native ledger audit/active generation mismatch")
    if type(refs["parts"]) is not dict or not 1 <= len(refs["parts"]) <= 64:
        raise ValueError("part census cap")
    for name, part in refs["parts"].items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", name) or type(part) is not dict:
            raise ValueError("invalid captured part")
        if not part:
            continue  # Explicitly captured missing build; never filled from CURRENT.
        if set(part) != {"artifact_ref", "bundle_ref"}:
            raise ValueError("incomplete part binding")
        required.update(blob_of(part[key]) for key in part)
        bundle = decode(store.blobs.get(blob_of(part["bundle_ref"])))
        result = bundle["result"]
        if result["artifact_ref"] != part["artifact_ref"] or result["status"] != "ok":
            raise ValueError("bundle/native artifact mismatch")
        index = bundle.get("geometry_index")
        if (
            type(index) is not dict
            or set(index) != {"labels", "bindings", "tags"}
            or type(index["tags"]) is not list
        ):
            raise ValueError("captured geometry namespace missing/corrupt")
        if any(type(tag) is not str for tag in index["tags"]):
            raise ValueError("invalid captured tags")
        source_map = result.get("source_map_ref")
        if index["tags"] and source_map is None:
            raise ValueError("captured tag placements missing")
        if source_map is not None:
            required.add(blob_of(source_map))
            decode(store.blobs.get(blob_of(source_map)))
    if set(epoch["blobs"]) != required:
        raise ValueError("incomplete or extraneous native dependency closure")
    setup_blob = refs["declarations"]["setup"]
    entries = [] if setup_blob is None else decode(store.blobs.get(setup_blob))["entries"]
    # Ledger parsing is repeated by the native engine; here bound the transport.
    if type(entries) is not list or len(entries) > 32:
        raise ValueError("setup census cap")
    ids = epoch["setup_ids"]
    if (
        type(ids) is not list
        or not 1 <= len(ids) <= 32
        or any(type(i) is not str for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("invalid selected setup census")
    for value in ids:
        if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
            raise ValueError("invalid selected setup id")
    if epoch["post"] != {"id": "ref_linear_ij", "decimals": 6}:
        raise ValueError("unsupported native reference post")
    return epoch


def capture(
    layout: Any,
    store: Any,
    setup_ids: list[str] | None = None,
    *,
    collision_subsample: int = 8,
    captured: Any = None,
    historical: bool = False,
) -> bytes:
    """Capture under existing config/part locks, then hash every referenced blob.

    Caller retains the resolver and revalidates freshness before publication;
    this transport supplies immutable computation, never current authority.
    """
    from hephaestus.core.cam_check import _capture  # pyright: ignore[reportPrivateUsage]
    # Deliberate reuse of the engine's locked epoch capture, not another authority.

    def required_blob(store: Any, ref: str) -> bytes:
        data = read_regular(store.blobs.path_for(ref), BLOB_MAX)
        if "sha256:" + digest(data) != ref:
            raise ValueError("captured blob digest mismatch")
        return data

    if captured is None:
        states, resolver, _, _ = _capture(layout, store, Path("/unused-native-capture"))
    else:
        resolver = captured
        states = resolver.states
    active = [entry.id for entry in states["setup"].active]
    ids = active if setup_ids is None else setup_ids
    if len(set(ids)) != len(ids) or not set(ids) <= set(active):
        raise ValueError("unknown or duplicate setup selection")
    refs: dict[str, Any] = dict(resolver.input_refs)
    if captured is not None and "parts" not in refs:
        # Historical snapshot manifests store the part census beside cam_inputs,
        # not inside it. Never resolve a missing historical part from CURRENT.
        refs["parts"] = {
            name: {key: part[key] for key in ("artifact_ref", "bundle_ref") if key in part}
            for name, part in resolver.pinned.items()
        }
    required: set[str] = {refs["config"], refs["registries"]}
    required.update(ref for ref in refs["declarations"].values() if ref is not None)
    for part in cast("dict[str, dict[str, str]]", refs["parts"]).values():
        if not part:
            continue
        required.update(blob_of(part[key]) for key in ("artifact_ref", "bundle_ref"))
        bundle = decode(required_blob(store, blob_of(part["bundle_ref"])))
        source_map = bundle["result"].get("source_map_ref")
        if source_map is not None:
            required.add(blob_of(source_map))
    packed = {}
    total = 0
    if len(required) > BLOBS_MAX:
        raise ValueError("native blob count cap")
    for ref in sorted(required):
        data = required_blob(store, ref)
        total += len(data)
        if len(data) > BLOB_MAX or total > EPOCH_MAX // 2:
            raise ValueError("native epoch capture byte cap")
        packed[ref] = base64.b64encode(data).decode("ascii")
    epoch = canonical(
        {
            "version": 1,
            "input_refs": refs,
            "blobs": packed,
            "setup_ids": ids,
            "collision_subsample": collision_subsample,
            "post": {"id": "ref_linear_ij", "decimals": 6},
            "historical": historical,
        }
    )
    validate(epoch)
    return epoch
