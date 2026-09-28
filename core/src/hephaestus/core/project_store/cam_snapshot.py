"""Immutable CAM declaration/config/registry epochs (no geometry or CURRENT reads)."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

from hephaestus.core.errors import ValidationError
from hephaestus.core.project_store.cam import CamLedgerState, CamState
from hephaestus.core.project_store.layout import ProjectLayout
from hephaestus.core.registry import RegistrySet
from hephaestus.core.registry._digest import snapshot_digest
from hephaestus.core.registry._layout import Registry, parse_manifest
from opstore.types import JSONValue

from opstore import OpStore, canonical_json


def capture(
    layout: ProjectLayout, store: OpStore
) -> tuple[dict[str, JSONValue], Mapping[str, CamLedgerState], RegistrySet]:
    """Caller holds PROJECT_CONFIG_LOCK. Read config once, consume those pins."""
    config = (layout.root / "hephaestus.toml").read_bytes()
    registries = RegistrySet.open(layout.root, config_text=config.decode("utf-8"))
    states = {ledger.KIND_LABEL: ledger.state() for ledger in CamState(layout, store).ledgers()}
    refs: dict[str, JSONValue] = {
        "config": store.blobs.put(config),
        "config_path": str(layout.root / "hephaestus.toml"),
        "pointers": {
            ledger.KIND_LABEL: ledger.POINTER for ledger in CamState(layout, store).ledgers()
        },
        "declarations": {kind: state.blob for kind, state in states.items()},
    }
    packed: dict[str, JSONValue] = {}
    for name in registries.names():
        registry = registries.get(name)
        if registry.kind not in ("tools", "materials"):
            continue
        packed[name] = {
            "root": str(registry.root),
            "digest": registry.digest,
            "pinned": registry.pinned,
            "content": {
                path: base64.b64encode(data).decode("ascii")
                for path, data in registry.content.items()
            },
        }
    refs["registries"] = store.blobs.put(canonical_json(packed).encode("utf-8"))
    return refs, states, registries


def restore(
    layout: ProjectLayout, store: OpStore, refs: Mapping[str, Any]
) -> tuple[Mapping[str, CamLedgerState], RegistrySet]:
    """Replay the archived epoch, with no current config, ledger or registry reads."""
    declarations = refs["declarations"]
    states: dict[str, CamLedgerState] = {}
    for ledger in CamState(layout, store).ledgers():
        blob = declarations[ledger.KIND_LABEL]
        states[ledger.KIND_LABEL] = (
            ledger.generation(f"artifact:{ledger.ARTIFACT_KIND}:{blob}")
            if blob
            else CamLedgerState(ledger.KIND_LABEL, ledger.ARTIFACT_KIND, 0, (), None)
        )
    packed = json.loads(store.blobs.get(refs["registries"]))
    registries: dict[str, Registry] = {}
    for name, record in packed.items():
        content = {
            path: base64.b64decode(data, validate=True) for path, data in record["content"].items()
        }
        digest = snapshot_digest(content)
        if digest != record["digest"]:
            raise ValidationError("captured CAM registry digest mismatch", kind="contract")
        registries[name] = Registry(
            root=Path(record["root"]),
            manifest=parse_manifest(content["registry.toml"].decode("utf-8"), source=name),
            digest=digest,
            pinned=record["pinned"],
            content=MappingProxyType(content),
        )
    return states, RegistrySet(registries)


def stale_inputs(store: OpStore, refs: Mapping[str, Any]) -> tuple[str, ...]:
    """Freshness is a read-time comparison, not an indefinite success cache."""
    from hephaestus.core.registry import merkle_digest

    stale: list[str] = []
    try:
        if Path(refs["config_path"]).read_bytes() != store.blobs.get(refs["config"]):
            stale.append("config")
        for kind, pointer in refs["pointers"].items():
            if store.blobs.read_pointer(pointer) != refs["declarations"][kind]:
                stale.append(f"declarations:{kind}")
        packed = json.loads(store.blobs.get(refs["registries"]))
        for name, record in packed.items():
            if merkle_digest(Path(record["root"])) != record["digest"]:
                stale.append(f"registry:{name}")
    except Exception:
        stale.append("inputs_unavailable")
    return tuple(stale)


def link(store: OpStore, owner: str, refs: Mapping[str, Any]) -> None:
    """A snapshot/result retains all its archived CAM inputs through GC."""
    for key in ("config", "registries"):
        store.gc.link(owner, str(refs[key]))
    for blob in cast("Mapping[str, str | None]", refs["declarations"]).values():
        if blob is not None:
            store.gc.link(owner, blob)
