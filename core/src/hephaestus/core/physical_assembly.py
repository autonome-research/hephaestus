"""Physical instance census over the existing project store and assembly evaluator.

Authored assembly.json is operator-controlled; the CAS snapshot is immutable. Reference
changes never rewrite geometry or silently reconcile the authored source contract.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from hephaestus.core.assembly import AssemblyEvaluator
from hephaestus.core.errors import ValidationError
from hephaestus.core.project_store.layout import ProjectLayout
from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK, LockManager
from hephaestus.core.project_store.publication import Publisher
from hephaestus.core.project_store.references import ReferenceRegistry
from hephaestus.core.project_store.retention import last_failure_pointer
from hephaestus.core.project_store.store import blob_hash_of_ref
from hephaestus.geom.kinematics import RigidTransform, transformed_shape

from opstore import OpStore, canonical_json, sha256_bytes, sha256_canonical_json

POINTER = "physical-assembly-current"
KIND = "physical-assembly"


def _refuse(message: str) -> None:
    raise ValidationError(message, kind="contract")


def _digest(path: Path) -> str:
    return (
        sha256_bytes(path.read_bytes()) if path.is_file() and not path.is_symlink() else "missing"
    )


class PhysicalAssembly:
    def __init__(self, layout: ProjectLayout, store: OpStore):
        self.layout, self.store = layout, store
        self.publisher = Publisher(layout, store)
        self.registry = ReferenceRegistry(layout, store)

    @property
    def path(self) -> Path:
        return self.layout.root / "assembly.json"

    def write_spec(self, raw: bytes, *, expected: str | None = None) -> None:
        """Create or reconcile through the same lease as capture/export publication."""
        with LockManager(self.store).holding(PROJECT_CONFIG_LOCK):
            self.spec(raw)
            if expected is None:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as out:
                    out.write(raw)
                return
            if _digest(self.path) != expected:
                _refuse("assembly spec preimage changed; reconciliation refused")
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix="assembly-reconcile-", dir=self.layout.root, delete=False
            ) as out:
                staging = Path(out.name)
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
            try:
                if _digest(self.path) != expected:
                    _refuse("assembly spec raced reconciliation")
                staging.replace(self.path)
            finally:
                staging.unlink(missing_ok=True)

    def spec(self, raw: bytes | None = None) -> dict[str, Any]:
        if raw is None:
            if _digest(self.path) == "missing":
                _refuse("assembly.json absent or symlink; operator must create it")
            raw = self.path.read_bytes()
        try:
            spec = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise ValidationError("malformed assembly.json", kind="contract") from exc
        if not isinstance(spec, dict) or set(spec) != {
            "rack_id",
            "units",
            "provenance",
            "references",
            "sources",
            "instances",
        }:
            _refuse(
                "assembly.json needs rack_id, units, provenance, references, sources, instances"
            )
        if (
            not isinstance(spec["rack_id"], str)
            or not spec["rack_id"]
            or spec["units"] != "mm"
            or self.layout.manifest.units != "mm"
        ):
            _refuse("physical assembly requires a rack ID and project/assembly millimetres")
        if not isinstance(spec["provenance"], str) or not spec["provenance"].strip():
            _refuse("assembly provenance required")
        refs = spec["references"]
        if (
            not isinstance(refs, dict)
            or not refs
            or any(not isinstance(n, str) or not isinstance(h, str) for n, h in refs.items())
        ):
            _refuse("explicit registered reference name -> sha256 bindings required")
        sources = spec["sources"]
        if not isinstance(sources, dict) or any(
            not isinstance(n, str) or r not in refs for n, r in sources.items()
        ):
            _refuse("sources must map every definition to a consumed registered reference")
        rows = spec["instances"]
        if not isinstance(rows, list) or not rows or len(rows) > 128:
            _refuse("physical assembly needs 1..128 explicit instances")
        ids: set[str] = set()
        classes: dict[str, str] = {}
        for row in rows:
            if not isinstance(row, dict) or set(row) != {
                "id",
                "definition",
                "role",
                "component_class",
                "transform",
            }:
                _refuse("instance needs id, definition, physical/reference role, class, transform")
            name, definition, role = row["id"], row["definition"], row["role"]
            category = row["component_class"]
            if not isinstance(category, str) or not category.strip() or len(category) > 128:
                _refuse("instance component_class must be a nonempty authored string")
            if (
                not isinstance(name, str)
                or not name
                or name in ids
                or not isinstance(definition, str)
                or definition not in self.layout.part_names()
                or role not in ("physical", "reference")
            ):
                _refuse("duplicate/invalid instance ID, unknown part definition or role")
            if definition in classes and classes[definition] != category:
                _refuse("one definition cannot carry different component classes")
            classes[definition] = category
            ids.add(name)
            self.transform(row)
        if set(sources) != {row["definition"] for row in rows}:
            _refuse("every definition must name its actual source reference")
        return spec

    @staticmethod
    def transform(row: dict[str, Any]) -> RigidTransform:
        values = row["transform"]
        if (
            not isinstance(values, list)
            or len(values) != 3
            or any(not isinstance(r, list) or len(r) != 4 for r in values)
        ):
            _refuse("transform must be three [rotation row, translation_mm] rows")
        if any(
            isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
            for r in values
            for x in r
        ):
            _refuse("transform contains nonfinite or nonnumeric coordinates")
        r = [[float(x) for x in line] for line in values]
        # A mirrored, scaled, or skewed shape is not a rigid physical placement.
        for i in range(3):
            for j in range(3):
                dot = sum(r[i][k] * r[j][k] for k in range(3))
                if abs(dot - (1.0 if i == j else 0.0)) > 1e-7:
                    _refuse("transform rotation must be orthonormal")
        det = sum(
            r[0][k]
            * (r[1][(k + 1) % 3] * r[2][(k + 2) % 3] - r[1][(k + 2) % 3] * r[2][(k + 1) % 3])
            for k in range(3)
        )
        if abs(det - 1.0) > 1e-7:
            _refuse("transform must preserve handedness")
        return RigidTransform(tuple(tuple(line) for line in r))  # type: ignore[arg-type]

    def inputs(self, spec: dict[str, Any]) -> dict[str, Any]:
        state = self.registry.state()
        entries = state.by_name
        refs = {}
        for name, expected in sorted(spec["references"].items()):
            entry = entries.get(name)
            if entry is None or entry.sha256 != expected or not self.store.blobs.has(entry.blob):
                _refuse(f"reference {name!r} absent/changed: operator reconciliation required")
            # The registered CAS bytes are the consumed authority. An edited file copy
            # cannot be described as the registered reference either.
            if _digest(self.layout.references_dir / name) != expected:
                _refuse(f"reference {name!r} file differs from admitted bytes; reconcile")
            refs[name] = {
                "sha256": expected,
                "artifact_ref": entry.artifact_ref,
                "bytes": entry.size_bytes,
                "admission_state": state.blob,
            }
        parts = {}
        for name in sorted({row["definition"] for row in spec["instances"]}):
            source_ref = spec["sources"][name]
            script = self.layout.part_path(name)
            if (
                script.is_symlink()
                or not script.is_file()
                or ("# assembly_reference_sha256: " + spec["references"][source_ref]).encode()
                not in script.read_bytes().splitlines()
            ):
                _refuse(f"part {name!r} script lacks current reference hash; reconcile and rebuild")
            build = self.publisher.current_result(name)
            freshness = self.publisher.freshness(name)
            if (
                build is None
                or build.artifact_ref is None
                or freshness is None
                or not freshness.fresh
            ):
                _refuse(f"part {name!r} has no fresh secure published build; rebuild explicitly")
            projection_stale = self.publisher.projections.state().stale.get(name)
            if projection_stale:
                _refuse(f"part {name!r} has stale project inputs: {projection_stale}")
            bundle = self.publisher.current_bundle(name)
            if bundle is None:
                _refuse(f"part {name!r} has no published bundle")
            parts[name] = {
                "artifact_ref": build.artifact_ref,
                "source_reference": source_ref,
                "input_hashes": build.input_hashes.to_json(),
                "bundle": sha256_canonical_json(bundle),
                "last_failure_record": self.store.blobs.read_pointer(last_failure_pointer(name)),
                "params_pointer": self.store.blobs.read_pointer("part-params:" + name),
            }
        constraints = AssemblyEvaluator(self.layout, self.store).constraints.state()
        if not constraints.active:
            _refuse("no active assembly constraints")
        return {
            "spec": _digest(self.path),
            "manifest": _digest(self.layout.manifest_path),
            "globals": _digest(self.layout.globals_path),
            "project_params_pointer": self.store.blobs.read_pointer("project-params"),
            "references": refs,
            "parts": parts,
            "constraints": sha256_canonical_json([e.to_json() for e in constraints.entries]),
            "generation": constraints.generation,
        }

    def current(self) -> dict[str, Any] | None:
        blob = self.store.blobs.read_pointer(POINTER)
        if blob is None:
            return None
        snapshot = json.loads(self.store.blobs.get(blob))
        try:
            current = self.inputs(self.spec())
            stale = [] if current == snapshot["inputs"] else ["assembly inputs changed"]
        except (ValidationError, OSError, KeyError) as exc:
            stale = [str(exc)]
        return {"artifact_ref": f"artifact:{KIND}:{blob}", "snapshot": snapshot, "stale": stale}

    def capture(self) -> dict[str, Any]:
        """Compute outside the lease; compare and publish inside one writer boundary."""
        with LockManager(self.store).holding(PROJECT_CONFIG_LOCK):
            spec = self.spec()
            before = self.inputs(spec)
        transforms = {row["definition"]: self.transform(row) for row in spec["instances"]}
        # Existing constraint anchors name definitions; ambiguous reused definitions
        # must not silently measure the first of multiple placements.
        if len(transforms) != len(spec["instances"]):
            _refuse("checks address parts: repeated definitions need distinct part definitions")
        evaluator = AssemblyEvaluator(self.layout, self.store)
        status = evaluator.evaluate(record=False, transforms=transforms)
        if status.blocking():
            _refuse(f"assembly checks blocking: {status.blocking()}")
        with LockManager(self.store).holding(PROJECT_CONFIG_LOCK):
            after = self.inputs(self.spec())
            if before != after:
                _refuse("assembly inputs raced capture; no snapshot published")
            snapshot = {
                "schema": 1,
                "rack_id": spec["rack_id"],
                "units": "mm",
                "provenance": spec["provenance"],
                "instances": spec["instances"],
                "inputs": before,
                "checks": status.to_json(),
                "bom": self.bom(spec),
                "class_totals": dict(
                    sorted(
                        Counter(
                            row["component_class"]
                            for row in spec["instances"]
                            if row["role"] == "physical"
                        ).items()
                    )
                ),
            }
            self.store.gc.admission_guard()
            blob = self.store.blobs.put(canonical_json(snapshot).encode())
            self.store.gc.pin(blob)
            for record in before["parts"].values():
                self.store.gc.link(blob, blob_hash_of_ref(record["artifact_ref"]))
            for record in before["references"].values():
                self.store.gc.link(blob, blob_hash_of_ref(record["artifact_ref"]))
            old = self.store.blobs.read_pointer(POINTER)
            self.store.blobs.cas_swap(POINTER, old, blob)
            return {"artifact_ref": f"artifact:{KIND}:{blob}", "snapshot": snapshot, "stale": []}

    @staticmethod
    def bom(spec: dict[str, Any]) -> list[dict[str, Any]]:
        counts = Counter(
            row["definition"] for row in spec["instances"] if row["role"] == "physical"
        )
        return [
            {
                "definition": name,
                "component_class": next(
                    r["component_class"] for r in spec["instances"] if r["definition"] == name
                ),
                "quantity": count,
                "unit": "each",
                "material": None,
                "density": None,
                "vendor": None,
                "instance_ids": [
                    r["id"]
                    for r in spec["instances"]
                    if r["role"] == "physical" and r["definition"] == name
                ],
            }
            for name, count in sorted(counts.items())
        ]

    def files(self, snapshot: dict[str, Any]) -> dict[str, bytes]:
        """One frozen census produces renderer/interchange/STEP/document bytes."""
        from build123d import Compound
        from build123d.exporters3d import export_step
        from hephaestus.core.executor.artifact_geometry import load_brep_shape
        from hephaestus.core.render.bundle import resolve_selection
        from hephaestus.core.render.channels import scene_from_shape
        from hephaestus.core.render.gltf import export_gltf, export_interchange_gltf, validate_gltf
        from hephaestus.core.render.gltf_publish import _mint_bundle
        from hephaestus.core.render.selection import build_selection_catalog
        from hephaestus.core.render.tessellate import Tessellation

        # Geometry loading consumes ONLY frozen refs, never current part pointers.
        with tempfile.TemporaryDirectory(prefix="heph-rack-", dir=self.layout.store_root) as tmp:
            solids = []
            labels = {}
            for row in snapshot["instances"]:
                if row["role"] != "physical":
                    continue
                ref = snapshot["inputs"]["parts"][row["definition"]]["artifact_ref"]
                shape = load_brep_shape(
                    self.store.blobs.get(blob_hash_of_ref(ref)), scratch_dir=Path(tmp)
                )
                placed = transformed_shape(shape, self.transform(row))
                if not placed.solids():
                    _refuse(f"physical instance {row['id']!r} has no solids")
                for i, solid in enumerate(placed.solids()):
                    label = f"{row['id']}/{row['definition']}/solid_{i + 1}"
                    labels[len(solids)] = label
                    solid.label = label
                    solids.append(solid)
            if not solids:
                _refuse("no physical solids")
            shape = Compound(children=solids, label=snapshot["rack_id"])
            dest = Path(tmp) / "rack.step"
            export_step(shape, dest)
            # Renderer is mm/Z-up; interchange is metres/Y-up. Both see the
            # same placed compound; neither applies the instance transform twice.
            scene = scene_from_shape(shape)
            tess = Tessellation(solids=tuple(s.tessellation for s in scene.solids))
            catalog = build_selection_catalog(tess, labels=labels)
            ref = f"artifact:{KIND}:{sha256_bytes(canonical_json(snapshot).encode())}"
            if not self.store.blobs.has(blob_hash_of_ref(ref)):
                _refuse("snapshot is not durably stored")
            bundle = _mint_bundle(
                self.store, ref, tess=tess, catalog=catalog, view="iso", width=640, height=480
            )
            resolve_selection(self.store, bundle.bundle_ref, expected_source_artifact_ref=ref)
            renderer = export_gltf(
                shape,
                catalog,
                bundle_ref=bundle.bundle_ref,
                source_artifact_ref=ref,
                selection_table_ref=bundle.selection_table_ref,
                tess=tess,
                labels=labels,
                scene=scene,
            )
            validate_gltf(renderer, expected_solid_count=len(solids))
            body = {
                "kind": "physical-rack-bom",
                "snapshot_ref": ref,
                "rack_id": snapshot["rack_id"],
                "units": snapshot["units"],
                "inputs": snapshot["inputs"],
                "checks": snapshot["checks"],
                "rows": snapshot["bom"],
                "class_totals": snapshot.get("class_totals", {}),
            }
            md = (
                "# Physical rack BOM — "
                + snapshot["rack_id"]
                + "\n\nSnapshot: "
                + ref
                + "\n\n"
                + "\n".join(
                    f"- {r['definition']}: {r['quantity']} each "
                    f"({', '.join(r['instance_ids'])}); material/vendor unknown"
                    for r in snapshot["bom"]
                )
                + "\n\nPublished definition sources:\n"
                + "\n".join(
                    f"- {name}: {record['artifact_ref']} "
                    f"(script {record['input_hashes']['script']})"
                    for name, record in sorted(snapshot["inputs"]["parts"].items())
                )
                + "\n\nRegistered reference bytes:\n"
                + "\n".join(
                    f"- {name}: {record['sha256']}"
                    for name, record in sorted(snapshot["inputs"]["references"].items())
                )
                + "\n"
            )
            return {
                "step": dest.read_bytes(),
                "glb": export_interchange_gltf(shape, labels=labels),
                "renderer.glb": renderer,
                "bom.json": canonical_json(body).encode(),
                "bom.md": md.encode(),
            }
