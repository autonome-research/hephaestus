"""``heph assembly`` CLI verbs: the operator's view of the constraint set.

``ASSEMBLY.md`` §3. Two verbs, deliberately asymmetric:

- ``heph assembly [--json]`` prints the constraint table with the **latest
  projected** residuals — what the project last measured, plus which parts have
  been rebuilt since (``stale``). It computes nothing, so it is instant and safe
  to run anywhere.
- ``heph assembly check [--id ID]... [--json]`` re-evaluates now against the
  parts' current build artifacts and projects the result.

Kept out of :mod:`hephaestus.core.cli` for the same reason the reference and
diff verbs are: evaluation loads the geometry kernel, and every other verb must
stay free of that cost.

Exit codes match the engine CLI: 0 success, 1 error — including a status with a
``violated`` or ``unresolvable`` constraint, so a script can gate on assembly
state the way it gates on ``heph check`` — 2 usage. A project that has never
evaluated its constraints is reported as such and exits 0: "not measured" is a
fact about the project, not a CLI failure.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, cast

from hephaestus.core.cli_errors import guard, project_root_or_refuse
from hephaestus.core.project_store.layout import load_project, open_store

if TYPE_CHECKING:  # the assembly module binds the geometry kernel; verbs load it lazily
    from hephaestus.core.assembly import AssemblyStatus

__all__ = ["add_subparsers"]

_HEADER = ("id", "kind", "a", "b", "state", "measured", "detail")


def _cmd_assembly(args: argparse.Namespace) -> int:
    """Print the projected status (no evaluation)."""
    from hephaestus.core.assembly import AssemblyEvaluator

    root = project_root_or_refuse()
    layout = load_project(root)
    store = open_store(layout)
    try:
        evaluator = AssemblyEvaluator(layout, store)
        status = evaluator.projected()
        declared = evaluator.constraints.state()
    finally:
        store.close()
    if status is None:
        if bool(args.json):
            print(
                json.dumps(
                    {
                        "status": "not_evaluated",
                        "generation": declared.generation,
                        "constraints": [entry.to_json() for entry in declared.entries],
                    },
                    sort_keys=True,
                )
            )
        elif declared.active:
            print(
                f"{len(declared.active)} constraint(s) declared, never evaluated — "
                "run 'heph assembly check'"
            )
        else:
            print("no constraints declared")
        return 0
    return _emit(status, json_out=bool(args.json), stale_note=True)


def _cmd_check(args: argparse.Namespace) -> int:
    """Re-evaluate now against the parts' current builds, and project it."""
    from hephaestus.core.assembly import AssemblyEvaluator

    ids = cast("Sequence[str]", args.id) or None
    root = project_root_or_refuse()
    layout = load_project(root)
    store = open_store(layout)
    try:
        if ids is None and (layout.root / "assembly.json").exists():
            from hephaestus.core.assembly import AssemblyStatus
            from hephaestus.core.physical_assembly import PhysicalAssembly

            physical = PhysicalAssembly(layout, store).capture()
            status = AssemblyStatus.from_json(physical["snapshot"]["checks"])
        elif (layout.root / "assembly.json").exists():
            from hephaestus.core.physical_assembly import PhysicalAssembly

            rack = PhysicalAssembly(layout, store)
            spec = rack.spec()
            rack.inputs(spec)
            transforms = {r["definition"]: rack.transform(r) for r in spec["instances"]}
            status = AssemblyEvaluator(layout, store).evaluate(
                ids, record=False, transforms=transforms
            )
        else:
            status = AssemblyEvaluator(layout, store).evaluate(ids)
    finally:
        store.close()
    return _emit(status, json_out=bool(args.json), stale_note=False)


