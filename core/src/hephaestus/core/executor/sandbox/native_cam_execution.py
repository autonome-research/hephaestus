"""Native immutable-epoch adapter for the accepted manager/cgroup/bwrap controller.

No live project/store mount, no child-side projection, no legacy ownership path.
The published summary is historical sampled evidence, not current project status.
A caller must run cam_epoch freshness checks before conferring current authority.
"""

from __future__ import annotations

import base64
import math
import re
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hephaestus.core.project_store.cam import CamLedgerState
    from hephaestus.core.registry import RegistrySet

from . import execution_mvp as controller
from . import native_cam_closure as closure
from .execution_mvp_protocol import OUTPUT_MAX, Profile, canonical, decode, digest
from .native_cam_input import EPOCH_MAX, FrozenStore, blob_of, read_regular, validate

PROTOCOL = "heph-native-cam-2-no-emission"


@dataclass(frozen=True)
class NativeProfile(Profile):
    memory: int = 4 * 1024**3
    tasks: int = 1024
    seconds: int = 120
    cpu_percent: int = 200

    def validate(self) -> None:
        # 180s is the external test envelope, NEVER the check_program ceiling.
        for value, low, high in (
            (self.memory, 32 * 1024**2, 4 * 1024**3),
            (self.tasks, 8, 1024),
            (self.seconds, 2, 120),
            (self.cpu_percent, 1, 200),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError("native profile outside admitted range")


DEFAULT_PROFILE = NativeProfile()


def _keys(obj: Any, expected: set[str]) -> None:
    if type(obj) is not dict or set(obj) != expected:
        raise ValueError("native result schema")


def _number(value: Any, high: float = 1e15) -> float:
    if type(value) not in (int, float) or not 0 <= value <= high or not math.isfinite(value):
        raise ValueError("native finite nonnegative number required")
    return value


def _count(value: Any, high: int = 200000, low: int = 0) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("native count outside bounds")
    return value


def context(epoch: dict[str, Any]) -> tuple[Any, Mapping[str, CamLedgerState], RegistrySet]:
    from hephaestus.core.project_store.cam_snapshot import restore
    from hephaestus.core.project_store.layout import ProjectLayout, parse_manifest
    from hephaestus.core.registry._pins import read_pins

    store: Any = FrozenStore(epoch["blobs"])  # Read-only blob facade; no store writer exists.
    refs = epoch["input_refs"]
    config = store.blobs.get(refs["config"]).decode()
    layout = ProjectLayout(Path("/unavailable-project"), parse_manifest(config))
    if layout.manifest.units != "mm":
        raise ValueError("native CAM requires explicit millimetre project units")
    states, registries = restore(layout, store, refs)
    pins = read_pins(layout.root, config_text=store.blobs.get(refs["config"]).decode())
    for name in registries.names():
        registry = registries.get(name)
        if name not in pins or pins[name].digest != registry.digest or not registry.pinned:
            raise ValueError("native registry/config binding mismatch")
    active = {entry.id for entry in states["setup"].active}
    if not set(epoch["setup_ids"]) <= active:
        raise ValueError("native selected census mismatch")
    return store, states, registries


def validate_result(
    data: bytes, binding: dict[str, Any], descriptor: bytes, epoch: dict[str, Any]
) -> dict[str, Any]:
    """Host-only closed summary/epoch/scene/numerical-consistency validation."""
    from hephaestus.core.cam_check import NOT_CHECKED
    from hephaestus.core.limits import cam_min_resolvable_mm3
    from hephaestus.core.machining import resolve_feeds, sim_step_mm
    from hephaestus.core.project_store.cam import (
        FixtureEntry,
        OperationEntry,
        SetupEntry,
        StockEntry,
    )

    if not data or len(data) > OUTPUT_MAX:
        raise ValueError("native output byte cap")
    obj = decode(data)
    _keys(obj, {"binding", "result"})
    if (
        canonical(obj) != data
        or obj["binding"] != binding
        or digest(descriptor) != binding["input_sha256"]
    ):
        raise ValueError("native result binding mismatch")
    result = obj["result"]
    _keys(result, {"epoch_sha256", "scope", "setups"})
    if (
        result["epoch_sha256"] != digest(canonical(epoch))
        or result["epoch_sha256"] != decode(descriptor)["epoch_sha256"]
        or result["scope"] != "native_sampled_evidence_only"
    ):
        raise ValueError("native epoch/scope mismatch")
    rows = result["setups"]
    if (
        type(rows) is not list
        or any(type(r) is not dict for r in rows)
        or [r.get("setup") for r in rows] != epoch["setup_ids"]
    ):
        raise ValueError("native complete ordered census required")
    store, states, registries = context(epoch)
    for row in rows:
        _keys(
            row,
            {
                "setup",
                "program_sha256",
                "coverage",
                "coverage_counts",
                "coverage_details",
                "collision_details",
                "round_trip",
                "moves",
                "parsed_moves",
                "simulation",
                "collision",
                "collision_events",
                "max_overlap_mm3",
                "blocking",
            },
        )
        if type(row["program_sha256"]) is not str or not re.fullmatch(
            r"[0-9a-f]{64}", row["program_sha256"]
        ):
            raise ValueError("native program digest")
        if (
            row["round_trip"] != "round_trip_identical"
            or _count(row["moves"], low=1) != row["parsed_moves"]
            or type(row["parsed_moves"]) is not int
        ):
            raise ValueError("native round trip incomplete")
        if row["coverage"] not in ("covered", "uncovered"):
            raise ValueError("native coverage vocabulary")
        coverage = row["coverage_counts"]
        _keys(coverage, {"covered", "uncovered", "occlusions"})
        for value in coverage.values():
            _count(value)
        if (row["coverage"] == "covered") != (coverage["uncovered"] == 0):
            raise ValueError("native coverage census mismatch")
        setup = states["setup"].by_id[row["setup"]]
        if not isinstance(setup, SetupEntry):
            raise ValueError("invalid setup record")
        stock = states["stock"].by_id[setup.stock]
        fixture = states["fixture"].by_id[setup.fixture]
        if not isinstance(stock, StockEntry) or not isinstance(fixture, FixtureEntry):
            raise ValueError("invalid stock/fixture record")
        ops = [
            op
            for op in states["operation"].active
            if isinstance(op, OperationEntry) and op.setup == setup.id
        ]
        if not ops or not fixture.members:
            raise ValueError("native operation/scene is undeclared")
        from .native_cam_coverage import validate_coverage

        validate_coverage(row, epoch, store, states, stock, ops)
        tools = {op.id: registries.tools.get(op.tool) for op in ops}
        # ToolsIndex parsing already requires the holder; no missing-holder fallback.
        expected_scene = [f"fixture:{fixture.id}:{member.part}" for member in fixture.members]
        parts = {
            stock.origin_anchor.partition(":")[0],
            *(op.feature.partition(":")[0] for op in ops),
        }
        for part in sorted(parts):
            bundle = decode(
                store.blobs.get(blob_of(epoch["input_refs"]["parts"][part]["bundle_ref"]))
            )
            for tag in sorted(bundle["geometry_index"]["tags"]):
                if tag.startswith("keepout_"):
                    expected_scene.append(f"keepout:{part}:{tag}")
        collision = row["collision"]
        _keys(
            collision,
            {
                "verdict",
                "samples_evaluated",
                "subsample",
                "booleans_evaluated",
                "potential_booleans",
                "work_by_operation",
                "checked_bodies",
                "scene",
                "not_checked",
                "in_process_stock_not_modelled",
            },
        )
        if (
            collision["scene"] != expected_scene
            or collision["not_checked"] != list(NOT_CHECKED)
            or collision["in_process_stock_not_modelled"] is not True
            or type(collision["subsample"]) is not int
            or collision["subsample"] != epoch["collision_subsample"]
        ):
            raise ValueError("native scene/sample binding mismatch")
        work = collision["work_by_operation"]
        if (
            type(work) is not list
            or any(type(w) is not dict for w in work)
            or len(work) != len(ops)
            or {w.get("operation") for w in work} != set(tools)
        ):
            raise ValueError("native weighted collision census mismatch")
        samples = calls = 0
        all_bodies = set()
        for item in work:
            _keys(
                item,
                {
                    "operation",
                    "samples_evaluated",
                    "checked_bodies",
                    "potential_booleans",
                    "booleans_evaluated",
                },
            )
            tool = tools[item["operation"]]
            bodies = ["shank", "holder"] if tool.stickout_mm > tool.flute_length_mm else ["holder"]
            if item["checked_bodies"] != bodies:
                raise ValueError("native checked body mismatch")
            all_bodies.update(bodies)
            n = _count(item["samples_evaluated"], high=5000, low=1)
            count = n * len(bodies) * len(expected_scene)
            if (
                _count(item["potential_booleans"], high=10000000) != count
                or _count(item["booleans_evaluated"], high=10000000) != count
            ):
                raise ValueError("native collision accounting mismatch")
            samples += n
            calls += count
        if (
            collision["checked_bodies"] != [b for b in ("shank", "holder") if b in all_bodies]
            or _count(collision["samples_evaluated"], high=5000, low=1) != samples
            or _count(collision["booleans_evaluated"], high=10000000) != calls
            or _count(collision["potential_booleans"], high=10000000) != calls
        ):
            raise ValueError("native collision total mismatch")
        events = _count(row["collision_events"], high=calls)
        overlap = _number(row["max_overlap_mm3"])
        details = row["collision_details"]
        if type(details) is not list or len(details) != events:
            raise ValueError("native collision event census")
        seen_events = set()
        overlaps = []
        for event in details:
            _keys(event, {"move", "sample", "operation", "body", "scene_body", "overlap_mm3"})
            _count(event["move"], high=row["moves"] - 1)
            _count(event["sample"])
            op = event["operation"]
            if op not in tools:
                raise ValueError("native collision operation")
            bodies = next(w["checked_bodies"] for w in work if w["operation"] == op)
            if event["body"] not in bodies or event["scene_body"] not in expected_scene:
                raise ValueError("native collision identity")
            identity = (event["sample"], op, event["body"], event["scene_body"])
            if identity in seen_events or _number(event["overlap_mm3"]) <= 0:
                raise ValueError("native duplicate/empty collision event")
            seen_events.add(identity)
            overlaps.append(event["overlap_mm3"])
        if max(overlaps, default=0.0) != overlap:
            raise ValueError("native collision maximum mismatch")
        expected_collision = (
            "collision_at_samples" if events else "no_collision_at_samples_in_declared_scene"
        )
        if collision["verdict"] != expected_collision or (events == 0) != (overlap == 0):
            raise ValueError("native collision verdict mismatch")
        sim = row["simulation"]
        _keys(
            sim,
            {
                "verdict",
                "a_only_mm3",
                "b_only_mm3",
                "common_mm3",
                "max_deviation_mm",
                "samples_evaluated",
                "min_resolvable_mm3",
                "min_resolvable_inputs",
                "budgets",
                "per_op",
            },
        )
        budgets = dict(setup.tolerance)
        if canonical(sim["budgets"]) != canonical({k: float(v) for k, v in budgets.items()}):
            raise ValueError("native tolerance binding mismatch")
        for key in (
            "a_only_mm3",
            "b_only_mm3",
            "common_mm3",
            "max_deviation_mm",
            "min_resolvable_mm3",
        ):
            _number(sim[key])
        floor_inputs: list[tuple[float, dict[str, Any]]] = []
        for op in ops:
            tool = tools[op.id]
            feed = resolve_feeds(op, tool, stock.material)
            r = tool.diameter_mm / 2
            step = sim_step_mm(r)
            floor_inputs.append(
                (
                    cam_min_resolvable_mm3(step, r, feed.doc_mm),
                    {"operation": op.id, "step_mm": step, "r_mm": r, "doc_mm": feed.doc_mm},
                )
            )
        floor, operands = max(floor_inputs, key=lambda item: item[0])
        if (
            sim["min_resolvable_mm3"] != floor
            or canonical(sim["min_resolvable_inputs"]) != canonical(operands)
            or budgets["gouge_budget_mm3"] < floor
        ):
            raise ValueError("native resolution floor mismatch")
        per_op = sim["per_op"]
        if (
            type(per_op) is not list
            or any(type(p) is not dict for p in per_op)
            or len(per_op) != len(ops)
            or {p.get("op") for p in per_op} != set(tools)
        ):
            raise ValueError("native removal census mismatch")
        total = moves = 0
        for item in per_op:
            _keys(item, {"op", "samples", "moves"})
            total += _count(item["samples"], low=1)
            moves += _count(item["moves"], low=1)
        if _count(sim["samples_evaluated"], low=1) != total or moves != row["moves"]:
            raise ValueError("native removal accounting mismatch")
        expected = "matches_at_samples"
        if sim["b_only_mm3"] > budgets["gouge_budget_mm3"]:
            expected = "gouge_at_samples"
        elif sim["a_only_mm3"] > budgets["rest_budget_mm3"]:
            expected = "rest_at_samples"
        elif sim["max_deviation_mm"] > budgets["max_deviation_mm"]:
            expected = "unverifiable"
        blocking = (
            expected != "matches_at_samples"
            or events > 0
            or row["coverage"] != "covered"
            or coverage["occlusions"] > 0
        )
        if (
            sim["verdict"] != expected
            or type(row["blocking"]) is not bool
            or row["blocking"] != blocking
        ):
            raise ValueError("native numerical verdict mismatch")
    return obj


def run_epoch(
    epoch_path: Path,
    output: Path,
    state: Path,
    *,
    dependency_root: Path,
    dependency_sha256: str,
    profile: NativeProfile = DEFAULT_PROFILE,
    host_request: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Local foundation API, historical evidence only. No implicit dependency path."""
    started = time.monotonic()
    profile.validate()
    data = read_regular(epoch_path, EPOCH_MAX)
    epoch = validate(data)
    if host_request is not None:
        from .native_cam_host_protocol import validate_request

        validate_request(host_request)
        if (host_request["epoch_sha256"] != digest(data)
                or host_request["epoch"] != str(epoch_path.absolute())
                or host_request["output"] != str(output.absolute())
                or host_request["state"] != str(state.absolute())
                or host_request["dependency_root"] != str(dependency_root.absolute())
                or host_request["dependency_sha256"] != dependency_sha256
                or profile.seconds > host_request["seconds"]):
            raise ValueError("native host request mismatch")
    context(epoch)  # Refuse corrupt/missing registries/census before creating an intent.
    closure.verify(dependency_root, dependency_sha256)
    descriptor = canonical({"epoch_sha256": digest(data), "dependency_sha256": dependency_sha256})
    state = controller.private_dir(state)
    descriptor_path = state / ("input-" + digest(descriptor) + ".json")
    if descriptor_path.exists():
        if descriptor_path.read_bytes() != descriptor:
            raise ValueError("native descriptor drift")
    else:
        controller.save(descriptor_path, decode(descriptor))

    def prepare(
        jobdir: Path, job: str, resource: Profile, frozen_descriptor: bytes
    ) -> tuple[dict[str, Any], list[str]]:
        inputs = jobdir / "inputs"
        inputs.mkdir(mode=0o700)
        (inputs / "epoch.json").write_bytes(data)
        (inputs / "epoch.json").chmod(0o400)
        source = jobdir / "source"
        source.mkdir(mode=0o700)
        here = Path(__file__).resolve().parent
        repo = here.parents[5]
        # Source-only package closure: no live data, installed .pth, credentials,
        # binaries or arbitrary repo mounts. Every byte is bound in sources.json.
        roots = [(repo / "core/src", ""), (repo / "opstore/src", "")]
        manifest = {"dependency_manifest": dependency_sha256}
        total = 0
        for root, _ in roots:
            for path in sorted(root.rglob("*.py")):
                if path.is_symlink():
                    raise ValueError("source symlink")
                rel = str(path.relative_to(root))
                content = path.read_bytes()
                total += len(content)
                if total > 16 * 1024**2 or len(manifest) > 2048:
                    raise ValueError("native source closure cap")
                target = source / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                target.chmod(0o400)
                manifest[rel] = digest(content)
        limits = (repo / "schemas/bridge_limits.json").read_bytes()
        limits_path = source / "hephaestus/core/_data/bridge_limits.json"
        limits_path.parent.mkdir(parents=True, exist_ok=True)
        limits_path.write_bytes(limits)
        limits_path.chmod(0o400)
        manifest["hephaestus/core/_data/bridge_limits.json"] = digest(limits)
        worker = (here / "native_cam_worker.py").read_bytes()
        (source / "native_cam_worker.py").write_bytes(worker)
        (source / "native_cam_worker.py").chmod(0o400)
        manifest["native_cam_worker.py"] = digest(worker)
        controller.save(jobdir / "sources.json", manifest)
        config = asdict(resource)
        req = {
            "binding": {
                "protocol": PROTOCOL,
                "job": job,
                "input_sha256": digest(frozen_descriptor),
                "config_sha256": digest(canonical(config)),
                "source_sha256": digest(canonical(manifest)),
            },
            "config": config,
            "input_b64": base64.b64encode(frozen_descriptor).decode("ascii"),
        }
        return req, closure.sandbox(dependency_root, source, inputs)

    def final_validation(data: bytes, binding: dict[str, Any], descriptor: bytes) -> dict[str, Any]:
        closure.verify(dependency_root, dependency_sha256)
        return validate_result(data, binding, descriptor, epoch)

    return controller.run(
        descriptor_path,
        output,
        state,
        profile,
        _input_validator=decode,
        _prepare=prepare,
        _result_validator=final_validation,
        _started=started,
        _host_request=host_request,
    )
