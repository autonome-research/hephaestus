"""The Merkle digest that pins a registry tree.

A registry's identity is the hash of its bytes: leaves bind path *and* content,
interior nodes are domain-separated, and the whole tree collapses to one
``sha256:<hex>`` root. Everything a project pins in ``hephaestus.toml`` and
everything ``heph registry update`` re-pins is a value produced here.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Final

from hephaestus.core.errors import ValidationError

__all__ = ["merkle_digest", "tree_leaves"]

#: Path components never hashed (caches and VCS metadata are not content).
_IGNORED_COMPONENTS: Final[frozenset[str]] = frozenset({"__pycache__"})

_LEAF_TAG: Final[bytes] = b"heph-registry-leaf\x00"
_NODE_TAG: Final[bytes] = b"heph-registry-node\x00"
_EMPTY_TREE: Final[bytes] = b"heph-registry-empty"


def tree_leaves(root: Path) -> tuple[tuple[str, str], ...]:
    """``(posix relative path, leaf digest)`` for every file, path-sorted.

    Dotfiles/dot-directories and ``__pycache__`` are not content and are
    skipped; symlinks are not followed (a registry tree is plain bytes). The
    manifest itself is hashed like any other file, so tampering with
    ``registry.toml`` changes the digest too.
    """
    return _leaves(snapshot_tree(root))


def snapshot_tree(root: Path) -> dict[str, bytes]:
    """Capture only digest-eligible regular files, without following symlinks.

    Directory descriptors bind traversal even if a component is concurrently
    replaced. Consumers parse these bytes, never re-open their source paths.
    The Merkle format and exclusion policy are unchanged.
    """
    content: dict[str, bytes] = {}
    try:
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for directory, dirs, files, dir_fd in os.fwalk(".", dir_fd=root_fd):
                dirs[:] = [
                    d for d in dirs if not d.startswith(".") and d not in _IGNORED_COMPONENTS
                ]
                for name in sorted(files):
                    if name.startswith(".") or name in _IGNORED_COMPONENTS:
                        continue
                    info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
                    with os.fdopen(fd, "rb") as stream:
                        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                            raise OSError("registry content is not a regular file")
                        content[PurePosixPath(directory, name).as_posix()] = stream.read()
        finally:
            os.close(root_fd)
    except OSError as exc:
        raise ValidationError(f"cannot capture registry {root}: {exc}", kind="contract") from exc
    return content


def _leaves(content: Mapping[str, bytes]) -> tuple[tuple[str, str], ...]:
    return tuple(
        (path, hashlib.sha256(_LEAF_TAG + path.encode("utf-8") + b"\x00" + data).hexdigest())
        for path, data in sorted(content.items())
    )


def snapshot_digest(content: Mapping[str, bytes]) -> str:
    """The existing Merkle algorithm, over the exact captured consumer bytes."""
    return _root_digest(_leaves(content))


def _root_digest(leaves: tuple[tuple[str, str], ...]) -> str:
    level: list[bytes] = [bytes.fromhex(digest) for _rel, digest in leaves]
    if not level:
        return "sha256:" + hashlib.sha256(_EMPTY_TREE).hexdigest()
    while len(level) > 1:
        nxt: list[bytes] = []
        for index in range(0, len(level) - 1, 2):
            nxt.append(hashlib.sha256(_NODE_TAG + level[index] + level[index + 1]).digest())
        if len(level) % 2:
            nxt.append(level[-1])
        level = nxt
    return "sha256:" + level[0].hex()


def merkle_digest(root: Path) -> str:
    """``sha256:<hex>`` Merkle root over the registry tree.

    Leaves are ``sha256(tag || relative-path || NUL || content)`` sorted by
    relative path; interior nodes are ``sha256(tag || left || right)`` with an
    odd trailing node promoted unchanged. Path *and* content are bound into each
    leaf, so a rename is as detectable as an edit.
    """
    return snapshot_digest(snapshot_tree(root))
