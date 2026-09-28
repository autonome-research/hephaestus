"""Required image identity for G14C-16/22; never infer it from the kernel alone."""

import json
import re
from pathlib import Path

import pytest
from hephaestus.core.cam_check import simulation_provenance

pytestmark = pytest.mark.pinned_image


def test_cam_evidence_names_the_running_digest_and_kernel() -> None:
    running = simulation_provenance()
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", str(running["container_image"])), (
        "G14C-16/22 require the pinned CI image; an unpinned host is not evidence"
    )
    sidecar = json.loads((Path(__file__).parent / "goldens/simulation.sidecar.json").read_text())
    assert sidecar == running, "the simulation golden was not recorded on this pinned image"
