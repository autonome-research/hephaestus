"""Test peer for scripted-provider Pi integration; real ToolDispatcher, not a fake native result."""
import json
import sys
from pathlib import Path

from hephaestus.agent_bridge.cad_ops import CadOps
from hephaestus.agent_bridge.dispatch import Principal, ToolDispatcher
from hephaestus.core.executor.sandbox.probe import secure_backend
from hephaestus.core.project_store.layout import load_project, open_store
from hephaestus.core.project_store.store import ProjectStore

request = json.load(sys.stdin)
layout = load_project(Path(sys.argv[1]))
with open_store(layout) as store:
    cad = CadOps(layout, store, backend=secure_backend(layout.store_root))
    dispatcher = ToolDispatcher(ProjectStore(layout, store), cad=cad)
    result = dispatcher.dispatch(
        Principal(session_id=request['session_id'], profile='orchestrator', part=None), request,
    )
    sys.stdout.write(json.dumps(result, sort_keys=True))
