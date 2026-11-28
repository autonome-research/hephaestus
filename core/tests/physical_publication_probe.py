"""Deterministic normal-writer schedules; no timeout is a successful observation."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from hephaestus.core.assembly import AssemblyEvaluator
from hephaestus.core.physical_assembly import PhysicalAssembly
from hephaestus.core.project_store.layout import load_project, open_store
from hephaestus.core.project_store.locks import PROJECT_CONFIG_LOCK

from opstore import LeaseHeldError, sha256_bytes


def writer(project: Path, directory: Path, family: str) -> None:
    from opstore.leases import LeaseManager

    original = LeaseManager.acquire_exclusive

    def observe(self, ref, *args, **kwargs):
        try:
            return original(self, ref, *args, **kwargs)
        except LeaseHeldError:
            if ref == PROJECT_CONFIG_LOCK:
                (directory / "blocked").touch(exist_ok=True)
            raise

    LeaseManager.acquire_exclusive = observe
    if family == "spec":
        from hephaestus.core.cli import main

        raw = (project / "assembly.json").read_bytes()
        spec = json.loads(raw)
        spec["provenance"] += "; serialized normal reconcile"
        source = directory / "spec.json"
        source.write_text(json.dumps(spec))
        sys.argv = [
            "heph",
            "assembly",
            "physical",
            "reconcile",
            str(source),
            "--expected-spec-sha256",
            sha256_bytes(raw),
        ]
        assert main() == 0
        return
    layout = load_project(project)
    store = open_store(layout)
    try:
        if family == "source":
            from hephaestus.core.project_store.store import ProjectStore

            name = PhysicalAssembly(layout, store).spec()["instances"][0]["definition"]
            path = layout.part_path(name)
            raw = path.read_bytes()
            ProjectStore(layout, store).write_part(
                name,
                raw.decode() + "\n# normal writer\n",
                base_hash=sha256_bytes(raw),
                op_id="probe-source",
            )
        elif family == "reference":
            from hephaestus.core.project_store.references import ReferenceRegistry

            name = next(iter(PhysicalAssembly(layout, store).spec()["references"]))
            source = directory / "reference.txt"
            source.write_bytes((layout.references_dir / name).read_bytes() + b"\nnormal revision\n")
            ReferenceRegistry(layout, store).add_file(source, name=name)
        elif family == "globals":
            from hephaestus.agent_bridge.cad_ops import CadOps
            from hephaestus.core.executor.sandbox.probe import secure_backend

            raw = layout.globals_path.read_text()
            cad = CadOps(layout, store, backend=secure_backend(layout.store_root))
            answer = cad.edit_globals(
                expected_hash=sha256_bytes(raw.encode()),
                old_str=raw,
                new_str=raw + "\n# normal config revision\n",
                op_id="probe-globals",
            )
            assert answer["status"] == "applied", answer
        elif family == "constraint":
            from hephaestus.core.project_store.constraints import ConstraintSet

            ConstraintSet(layout, store).declare(
                {
                    "id": "second",
                    "kind": "no_interference",
                    "a": "base",
                    "b": "pin",
                    "provenance": {"assumed": True, "reason": "synthetic"},
                }
            )
        elif family == "failed-build":
            from hephaestus.core.executor.runner import BuildRequest, run_build
            from hephaestus.core.executor.sandbox.probe import secure_backend
            from hephaestus.core.project_store.publication import Publisher

            build = run_build(
                BuildRequest(part="base", script="raise ValueError('synthetic failure')"),
                backend=secure_backend(layout.store_root),
                out_dir=directory / "build",
            )
            assert build.result.status == "failed"
            assert (
                Publisher(layout, store).publish_build(build, op_id="probe-failure").kind
                == "failed"
            )
        elif family == "params":
            from hephaestus.agent_bridge.cad_ops._base import ParamStore

            params = ParamStore(layout, store)
            params.write(
                "project",
                None,
                {},
                expected_state_hash=params.read("project", None).state_hash,
                op_id="probe-params",
            )
        else:
            raise AssertionError(family)
    finally:
        store.close()


class NormalWriter:
    def __init__(self, project: Path, directory: Path, family="spec"):
        directory.mkdir()
        self.directory = directory
        self.process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), str(project), str(directory), family],
            cwd=project,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def blocked(self):
        deadline = time.monotonic() + 15
        while not (self.directory / "blocked").exists():
            assert self.process.poll() is None, self.process.communicate()
            if time.monotonic() >= deadline:
                raise AssertionError("normal writer never witnessed a conflicting lease")
            time.sleep(0.005)
        assert self.process.poll() is None

    def finish(self):
        out, err = self.process.communicate(timeout=25)
        assert self.process.returncode == 0, (out, err)
        return {
            "exit_code": self.process.returncode,
            "blocked": (self.directory / "blocked").exists(),
        }

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.communicate(timeout=10)


def schedules(layout, store, cad, directory: Path, monkeypatch):
    from hephaestus.agent_bridge.cad_ops import _exports
    from hephaestus.agent_bridge.cad_ops._base import CadOpError
    from hephaestus.core.errors import ValidationError

    rack = PhysicalAssembly(layout, store)
    results = {}
    children = []

    def start(label, family="spec"):
        child = NormalWriter(layout.root, directory / label, family)
        children.append(child)
        return child

    def export(label, ref=None):
        return cad.export_physical_assembly(artifact_ref=ref, target=label, op_id=label)

    try:
        initial = rack.capture()
        old_pointer = initial["artifact_ref"]
        evaluate = AssemblyEvaluator.evaluate

        def movement_first(self, *args, **kwargs):
            result = evaluate(self, *args, **kwargs)
            results["capture_movement_writer"] = start("capture-movement").finish()
            return result

        with monkeypatch.context() as m:
            m.setattr(AssemblyEvaluator, "evaluate", movement_first)
            try:
                rack.capture()
            except ValidationError:
                pass
            else:
                raise AssertionError("capture accepted movement before publication")
        assert rack.current()["artifact_ref"] == old_pointer
        results["capture_movement_refused"] = True
        guard = store.gc.admission_guard

        def late_capture(*args, **kwargs):
            child = start("capture-commit")
            child.blocked()
            return guard(*args, **kwargs)

        with monkeypatch.context() as m:
            m.setattr(store.gc, "admission_guard", late_capture)
            captured = rack.capture()
        assert not captured["stale"]
        results["capture_commit_writer"] = children[-1].finish()
        assert rack.current()["stale"]
        rack.capture()
        commit = _exports.ExportOps._commit_export

        def late_export(self, *args, **kwargs):
            results["export_movement_writer"] = start("export-movement").finish()
            return commit(self, *args, **kwargs)

        with monkeypatch.context() as m:
            m.setattr(_exports.ExportOps, "_commit_export", late_export)
            try:
                export("movement-refused")
            except CadOpError as exc:
                assert exc.reason == "stale_source"
            else:
                raise AssertionError("export accepted late movement")
        assert not list(layout.exports_dir.glob("movement-refused.*"))
        assert cad._export_row("movement-refused")["state"] == "FAILED"
        results["export_movement_refused_no_outputs"] = True
        rack.capture()
        create = _exports._create_confined
        fired = False

        def late_install(*args, **kwargs):
            nonlocal fired
            if not fired:
                fired = True
                child = start("export-commit")
                child.blocked()
            return create(*args, **kwargs)

        with monkeypatch.context() as m:
            m.setattr(_exports, "_create_confined", late_install)
            committed = export("commit-wins")
        results["export_commit_writer"] = children[-1].finish()
        assert rack.current()["stale"]
        assert len(committed["paths"]) == 5
        assert not json.loads(cad._export_row("commit-wins")["extra"])["historical"]
        replay = export("commit-wins")
        assert replay["historical"] and not replay["historical_at_commit"]
        historical = export("pinned", committed["snapshot_ref"])
        assert historical["historical"] and historical["historical_at_commit"]
        assert json.loads(cad._export_row("pinned")["extra"])["historical"]
        results["historical_wal_receipt"] = True
        rack.capture()
        count = 0

        def fail_install(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 3:
                raise OSError("injected installation failure")
            return create(*args, **kwargs)

        with monkeypatch.context() as m:
            m.setattr(_exports, "_create_confined", fail_install)
            try:
                export("exception")
            except OSError:
                pass
            else:
                raise AssertionError("exception not exercised")
        assert not list(layout.exports_dir.glob("exception.*"))
        assert cad._export_row("exception")["state"] == "FAILED"
        results["exception_cleanup"] = True
        assert not store.leases.holders(PROJECT_CONFIG_LOCK)
        return results
    finally:
        for child in children:
            child.close()


if __name__ == "__main__":
    writer(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