def _emit(status: AssemblyStatus, *, json_out: bool, stale_note: bool) -> int:
    if json_out:
        print(json.dumps(status.to_json(), sort_keys=True))
        return 1 if status.blocking() or (stale_note and status.stale) else 0
    if not status.constraints:
        print("no constraints declared")
        return 0
    rows: list[tuple[str, ...]] = [_HEADER]
    for outcome in status.constraints:
        measured = "" if outcome.measured is None else f"{outcome.measured:.6g}"
        unit = outcome.unit or ""
        rows.append(
            (
                outcome.id,
                outcome.kind,
                outcome.a.anchor,
                outcome.b.anchor,
                outcome.state.upper() if outcome.state != "satisfied" else outcome.state,
                f"{measured} {unit}".strip(),
                outcome.detail or outcome.note or "",
            )
        )
    widths = [max(len(row[column]) for row in rows) for column in range(len(_HEADER))]
    for row in rows:
        print("  ".join(cell.ljust(widths[column]) for column, cell in enumerate(row)).rstrip())
    counts = status.counts
    print(
        f"\ngeneration {status.generation}: "
        f"{counts['satisfied']} satisfied, {counts['violated']} violated, "
        f"{counts['unresolvable']} unresolvable"
    )
    if stale_note and status.stale:
        print(
            f"stale: {', '.join(status.stale)} source/build/constraints changed "
            "since this status was measured — "
            "run 'heph assembly check'"
        )
    return 1 if status.blocking() or (stale_note and status.stale) else 0


def add_subparsers(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    """Register the ``assembly`` verb group on an existing subparser set."""
    assembly = sub.add_parser(
        "assembly", help="show declared constraints and their latest residuals"
    )
    assembly.add_argument("--json", action="store_true", help="emit the AssemblyStatus JSON")
    assembly.set_defaults(func=guard(_cmd_assembly))

    verbs = assembly.add_subparsers(dest="assembly_command", required=False)
    check = verbs.add_parser("check", help="re-evaluate every constraint against current builds")
    check.add_argument(
        "--id",
        action="append",
        default=[],
        metavar="CONSTRAINT_ID",
        help="evaluate only this constraint (repeatable; not projected)",
    )
    check.add_argument("--json", action="store_true", help="emit the AssemblyStatus JSON")
    check.set_defaults(func=guard(_cmd_check))

    physical = verbs.add_parser("physical", help="operator-authored physical instance graph")
    physical_verbs = physical.add_subparsers(dest="physical_verb", required=True)
    for name in ("create", "reconcile", "show", "check", "export"):
        verb = physical_verbs.add_parser(name)
        if name == "create":
            verb.add_argument("file", type=Path, help="authored assembly JSON (create only)")
        if name == "reconcile":
            verb.add_argument("file", type=Path, help="operator-reviewed complete replacement JSON")
            verb.add_argument(
                "--expected-spec-sha256",
                required=True,
                help="sha256:<hex> of current assembly.json; CAS before replacement",
            )
        if name == "export":
            verb.add_argument("--stem", required=True, help="new simple export basename")
            verb.add_argument("--op-id", required=True, help="idempotent export invocation key")
            verb.add_argument(
                "--source-assembly-ref", help="historical snapshot ref; no current claim"
            )
        verb.set_defaults(func=guard(_cmd_physical))


def _cmd_physical(args: argparse.Namespace) -> int:
    """Normal project/CLI authority, never an independent fixture application."""
    from hephaestus.core.errors import ValidationError
    from hephaestus.core.physical_assembly import PhysicalAssembly

    layout = load_project(project_root_or_refuse())
    store = open_store(layout)
    try:
        rack = PhysicalAssembly(layout, store)
        if args.physical_verb in ("create", "reconcile"):
            source = args.file
            if not source.is_file() or source.is_symlink():
                raise ValidationError("operator spec must be a regular file", kind="contract")
            raw = source.read_bytes()
            rack.write_spec(
                raw,
                expected=args.expected_spec_sha256 if args.physical_verb == "reconcile" else None,
            )
            print(json.dumps({"status": "authored", "current": rack.current()}))
            return 0
        if args.physical_verb == "check":
            result = rack.capture()
        elif args.physical_verb == "show":
            result = rack.current()
        else:
            # Core's CLI delegates delivery to the existing CadOps export WAL:
            # one frozen source, create-only multi-output files, GC pins and
            # idempotent retries. No second CLI document/export authority.
            from hephaestus.agent_bridge.cad_ops import CadOps
            from hephaestus.core.executor.sandbox.probe import secure_backend

            stem = args.stem
            if (
                not stem
                or len(stem) > 100
                or any(
                    c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
                    for c in stem
                )
            ):
                raise ValidationError("stem must be a simple new basename", kind="contract")
            cad = CadOps(layout, store, backend=secure_backend(layout.store_root))
            result = cad.export_physical_assembly(
                artifact_ref=args.source_assembly_ref, target=stem, op_id=args.op_id
            )
        print(json.dumps(result, sort_keys=True))
        return 1 if result is None or (args.physical_verb == "show" and result["stale"]) else 0
    finally:
        store.close()
