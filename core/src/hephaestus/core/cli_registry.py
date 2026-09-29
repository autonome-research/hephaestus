"""``heph registry`` CLI verbs: list, publish, pin, update, verify.

Kept out of :mod:`hephaestus.core.cli` so the registry stack loads only when a
registry verb runs; ``cli.build_parser`` registers these through
:func:`add_subparsers` and every other verb is untouched.

- ``heph registry list [--json]`` resolves the project's ``[registries]`` pins
  (falling back to the registries bundled with this installation) and reports
  each registry's kind, version, path, live Merkle digest, and pin state.
- ``heph registry publish <name> [--path DIR] [--record FILE] [--json]`` is the
  producer side: it validates the tree end to end (manifest plus every content
  index for its kind), computes the Merkle digest, writes the pin, and
  optionally emits a publication record carrying the digest and every leaf
  hash. Like ``pin`` it refuses to *change* an existing pin.
- ``heph registry pin <name> [--path DIR] [--json]`` records a registry's
  current digest in ``hephaestus.toml``. It refuses to *change* an existing
  pin — that is what ``update`` is for — so accepting new bytes is always a
  deliberate act.
- ``heph registry update [name ...] [--json]`` is the only re-pin path:
  recompute each named (or every pinned) registry's digest and write it.
- ``heph registry components [--json]`` lists every *component* record the
  pinned registries carry (``PARTS_STORE.md`` §1, named new work item 30) with
  its class, series, declared interface names and whether it carries a
  datasheet pointer. Legacy store parts — those with no ``component`` block —
  are listed **not at all**: this verb answers "what components do I have", and
  padding it with parts that have no record would answer a different question.
- ``heph registry verify [name ...] [--record FILE] [--json]`` re-hashes each
  pinned tree and fails when a tree drifted from its pin **or** is not pinned at
  all; with ``--record`` (one registry only) it also verifies the tree against a
  publisher's record and names every added/removed/modified file.

Exit codes match the engine CLI: 0 success, 1 error (drift, unpinned tree),
2 usage (unknown registry, missing path).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from hephaestus.core.cli_errors import (
    CliUsageError,
    dispatch,
    guard,
    json_listing,
    project_root_or_refuse,
)
from hephaestus.core.errors import ValidationError
from hephaestus.core.registry import (
    MANIFEST_FILENAME,
    PublicationRecord,
    RegistryIntegrityError,
    RegistryPin,
    bundled_pins,
    load_registry,
    merkle_digest,
    publish_registry,
    read_pins,
    verify_publication,
    write_pins,
)
from opstore.types import JSONValue

__all__ = ["add_subparsers", "main"]


def _resolved_pins(project_root: Path) -> dict[str, RegistryPin]:
    """Project pins, with the bundled registries filling any gap."""
    pins = dict(read_pins(project_root))
    for name, pin in bundled_pins().items():
        pins.setdefault(name, pin)
    return pins


def _select(pins: dict[str, RegistryPin], names: list[str]) -> list[str]:
    if not names:
        return sorted(pins)
    unknown = sorted(name for name in names if name not in pins)
    if unknown:
        known = ", ".join(sorted(pins)) or "(none)"
        raise CliUsageError(f"unknown registry {', '.join(unknown)}; known registries: {known}")
    return sorted(set(names))


def _describe(name: str, pin: RegistryPin, project_root: Path) -> dict[str, JSONValue]:
    # `pin_path` is what the manifest carries (a project-relative path, or the
    # symbolic `bundled:<kind>`); `path` stays the resolved directory, because
    # an operator asking "where are the bytes?" wants the answer for THIS
    # machine (ledger J-cli-robustness-3).
    record: dict[str, JSONValue] = {
        "name": name,
        "pin_path": pin.path,
        "pinned_digest": pin.digest,
        "pinned": pin.digest is not None,
    }
    try:
        root = pin.resolve(project_root)
    except ValidationError as exc:
        record["path"] = None
        record["status"] = "missing"
        record["detail"] = exc.message
        return record
    record["path"] = str(root)
    if not (root / MANIFEST_FILENAME).is_file():
        record["status"] = "missing"
        return record
    digest = merkle_digest(root)
    record["digest"] = digest
    if pin.digest is None:
        record["status"] = "unpinned"
    elif pin.digest == digest:
        record["status"] = "ok"
    else:
        record["status"] = "drifted"
    try:
        registry = load_registry(root)
    except ValidationError as exc:
        record["status"] = "invalid"
        record["detail"] = exc.message
        return record
    record["kind"] = registry.kind
    record["version"] = registry.manifest.version
    record["registry_name"] = registry.manifest.name
    record["license"] = registry.manifest.license
    return record


# --------------------------------------------------------------------------
# commands


def _cmd_list(args: argparse.Namespace) -> int:
    project_root = project_root_or_refuse()
    pins = _resolved_pins(project_root)
    records = [_describe(name, pins[name], project_root) for name in sorted(pins)]
    if bool(args.json):
        # One listing envelope, never a bare array (ledger J-cli-robustness-7).
        print(json_listing("registries", records))
        return 0
    if not records:
        print("no registries resolved (no [registries] pins and no bundled registries)")
        return 0
    for record in records:
        print(f"{record['name']}: {record['status']} ({record.get('kind', '?')})")
        print(f"  pin:    {record['pin_path']}")
        print(f"  path:   {record['path']}")
        print(f"  digest: {record.get('digest', '(unreadable)')}")
        if record["pinned_digest"] is not None and record["status"] == "drifted":
            print(f"  pinned: {record['pinned_digest']}")
    return 0


def _cmd_components(args: argparse.Namespace) -> int:
    """List the component records in the project's pinned registries.

    Goes through :class:`RegistrySet` rather than re-resolving pins by hand, so
    a drifted tree refuses here exactly as it refuses everywhere else and this
    verb can never report content that failed verify-on-load.
    """
    from hephaestus.core.registry import RegistrySet

    project_root = project_root_or_refuse()
    try:
        registries = RegistrySet.open(project_root)
    except RegistryIntegrityError as exc:
        print(f"heph: error (registry_integrity): {exc.message}", file=sys.stderr)
        return 1
    index = registries.parts
    records: list[dict[str, JSONValue]] = []
    for part_id in index.component_ids():
        part = index.get(part_id)
        component = part.component
        if component is None:  # pragma: no cover - component_ids() filtered these
            continue
        records.append(
            {
                "id": part.id,
                "name": part.name,
                "class": component.component_class,
                "series": component.series.to_json(),
                "interfaces": list(component.interface_names),
                "has_datasheet": component.datasheet is not None,
                "registry": part.registry,
                "registry_digest": part.digest,
            }
        )
    if bool(args.json):
        # Sorted ids, and every key emitted in this literal's order: the JSON is
        # asserted byte-identical across two processes (G11A clause 24), so key
        # order has to be a property of the code and not of dict iteration luck.
        print(json.dumps(records))
        return 0
    if not records:
        print("no component records in the pinned registries")
        return 0
    for record in records:
        series = cast("Mapping[str, JSONValue]", record["series"])
        family = series.get("family") or "-"
        size = series.get("size") or "-"
        print(f"{record['id']}: {record['class']} ({family} {size})")
        print(f"  registry:   {record['registry']} @ {record['registry_digest']}")
        interfaces = cast("list[JSONValue]", record["interfaces"])
        print(f"  interfaces: {', '.join(str(name) for name in interfaces) or '(none)'}")
        print(f"  datasheet:  {'yes' if record['has_datasheet'] else 'no'}")
    return 0


def _path_to_persist(
    name: str, pins: Mapping[str, RegistryPin], explicit: str | None, project_root: Path
) -> str:
    """The ``path`` string ``heph registry pin`` will write into the manifest.

    An explicit ``--path`` is the operator's word and is recorded verbatim.
    Otherwise the value comes from the existing pin or from
    :func:`bundled_pins`, and an absolute path outside the project is refused
    rather than persisted: ``hephaestus.toml`` is committed, and a pin is a
    reviewable claim about which bytes a design was verified against, not a
    path into somebody's home directory (ledger J-cli-robustness-3).
    """
    if explicit is not None:
        return explicit
    candidate = pins.get(name) or bundled_pins().get(name)
    if candidate is None:
        raise CliUsageError(f"registry {name!r} has no recorded path; pass --path DIR")
    path = candidate.path
    if candidate.is_bundled or not Path(path).is_absolute():
        return path
    if Path(path).is_relative_to(project_root):
        return path
    raise CliUsageError(
        f"registry {name!r} resolves to the host path {path!r}, which is not portable "
        "in a committed hephaestus.toml; pass --path DIR to record it deliberately"
    )


def _commit_pins(project_root: Path, pins: Mapping[str, RegistryPin], expected: str) -> None:
    """Serialize live pin edits with CAM capture/publication/review authority.

    Registry inspection runs outside the lock. A moved config refuses instead
    of overwriting another writer's changes or waiting while holding part locks.
    Direct filesystem registry edits remain outside advisory atomicity.
    """
    from hephaestus.core.project_store.layout import load_project, open_store
    from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager

    with (
        open_store(load_project(project_root)) as store,
        LockManager(store).holding(PROJECT_CONFIG_LOCK),
    ):
        if (project_root / "hephaestus.toml").read_text(encoding="utf-8") != expected:
            raise ValidationError(
                "project config changed while preparing registry pins", kind="contract"
            )
        write_pins(project_root, pins)


def _cmd_pin(args: argparse.Namespace) -> int:
    project_root = project_root_or_refuse()
    name = cast("str", args.name)
    config = (project_root / "hephaestus.toml").read_text(encoding="utf-8")
    pins = dict(read_pins(project_root, config_text=config))
    path = _path_to_persist(name, pins, cast("str | None", args.path), project_root)
    root = RegistryPin(name=name, path=path).resolve(project_root)
    if not (root / MANIFEST_FILENAME).is_file():
        raise CliUsageError(f"{root} is not a registry ({MANIFEST_FILENAME} missing)")
    digest = merkle_digest(root)
    existing = pins.get(name)
    if existing is not None and existing.digest is not None and existing.digest != digest:
        print(
            f"heph: error (registry_integrity): {name!r} is pinned at {existing.digest} "
            f"but {root} hashes to {digest}; run 'heph registry update {name}' to accept it",
            file=sys.stderr,
        )
        return 1
    pins[name] = RegistryPin(name=name, path=path, digest=digest)
    _commit_pins(project_root, pins, config)
    _report_pin(name, root, digest, json_out=bool(args.json), verb="pinned")
    return 0


def _cmd_publish(args: argparse.Namespace) -> int:
    """Validate a tree end to end, state its digest, and record the pin.

    Unlike ``pin`` this verb does not *choose* a location: with no ``--path`` it
    carries the recorded (or bundled) one forward verbatim, exactly as ``update``
    does, so :func:`_path_to_persist`'s portability guard does not apply. The
    leak J-cli-robustness-3 names is closed upstream — ``bundled_pins()`` no
    longer hands anyone a resolved absolute path — so nothing new can enter the
    manifest here.
    """
    project_root = project_root_or_refuse()
    name = cast("str", args.name)
    config = (project_root / "hephaestus.toml").read_text(encoding="utf-8")
    pins = dict(read_pins(project_root, config_text=config))
    path = cast("str | None", args.path)
    if path is None:
        candidate = pins.get(name) or bundled_pins().get(name)
        if candidate is None:
            raise CliUsageError(f"registry {name!r} has no recorded path; pass --path DIR")
        path = candidate.path
    root = RegistryPin(name=name, path=path).resolve(project_root)
    if not (root / MANIFEST_FILENAME).is_file():
        raise CliUsageError(f"{root} is not a registry ({MANIFEST_FILENAME} missing)")
    try:
        record = publish_registry(
            root, published_at=datetime.now(UTC).replace(microsecond=0).isoformat()
        )
    except ValidationError as exc:
        print(
            f"heph: error (validation_error): {name!r} does not validate and was not "
            f"published: {exc.message}",
            file=sys.stderr,
        )
        return 1
    existing = pins.get(name)
    if existing is not None and existing.digest is not None and existing.digest != record.digest:
        print(
            f"heph: error (registry_integrity): {name!r} is pinned at {existing.digest} "
            f"but {root} publishes as {record.digest}; run "
            f"'heph registry update {name}' to accept it",
            file=sys.stderr,
        )
        return 1
    pins[name] = RegistryPin(name=name, path=path, digest=record.digest)
    _commit_pins(project_root, pins, config)
    record_path = cast("str | None", args.record)
    written: str | None = None
    if record_path is not None:
        target = Path(record_path)
        if not target.is_absolute():
            target = project_root / target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(record.to_json(), indent=2) + "\n", encoding="utf-8")
        written = str(target)
    if bool(args.json):
        payload: dict[str, JSONValue] = dict(record.to_json())
        payload["path"] = str(root)
        payload["pin"] = name
        payload["record_path"] = written
        print(json.dumps(payload))
        return 0
    print(f"{name}: published {record.digest}")
    print(f"  path:   {root}")
    print(f"  kind:   {record.kind} v{record.version}")
    print(f"  leaves: {record.leaf_count}")
    counts = ", ".join(f"{key}={value}" for key, value in sorted(record.counts.items()))
    if counts:
        print(f"  content: {counts}")
    if written is not None:
        print(f"  record: {written}")
    return 0


def _read_record(path_text: str, project_root: Path) -> PublicationRecord:
    path = Path(path_text)
    if not path.is_absolute():
        path = project_root / path
    if not path.is_file():
        raise CliUsageError(f"publication record {path} does not exist")
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CliUsageError(f"publication record {path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise CliUsageError(f"publication record {path} must be a JSON object")
    try:
        return PublicationRecord.from_json(cast("Mapping[str, JSONValue]", raw))
    except ValidationError as exc:
        raise CliUsageError(f"publication record {path}: {exc.message}") from exc


def _cmd_update(args: argparse.Namespace) -> int:
    project_root = project_root_or_refuse()
    config = (project_root / "hephaestus.toml").read_text(encoding="utf-8")
    pins = dict(read_pins(project_root, config_text=config))
    for name, pin in bundled_pins().items():
        pins.setdefault(name, pin)
    selected = _select(pins, cast("list[str]", args.name))
    updated: list[dict[str, JSONValue]] = []
    for name in selected:
        pin = pins[name]
        root = pin.resolve(project_root)
        if not (root / MANIFEST_FILENAME).is_file():
            raise CliUsageError(f"{root} is not a registry ({MANIFEST_FILENAME} missing)")
        digest = merkle_digest(root)
        updated.append(
            {
                "name": name,
                "path": str(root),
                "previous_digest": pin.digest,
                "digest": digest,
                "changed": pin.digest != digest,
            }
        )
        pins[name] = RegistryPin(name=name, path=pin.path, digest=digest)
    _commit_pins(project_root, pins, config)
    if bool(args.json):
        print(json_listing("registries", updated))
        return 0
    for record in updated:
        mark = "re-pinned" if record["changed"] else "unchanged"
        print(f"{record['name']}: {mark} {record['digest']}")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    project_root = project_root_or_refuse()
    pins = _resolved_pins(project_root)
    selected = _select(pins, cast("list[str]", args.name))
    record_path = cast("str | None", args.record)
    if record_path is not None and len(selected) != 1:
        raise CliUsageError("--record verifies exactly one registry; name it explicitly")
    publication = None if record_path is None else _read_record(record_path, project_root)
    records: list[dict[str, JSONValue]] = []
    failed = False
    for name in selected:
        pin = pins[name]
        root = pin.resolve(project_root)
        record: dict[str, JSONValue] = {"name": name, "path": str(root)}
        if pin.digest is None:
            record["status"] = "unpinned"
            record["detail"] = "no digest in hephaestus.toml; run 'heph registry pin'"
            failed = True
        else:
            try:
                registry = load_registry(root, expected_digest=pin.digest)
            except RegistryIntegrityError as exc:
                record["status"] = "drifted"
                record["expected_digest"] = exc.expected
                record["digest"] = exc.actual
                record["detail"] = exc.message
                failed = True
            except ValidationError as exc:
                record["status"] = "invalid"
                record["detail"] = exc.message
                failed = True
            else:
                record["status"] = "ok"
                record["digest"] = registry.digest
                record["kind"] = registry.kind
        if publication is not None and (root / MANIFEST_FILENAME).is_file():
            try:
                verify_publication(root, publication)
            except RegistryIntegrityError as exc:
                record["status"] = "record_mismatch"
                record["expected_digest"] = exc.expected
                record["digest"] = exc.actual
                record["detail"] = exc.message
                record["drift"] = exc.data.get("drift")
                failed = True
            else:
                record["record_digest"] = publication.digest
        records.append(record)
    if bool(args.json):
        print(json_listing("registries", records, status="error" if failed else "ok"))
    else:
        for record in records:
            print(f"{record['name']}: {record['status']}")
            detail = record.get("detail")
            if isinstance(detail, str):
                print(f"  {detail}")
        if not records:
            print("no registries to verify")
    return 1 if failed else 0


def _report_pin(name: str, root: Path, digest: str, *, json_out: bool, verb: str) -> None:
    if json_out:
        print(json.dumps({"name": name, "path": str(root), "digest": digest}))
    else:
        print(f"{name}: {verb} {digest}")
        print(f"  path: {root}")


# --------------------------------------------------------------------------
# entrypoint


def add_subparsers(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    """Register the ``registry`` verb group on an existing subparser set."""
    registry = sub.add_parser("registry", help="inspect and pin content registries")
    verbs = registry.add_subparsers(dest="registry_command", required=True)

    listing = verbs.add_parser("list", help="list resolved registries and their digests")
    listing.add_argument("--json", action="store_true", help="emit JSON records")
    listing.set_defaults(func=guard(_cmd_list))

    components = verbs.add_parser(
        "components", help="list the component records in the pinned registries"
    )
    components.add_argument("--json", action="store_true", help="emit JSON records")
    components.set_defaults(func=guard(_cmd_components))

    publish = verbs.add_parser(
        "publish", help="validate a registry end to end, state its digest, and pin it"
    )
    publish.add_argument("name", help="registry name (the [registries.<name>] key)")
    publish.add_argument("--path", default=None, metavar="DIR", help="registry directory")
    publish.add_argument(
        "--record", default=None, metavar="FILE", help="write the publication record here"
    )
    publish.add_argument("--json", action="store_true", help="emit JSON records")
    publish.set_defaults(func=guard(_cmd_publish))

    pin = verbs.add_parser("pin", help="record a registry's current digest (never changes a pin)")
    pin.add_argument("name", help="registry name (the [registries.<name>] key)")
    pin.add_argument("--path", default=None, metavar="DIR", help="registry directory to pin")
    pin.add_argument("--json", action="store_true", help="emit JSON records")
    pin.set_defaults(func=guard(_cmd_pin))

    update = verbs.add_parser("update", help="re-pin registries to their current digests")
    update.add_argument("name", nargs="*", default=[], help="registries to re-pin (default: all)")
    update.add_argument("--json", action="store_true", help="emit JSON records")
    update.set_defaults(func=guard(_cmd_update))

    verify = verbs.add_parser("verify", help="verify every pinned registry tree")
    verify.add_argument("name", nargs="*", default=[], help="registries to verify (default: all)")
    verify.add_argument(
        "--record",
        default=None,
        metavar="FILE",
        help="also verify the named registry against a publication record",
    )
    verify.add_argument("--json", action="store_true", help="emit JSON records")
    verify.set_defaults(func=guard(_cmd_verify))


def main(argv: list[str] | None = None) -> int:
    """Standalone entry point (``python -m hephaestus.core.cli_registry``) for tests.

    Goes through :func:`hephaestus.core.cli_errors.dispatch` so a module entry
    point maps the engine taxonomy exactly as ``heph`` does, rather than raising
    a traceback where the product refuses (ledger J-cli-robustness-20).
    """
    parser = argparse.ArgumentParser(prog="heph", description="Hephaestus registry verbs")
    sub = parser.add_subparsers(dest="command", required=True)
    add_subparsers(sub)
    args = parser.parse_args(argv)
    return dispatch(cast("Callable[[argparse.Namespace], int]", args.func), args)


if __name__ == "__main__":
    sys.exit(main())
