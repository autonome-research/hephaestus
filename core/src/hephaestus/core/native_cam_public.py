"""Trusted host bridge for current and historical no-emission CAM checks.

Only the host opens a project. The native worker receives a complete detached
input epoch; the controller's success receipt is not itself current authority.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.metadata
import os
import re
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from hephaestus.core.executor.sandbox.execution_mvp_protocol import (
    OUTPUT_MAX,
    canonical,
    decode,
    digest,
)
from hephaestus.core.executor.sandbox.native_cam_adapter import (
    NativeControllerUnknown,
    run_owned_epoch,
)
from hephaestus.core.executor.sandbox.native_cam_execution import NativeProfile, validate_result
from hephaestus.core.executor.sandbox.native_cam_host_protocol import (
    make_request,
    quarantine,
    validate_receipt,
)
from hephaestus.core.executor.sandbox.native_cam_input import capture, read_regular, validate
from hephaestus.core.project_store.cam import CamLedgerState, OperationEntry, SetupEntry, WcsEntry
from hephaestus.core.project_store.layout import ProjectLayout, open_store
from opstore.types import JSONValue

# An explicitly pinned, already audited installed closure. Operators may select
# a different pre-audited manifest; the closure verifier rejects drift.
_AUDITED_MANIFEST = Path(
    "/home/solarmonk/.cache/hephaestus-integrated-harness-cbLf7Hua/"
    "native-core/DEPENDENCY-CLOSURE-02.json"
)


def _dependency() -> tuple[Path, str]:
    manifest = Path(os.environ.get("HEPH_NATIVE_CAM_DEPENDENCY_MANIFEST", str(_AUDITED_MANIFEST)))
    record = decode(manifest.read_bytes())
    if set(record) != {"root", "sha256"} or not isinstance(record["root"], str):
        raise ValueError("invalid native dependency manifest")
    digest = record["sha256"]
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(c not in "0123456789abcdef" for c in digest)
    ):
        raise ValueError("invalid native dependency digest")
    return Path(record["root"]), digest


def audited_toolchain() -> str:
    """Recompute the native build fingerprint from verified closure bytes, no imports."""
    from hephaestus.core.executor.sandbox.native_cam_closure import verify
    from hephaestus.core.hashing import OCP_DIST_CANDIDATES

    from opstore import sha256_canonical_json

    root, sha = _dependency()
    verify(root, sha)
    configs = list((root / "python/lib").glob("python3.13/_sysconfigdata_*.py"))
    if len(configs) != 1 or configs[0].stat().st_size > 256 * 1024:
        raise ValueError("native interpreter metadata unavailable")
    parsed = ast.parse(configs[0].read_text())
    if len(parsed.body) != 1 or not isinstance(parsed.body[0], ast.Assign):
        raise ValueError("invalid native interpreter metadata")
    vars = ast.literal_eval(parsed.body[0].value)
    match = re.search(r"cpython-(3\.13\.\d+)-", vars["BINDIR"])
    if (
        match is None
        or match.group(1).encode() not in (root / "python/bin/python3.13").read_bytes()
    ):
        raise ValueError("native interpreter version mismatch")
    versions = {
        d.metadata["Name"].lower().replace("_", "-"): d.version
        for d in importlib.metadata.distributions(path=[str(root / "site")])
    }
    if not versions.get("build123d"):
        raise ValueError("native build123d distribution missing")
    ocp = {name: versions[name.lower()] for name in OCP_DIST_CANDIDATES if name.lower() in versions}
    if not ocp:
        raise ValueError("native OCP distribution missing")
    return sha256_canonical_json(
        {
            "python": match.group(1),
            "build123d": versions["build123d"],
            "ocp": {k: ocp[k] for k in sorted(ocp)},
        }
    )


def _directories(layout: ProjectLayout) -> tuple[Path, Path]:
    # Stable per-project state: a lost/unknown termination quarantines the next
    # admission rather than being forgotten by a new scratch directory.
    home = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
    key = hashlib.sha256(str(layout.root.resolve()).encode()).hexdigest()
    base = home / "hephaestus" / "native-cam" / key
    return base / "output", base / "state"


def _status(
    row: dict[str, Any],
    refs: dict[str, Any],
    toolchain: str,
    states: Mapping[str, CamLedgerState],
) -> Any:
    from hephaestus.core.cam_check import (
        CollisionReport,
        CoverageReport,
        ProgramStatus,
        SimulationReport,
    )
    from hephaestus.core.cam_text import RoundTripReport

    setup = states["setup"].by_id[row["setup"]]
    if not isinstance(setup, SetupEntry):
        raise ValueError("invalid native setup identity")
    wcs = states["wcs"].by_id[setup.wcs]
    if not isinstance(wcs, WcsEntry):
        raise ValueError("invalid native WCS identity")
    source = refs["parts"].get(wcs.datum.partition(":")[0], {}).get("artifact_ref")
    if not isinstance(source, str):
        raise ValueError("native WCS source artifact unavailable")
    collision = row["collision"]
    sim = row["simulation"]
    counts = row["coverage_counts"]
    events = row["collision_events"]
    findings = (
        (
            {
                "id": f"collision:{row['setup']}",
                "severity": "part_risk",
                "reason": "collision_at_samples",
                "count": events,
                "max_overlap_mm3": row["max_overlap_mm3"],
            },
        )
        if events
        else ()
    )
    if sim["verdict"] != "matches_at_samples":
        findings += (
            {"id": f"removal:{row['setup']}", "severity": "part_risk", "reason": sim["verdict"]},
        )
    if row["coverage"] != "covered" or counts["occlusions"]:
        findings += (
            {
                "id": f"coverage:{row['setup']}",
                "severity": "part_risk",
                "reason": "uncovered",
                "counts": counts,
            },
        )
    volume = sim["a_only_mm3"] + sim["b_only_mm3"] + sim["common_mm3"]
    return ProgramStatus(
        setup_id=row["setup"],
        state="checked",
        source_artifact_ref=source,
        # Validated identities are retained; no move listings/program text.
        records={
            "input_refs": refs,
            "program_sha256": row["program_sha256"],
            "native_summary": row,
            "generations": {kind: state.generation for kind, state in states.items()},
            # Retained native freshness/projection discriminator; numerical
            # evidence is aggregated, but feature/event identities are complete.
            "native_aggregate_only": True,
            "native_coverage_identities": True,
            "native_operations_summary_only": True,
            "native_toolchain": toolchain,
            "artifact_refs": {
                name: part["artifact_ref"]
                for name, part in refs["parts"].items()
                if "artifact_ref" in part
            },
        },
        operations=tuple(
            {**item, "tool": cast("OperationEntry", states["operation"].by_id[item["op"]]).tool}
            for item in sim["per_op"]
        ),
        coverage=CoverageReport(
            verdict=row["coverage"],
            covered=tuple(row["coverage_details"]["covered"]),
            uncovered=tuple(row["coverage_details"]["uncovered"]),
            occlusions=tuple(row["coverage_details"]["occlusions"]),
        ),
        round_trip=RoundTripReport(
            row["round_trip"], "ref_linear_ij", row["moves"], row["parsed_moves"]
        ),
        simulation=SimulationReport(
            verdict=sim["verdict"],
            a_only_mm3=sim["a_only_mm3"],
            b_only_mm3=sim["b_only_mm3"],
            common_mm3=sim["common_mm3"],
            iou=sim["common_mm3"] / volume if volume else 1.0,
            max_deviation_mm=sim["max_deviation_mm"],
            samples_evaluated=sim["samples_evaluated"],
            per_op=tuple(sim["per_op"]),
            floor_mm3=sim["min_resolvable_mm3"],
            floor_inputs=sim["min_resolvable_inputs"],
            budgets=sim["budgets"],
            findings=findings,
        ),
        collision=CollisionReport(
            state="checked",
            events=tuple(row["collision_details"]),
            verdict=collision["verdict"],
            samples_evaluated=collision["samples_evaluated"],
            subsample=collision["subsample"],
            booleans_evaluated=collision["booleans_evaluated"],
            checked_bodies=tuple(collision["checked_bodies"]),
            scene=tuple(collision["scene"]),
            potential_booleans=collision["potential_booleans"],
            work_by_operation=tuple(collision["work_by_operation"]),
            findings=findings[:1] if events else (),
        ),
        findings=findings,
    )


def run_request(request: dict[str, Any], *, timeout_s: float) -> Any:
    """One captured epoch, one owned job, then host-side freshness and projection."""
    deadline = time.monotonic() + min(120.0, timeout_s)
    from hephaestus.core.native_cam_cancel import current

    cancellation = current()
    if cancellation is not None:
        cancellation.check()
    from hephaestus.core.cam_check import (
        ProgramStatus,
        _capture,  # pyright: ignore[reportPrivateUsage]
        _PinnedResolver,  # pyright: ignore[reportPrivateUsage]
        _project,  # pyright: ignore[reportPrivateUsage]
        current_statuses,
    )
    from hephaestus.core.errors import AddressingError
    from hephaestus.core.project_store.cam import CamState

    kind = request["kind"]
    from hephaestus.core.project_store.layout import load_project

    layout = load_project(Path(request["root"]))
    historical = bool(request.get("historical"))
    requested = [request["setup_id"]] if kind == "setup" else request.get("setup_ids")
    partial = kind == "setup" or requested is not None
    # Fault injection and non-reference post cannot bypass the contained route.
    if request.get("fault") or request.get("simulate") is False or request.get("post") is None:
        raise ValueError("unsupported contained CAM option")
    from hephaestus.core.cam_check import REFERENCE_POST

    if request["post"] != REFERENCE_POST:
        raise ValueError("unsupported native post")
    rate = request.get("collision_subsample")
    if rate is None:
        rate = 8
    if type(rate) is not int or not 1 <= rate <= 8:
        raise ValueError("invalid native collision sample rate")
    resolver = None
    revision = 0
    states = None
    refusal = "native_check_unavailable"
    expected = None
    try:
        with open_store(layout) as store:  # noqa: SIM117 - retain store through capture scratch cleanup
            with tempfile.TemporaryDirectory(prefix="heph-native-capture-") as scratch:
                if historical:
                    raw_pinned = request.get("captured")
                    if not isinstance(raw_pinned, dict):
                        raise ValueError("incomplete historical CAM snapshot")
                    pinned = cast("dict[str, Any]", raw_pinned)
                    if not isinstance(pinned.get("input_refs"), dict):
                        raise ValueError("incomplete historical CAM snapshot")
                    from hephaestus.core.project_store.cam_snapshot import restore

                    archived = cast("Mapping[str, JSONValue]", pinned["input_refs"])
                    from hephaestus.core.project_store.publication import Publisher

                    states, registries = restore(layout, store, archived)
                    resolver = _PinnedResolver(
                        layout,
                        store,
                        Publisher(layout, store),
                        Path(scratch),
                        pinned=cast("Mapping[str, Mapping[str, JSONValue]]", pinned["pinned"]),
                        snapshot_ref="historical CAM snapshot",
                        input_refs=archived,
                        states=states,
                        registries=registries,
                    )
                else:
                    states, resolver, revision, _ = _capture(
                        layout, store, Path(scratch), native_strict=True
                    )
                active = [entry.id for entry in states["setup"].active]
                if requested is not None and (
                    len(set(requested)) != len(requested) or not set(requested) <= set(active)
                ):
                    unknown = next(
                        (item for item in requested if item not in active), "<duplicate>"
                    )
                    raise AddressingError(
                        f"no setup {unknown!r} is declared",
                        selector=unknown,
                        candidates=tuple(active),
                    )
                ids = active if requested is None else requested
                if not ids:
                    if kind == "program":
                        return (), partial
                    raise ValueError("no selected CAM setup")
                data = capture(
                    layout,
                    store,
                    ids,
                    collision_subsample=rate,
                    captured=resolver,
                    historical=historical,
                )
                refs = validate(data)["input_refs"]
                # The detached input is private to the host. No program text
                # exists in this file or in the controller output.
                with tempfile.TemporaryDirectory(prefix="heph-native-epoch-") as tmp:
                    path = Path(tmp) / "epoch.json"
                    path.write_bytes(data)
                    path.chmod(0o400)
                    dependency_root, dependency_sha = _dependency()
                    output, state = _directories(layout)
                    remaining = deadline - time.monotonic()
                    if remaining < 2:
                        from hephaestus.core.cam_check import CamSimTimeout

                        raise CamSimTimeout(
                            "contained native CAM check exceeded its deadline before admission",
                            setup_id=ids[0],
                            timeout_s=min(120.0, timeout_s),
                            moves_simulated=0,
                            ops_simulated=(),
                            lost=("native_job", "publication"),
                        )
                    profile = NativeProfile(seconds=min(120, int(remaining)))
                    expected = make_request(
                        path, output, state, dependency_root=dependency_root,
                        dependency_sha256=dependency_sha, profile=profile, deadline=deadline,
                    )
                    if cancellation is not None:
                        cancellation.check()
                    receipt = run_owned_epoch(
                        path,
                        output,
                        state,
                        dependency_root=dependency_root,
                        dependency_sha256=dependency_sha,
                        profile=profile,
                        deadline=deadline,
                        host_request=expected,
                    )
                    # The transport cannot choose the current invocation's identity.
                    # Check again here even if its implementation is substituted.
                    validate_receipt(receipt, expected)
                if receipt.get("status") != "success" or receipt.get("cleanup") != "confirmed":
                    # A confirmed terminal worker failure differs from a lost
                    # controller acknowledgement (which cannot certify a result).
                    refusal = (
                        "native_job_failed" if receipt.get("cleanup") == "confirmed"
                        else "native_check_unknown"
                    )
                    if receipt.get("status") == "timeout" and request.get("raise_timeout"):
                        from hephaestus.core.cam_check import CamSimTimeout

                        raise CamSimTimeout(
                            "contained native CAM check exceeded its deadline",
                            setup_id=ids[0],
                            timeout_s=profile.seconds,
                            moves_simulated=0,
                            ops_simulated=(),
                            lost=("removal_boolean", "surface_sampling", "publication"),
                        )
                    raise ValueError("native job not confirmed successful")
                result_path = receipt.get("published")
                if (
                    not isinstance(result_path, str)
                    or Path(result_path).parent != output
                    or Path(result_path).name != receipt["job"] + ".json"
                ):
                    raise ValueError("native published summary unavailable")
                summary = read_regular(Path(result_path), OUTPUT_MAX)
                if digest(summary) != receipt["stdout_sha256"]:
                    raise ValueError("native summary changed after publication")
                descriptor = canonical(
                    {"epoch_sha256": digest(data), "dependency_sha256": dependency_sha}
                )
                validated = validate_result(summary, receipt["binding"], descriptor, validate(data))
                result = validated["result"]
                toolchain = audited_toolchain()
                rows = tuple(_status(row, refs, toolchain, states) for row in result["setups"])
                if time.monotonic() >= deadline:
                    raise ValueError("native check deadline expired before return")
                if historical:
                    return rows[0] if kind == "setup" else (rows, partial)
                rows = current_statuses(layout, store, rows, complete=not partial)
                if time.monotonic() >= deadline:
                    raise ValueError("native check deadline expired before projection")
                # This lock is the linearization boundary with run cancellation.
                # A stop accepted before projection cannot later publish current;
                # a stop arriving after commit reports already_committed.
                from contextlib import nullcontext

                with cancellation.lock if cancellation is not None else nullcontext():
                    if cancellation is not None:
                        cancellation.check()
                    if (
                        kind == "program"
                        and not partial
                        and request.get("record", True)
                        and len(rows) == len(ids)
                        and not any(row.stale for row in rows)
                    ):
                        rows = _project(
                            store,
                            CamState(layout, store),
                            rows,
                            resolver,
                            states,
                            revision,
                            request_id=request["request_id"],
                            require_current=True,
                            deadline=deadline,
                            on_commit=(lambda: setattr(cancellation, "committed", True))
                            if cancellation is not None else None,
                        )
                rows = current_statuses(layout, store, rows, complete=not partial)
                if time.monotonic() >= deadline:
                    raise ValueError("native check deadline expired before return")
                return rows[0] if kind == "setup" else (rows, partial)
    except AddressingError:
        raise
    except Exception as exc:
        from hephaestus.core.cam_check import CamSimTimeout

        if isinstance(exc, CamSimTimeout) and request.get("raise_timeout"):
            raise
        from hephaestus.core.native_cam_cancel import CamStopped

        if isinstance(exc, CamStopped):
            refusal = "native_check_unknown"  # stop request alone is not terminal proof
        if isinstance(exc, NativeControllerUnknown):
            refusal = "native_check_unknown"
            if expected is not None:
                quarantine(expected)
        # Closed error vocabulary: native exceptions may contain parser input or
        # program text. Neither logs nor API results expose their messages.
        ids = (
            requested
            if requested is not None
            else (
                [entry.id for entry in states["setup"].active] if states is not None else ["<all>"]
            )
        )
        rows = tuple(
            ProgramStatus(
                setup_id=name,
                state="unresolvable",
                reason=refusal,
                detail="contained native check did not complete",
                refusals=({"reason": refusal, "data": {}},),
            )
            for name in ids
        )
        return rows[0] if kind == "setup" else (rows, partial)
