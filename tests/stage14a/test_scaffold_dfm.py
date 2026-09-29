"""G14A8: actual init -> generated script -> published BRep -> DFM.

No separately authored box can stand in for the scaffold in this proof.
"""

from typing import Any

from hephaestus.agent_bridge.cad_ops import CadOps
from hephaestus.core.cli import main
from hephaestus.core.executor.sandbox.probe import secure_backend
from hephaestus.core.project_store.layout import load_project, open_store
from hephaestus.core.project_store.publication import Publisher


def test_actual_default_scaffold_build_resolves_its_process_and_runs_dfm(
    tmp_path: Any,
    monkeypatch: Any,
) -> None:
    root = tmp_path / "scaffold"
    assert main(["init", str(root)]) == 0
    source = (root / "parts" / "example.py").read_bytes()
    monkeypatch.chdir(root)
    # Trusted generated local script; registry predicates still use CadOps'
    # normal secure backend below, not this explicit build-only backend.
    assert main(["build", "example", "--unsafe-local-executor"]) == 0
    assert (root / "parts" / "example.py").read_bytes() == source
    layout = load_project(root)
    with open_store(layout) as store:
        publisher = Publisher(layout, store)
        artifact = publisher.current_bundle("example")["artifact_ref"]
        cad = CadOps(layout, store, backend=secure_backend(layout.store_root))
        target = cad.dfm_target("example")
        assert target.process == "cnc_router"
        assert target.source_artifact_ref == artifact
        result = cad.run_dfm("example")
        assert result["status"] == "ok"
        assert result["source_artifact_ref"] == artifact
        assert result["pack"]["registry_digest"] == target.pack.digest
        assert {row["rule_id"] for row in result["rules"]} == set(target.pack.rule_ids())
        assert all(row["status"] == "ok" and not row["findings"] for row in result["rules"])
