"""The on-disk shape of one registry: ``registry.toml`` and verify-on-load.

Every registry kind shares one format (architecture §3.6) — a directory holding
a versioned manifest plus content. Loading is the only place integrity is
enforced: with a pin the tree is hashed *before* any content is read for use,
and a mismatch refuses the load outright.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, Final, Literal, cast

from hephaestus.core.errors import ValidationError
from opstore.types import JSONValue

from ._digest import snapshot_digest, snapshot_tree
from ._errors import RegistryIntegrityError, RegistryRefusal
from ._fields import entries, opt_str, req_str, table

__all__ = [
    "BUNDLED_KINDS",
    "MANIFEST_FILENAME",
    "Registry",
    "RegistryKind",
    "RegistryManifest",
    "load_registry",
    "parse_manifest",
]

#: Manifest filename inside every registry directory.
MANIFEST_FILENAME: Final[str] = "registry.toml"

#: Registry kinds Hephaestus ships. ``tools`` is the fifth kind — the CAM tool
#: library (CAM.md §3.5, Stage 14A amendment, 2026-09-02): pure data records
#: riding the existing digest/pin/verify machinery with no new mechanism.
BUNDLED_KINDS: Final[tuple[str, ...]] = ("skills", "parts", "materials", "dfm", "tools")

RegistryKind = Literal["skills", "parts", "materials", "dfm", "tools"]
_KINDS: Final[frozenset[str]] = frozenset({"skills", "parts", "materials", "dfm", "tools"})


@dataclass(frozen=True)
class RegistryManifest:
    """Parsed ``registry.toml``: identity plus the content index."""

    name: str
    kind: RegistryKind
    version: str
    license: str = ""
    description: str = ""
    skills: tuple[Mapping[str, JSONValue], ...] = ()
    parts: tuple[Mapping[str, JSONValue], ...] = ()
    materials: tuple[Mapping[str, JSONValue], ...] = ()
    packs: tuple[Mapping[str, JSONValue], ...] = ()
    tools: tuple[Mapping[str, JSONValue], ...] = ()


def parse_manifest(text: str, *, source: str = MANIFEST_FILENAME) -> RegistryManifest:
    """Parse a ``registry.toml``; malformed input is a contract validation error."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValidationError(f"{source}: invalid TOML: {exc}", kind="contract") from exc
    data = cast("Mapping[str, Any]", raw)
    header = table(data, "registry", source=source)
    if not header:
        raise ValidationError(f"{source}: a [registry] table is required", kind="contract")
    kind = req_str(header, "kind", source=source)
    if kind not in _KINDS:
        raise ValidationError(
            f"{source}: registry kind {kind!r} is not one of {', '.join(sorted(_KINDS))}",
            kind="contract",
        )

    def frozen_entries(key: str) -> tuple[Mapping[str, JSONValue], ...]:
        return tuple(
            MappingProxyType(dict(item))
            for item in cast(
                "tuple[Mapping[str, JSONValue], ...]", entries(data, key, source=source)
            )
        )

    license_text = opt_str(header, "license")
    if not license_text:
        # PARTS_STORE.md §1, tightening 2 (mission rule 1): `PUBLISHING.md:28`
        # already told authors "state one — publishing checks it is present",
        # which was false while this field read through `opt_str` and an absent
        # license silently became "". Making the sentence true is the fix; a
        # tree whose terms nobody stated is a tree nobody may redistribute.
        raise RegistryRefusal(
            "unlicensed_registry",
            f"{source}: [registry].license is required — a registry states the terms its "
            "content is distributed under, and publishing checks it is present "
            "(registries/PUBLISHING.md)",
            detail={"registry": opt_str(header, "name")},
        )
    return RegistryManifest(
        name=req_str(header, "name", source=source),
        kind=cast("RegistryKind", kind),
        version=req_str(header, "version", source=source),
        license=license_text,
        description=opt_str(header, "description"),
        skills=cast("tuple[Mapping[str, JSONValue], ...]", entries(data, "skills", source=source)),
        parts=cast("tuple[Mapping[str, JSONValue], ...]", entries(data, "parts", source=source)),
        materials=frozen_entries("materials"),
        packs=frozen_entries("packs"),
        tools=frozen_entries("tools"),
    )


@dataclass(frozen=True)
class Registry:
    """One loaded registry: its root, manifest, and verified content digest."""

    root: Path
    manifest: RegistryManifest
    digest: str
    pinned: bool
    content: Mapping[str, bytes] = field(default_factory=dict[str, bytes])

    def read_text(self, relative: str) -> str:
        """Read exclusively from captured, digest-covered bytes; never the live tree."""
        path = PurePosixPath(relative)
        if (
            path.is_absolute()
            or relative != path.as_posix()
            or any(p in ("..", "__pycache__") or p.startswith(".") for p in path.parts)
        ):
            raise ValidationError(
                f"registry path {relative!r} is not confined content", kind="contract"
            )
        try:
            return self.content[relative].decode("utf-8")
        except (KeyError, UnicodeDecodeError) as exc:
            raise ValidationError(
                f"{self.root / relative}: missing digest-covered UTF-8 content", kind="contract"
            ) from exc

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def kind(self) -> RegistryKind:
        return self.manifest.kind


def load_registry(root: Path, *, expected_digest: str | None = None) -> Registry:
    """Load the registry at ``root``, verifying it against ``expected_digest``.

    With a pin, the tree is hashed *before* any content is read for use, and a
    mismatch raises :class:`RegistryIntegrityError` — the registry does not load
    at all. Without a pin the digest is still computed and reported (so
    ``heph registry pin`` can record it) but nothing is verified; callers that
    require pinning check :attr:`Registry.pinned`.
    """
    manifest_path = root / MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise ValidationError(f"{root} has no {MANIFEST_FILENAME}", kind="contract")
    content = MappingProxyType(snapshot_tree(root))
    digest = snapshot_digest(content)
    if expected_digest is not None and digest != expected_digest:
        raise RegistryIntegrityError(
            f"registry at {root} hashes to {digest} but is pinned at {expected_digest}; "
            "refusing to load (run 'heph registry update' to re-pin deliberately)",
            expected=expected_digest,
            actual=digest,
            root=root,
        )
    try:
        text = content[MANIFEST_FILENAME].decode("utf-8")
    except (KeyError, UnicodeDecodeError) as exc:
        raise ValidationError(
            f"{root}: missing digest-covered UTF-8 manifest", kind="contract"
        ) from exc
    manifest = parse_manifest(text, source=str(manifest_path))
    return Registry(
        root=root,
        manifest=manifest,
        digest=digest,
        pinned=expected_digest is not None,
        content=content,
    )
