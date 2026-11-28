"""Operator-only bounded bytes ingress, sharing the CLI registries (not an agent tool).

This is deliberately not a geometry parser. The secure build executor validates
STEP/mesh syntax, triangle/point budgets and topology when a part imports it.
"""
from __future__ import annotations

import os
import re
import stat
import uuid
from pathlib import Path
from typing import Literal

from hephaestus.core.cli_import import (
    AdmissionIndex,
    ImportAdmission,
    ImportIngressError,
    _require_units,
    classify_import_name,
)
from hephaestus.core.errors import ValidationError
from hephaestus.core.project_store.layout import ProjectLayout
from hephaestus.core.project_store.references import ReferenceRegistry, TextExtractor, classify

from opstore import OpStore, sha256_bytes

FILE_MAX_BYTES = 8 * 1024 * 1024
_SAFE_LEAF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", re.ASCII)


class AdmissionRefusal(ValueError):
    """A safe, fixed-message refusal; never quote paths or payloads to HTTP."""


class AdmissionConflict(AdmissionRefusal):
    """Name collision; callers must choose a new name, never overwrite."""


def _leaf(name: str) -> None:
    if not _SAFE_LEAF.fullmatch(name) or name in (".", "..") or ".." in name:
        raise AdmissionRefusal("filename must be a safe single leaf")


def _create_only(root: Path, name: str, data: bytes) -> None:
    """Install complete bytes create-only; at most one <=8MiB staging inode.

    A private `.heph-upload-*.tmp` inode is never classified as an import or
    reference. Hard-linking it is an atomic no-clobber install, even if a
    different process races us to the leaf; no partial target is ever visible.
    """
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise AdmissionRefusal("destination is not a regular directory")
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    tmp = f".heph-upload-{uuid.uuid4().hex}.tmp"
    created = False
    try:
        leaf = os.open(
            tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600, dir_fd=fd,
        )
        created = True
        with os.fdopen(leaf, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    finally:
        if created:
            os.unlink(tmp, dir_fd=fd)
        os.close(fd)


def admit_file(
    layout: ProjectLayout,
    store: OpStore,
    *,
    filename: str,
    category: Literal["reference", "import"],
    data: bytes,
    units: str | None = None,
    extractor: TextExtractor | None = None,
) -> dict[str, str | int | bool]:
    """Admit one bounded operator byte payload; never replace an existing name.

    An identical registered file is a no-op. A conflicting file or declaration
    refuses even when the new bytes match a stale registry record. No `--redeclare`
    or operator path lookup is available via this API.
    """
    _leaf(filename)
    if not data or len(data) > FILE_MAX_BYTES:
        raise AdmissionRefusal("file size outside admitted range")
    digest = sha256_bytes(data)
    if category == "reference":
        if units is not None:
            raise AdmissionRefusal("units are only for mesh and point imports")
        try:
            _, mime = classify(filename)
        except ValidationError as exc:
            raise AdmissionRefusal("unsupported reference format") from exc
        # pypdf has no bounded decompression/page budget in the existing core
        # extractor; do not expose it to raw network bytes in the HTTP worker.
        if mime == "application/pdf":
            raise AdmissionRefusal("PDF upload requires a bounded extractor; use operator CLI")
        registry = ReferenceRegistry(layout, store)
        old = registry.state().by_name.get(filename)
        root = layout.references_dir
        identity = f"artifact:reference:{digest}"
        result: dict[str, str | int | bool] = dict(
            name=filename, kind="reference", sha256=digest,
            bytes=len(data), identity=identity, admitted=True,
        )
        if old is not None:
            if (old.sha256 != digest or old.mime_type != mime or root.is_symlink()
                    or not _same_file(root / filename, data)):
                raise AdmissionConflict(
                    "name already exists with different content or unsafe destination"
                )
            return result
        if root.is_symlink():
            raise AdmissionRefusal("unsafe destination")
        try:
            _create_only(root, filename, data)
        except FileExistsError as exc:
            raise AdmissionConflict("name already exists") from exc
        try:
            registry.add_bytes(data, name=filename, mime_type=mime, extractor=extractor)
        except BaseException:
            (root / filename).unlink()
            raise
        return result
    if category != "import":
        raise AdmissionRefusal("unknown file category")
    try:
        kind = classify_import_name(filename)
        if units is not None and units not in ("mm", "cm", "m", "in"):
            raise AdmissionRefusal("invalid mesh units")
        declared_units = _require_units(kind, units)
    except (ValidationError, ImportIngressError) as exc:
        raise AdmissionRefusal("unsupported import format or units") from exc
    # Cheap signature checks only. Never parse untrusted native CAD in this
    # process; the ordinary secure build enforces the actual geometry policy.
    if kind == "step" and not data.lstrip().startswith(b"ISO-10303-21;"):
        raise AdmissionRefusal("invalid STEP header")
    suffix = Path(filename).suffix.lower()
    if suffix == ".stl":
        import struct
        if len(data) >= 84 and 84 + 50 * struct.unpack_from("<I", data, 80)[0] == len(data):
            pass  # binary STL framing; actual geometry checked only by sandbox
        elif not (data.lstrip().lower().startswith(b"solid ") and b"endsolid" in data[-256:]):
            raise AdmissionRefusal("invalid STL framing")
    if suffix == ".ply" and not data.startswith(b"ply\n"):
        raise AdmissionRefusal("invalid PLY header")
    if suffix == ".off" and not data.startswith(b"OFF"):
        raise AdmissionRefusal("invalid OFF header")
    if suffix == ".obj" and not any(
        line.startswith((b"v ", b"f ")) for line in data[:65536].splitlines()[:1000]
    ):
        raise AdmissionRefusal("invalid OBJ header")
    if suffix == ".xyz" and not data.strip():
        raise AdmissionRefusal("empty point cloud")
    index = AdmissionIndex(layout, store)
    old_import = index.get(filename)
    root = layout.imports_dir
    result = dict(
        name=filename, kind=kind, sha256=digest,
        bytes=len(data), identity=filename, admitted=True,
    )
    if old_import is not None:
        if (old_import.sha256 != digest or old_import.units != declared_units
                or old_import.kind != kind or root.is_symlink()
                or not _same_file(root / filename, data)):
            raise AdmissionConflict(
                "name already exists with different content or unsafe destination"
            )
        return result
    try:
        _create_only(root, filename, data)
    except FileExistsError as exc:
        raise AdmissionConflict("name already exists") from exc
    try:
        index.record(ImportAdmission(name=filename, kind=kind, sha256=digest, units=declared_units))
    except BaseException:
        (root / filename).unlink()
        raise
    return result


def _same_file(path: Path, data: bytes) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            return (stat.S_ISREG(info.st_mode) and info.st_size == len(data)
                    and stream.read(len(data) + 1) == data)
    except OSError:
        return False
