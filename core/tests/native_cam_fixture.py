"""Synthetic fixture builder, ONLY executed as a manager+bwrap native test actor.

30x20x6 block, blind bore radius 2.5 depth 4. A 10x10x80 fixture post
translated clear. Bore volume = pi*2.5**2*4; +1 overdepth removes 19.635 mm3
of design material, >10*1.5 gouge budget. No model or manufacturing claim.
"""

import base64
import sys
from pathlib import Path

sys.path.insert(0, "/native-site")
sys.path.insert(0, "/app")
from hephaestus.core.executor.sandbox.execution_mvp_protocol import canonical, decode


def build_fixture():
    from hephaestus.core.executor.runner import BuildRequest, assemble_build
    from hephaestus.core.executor.sandbox.native_cam_input import capture
    from hephaestus.core.executor.worker import execute_job
    from hephaestus.core.project_store.cam import CamState
    from hephaestus.core.project_store.layout import load_project, open_store
    from hephaestus.core.project_store.publication import Publisher
    from hephaestus.core.registry import merkle_digest
    from hephaestus.geom.step_io import quiet_messenger

    quiet_messenger()
    root = Path("/tmp/project")
    (root / "parts").mkdir(parents=True)
    config = 'name = "synthetic-native-drill"\nunits = "mm"\n'
    for kind in ("tools", "materials"):
        path = Path("/input/registries") / kind
        config += f'\n[registries.{kind}]\npath = "{path}"\ndigest = "{merkle_digest(path)}"\n'
    (root / "hephaestus.toml").write_text(config)
    scripts = {
        "work": """body = Pos(15,10,3) * Box(30,20,6)
body = body - Pos(10,10,4) * Cylinder(radius=2.5,height=4)
tag(body.faces().filter_by(GeomType.CYLINDER)[0], "drill_a")
top = [f for f in body.faces().filter_by(Axis.Z) if abs(f.center().Z - 6) < 1e-6][0]
tag(top, "datum_top")
part.geometry = body
""",
        "clamp": "part.geometry = Pos(5,5,40) * Box(10,10,80)\n",
    }
    for name, script in scripts.items():
        (root / "parts" / (name + ".py")).write_text(script)
    layout = load_project(root)
    store = open_store(layout)
    publisher = Publisher(layout, store)
    for name, script in scripts.items():
        out = Path("/tmp/build") / name
        # Already inside the manager/cgroup/bwrap actor: call the native build
        # implementation directly. No unsafe backend, subprocess or lifetime owner.
        result = execute_job({"part": name, "script": script, "out_dir": str(out), "mode": "build"})
        assert result["status"] == "ok", result["error"]
        build = assemble_build(BuildRequest(part=name, script=script), result, out_dir=out)
        outcome = publisher.publish_build(build, op_id="synthetic-build-" + name)
        assert outcome.kind == "current", outcome.details
    cam = CamState(layout, store)
    provenance = {"assumed": True, "reason": "synthetic analytic regression fixture"}
    cam.stock.declare(
        {
            "id": "stock",
            "kind": "rectangular",
            "extents_mm": [30.0, 20.0, 6.0],
            "origin_anchor": "work",
            "origin_offset_mm": [0.0, 0.0, 0.0],
            "material": "al-6061",
            "provenance": provenance,
        }
    )
    cam.fixtures.declare(
        {
            "id": "fixture",
            "members": [{"part": "clamp", "anchor": "clamp", "offset_mm": [-50.0, 0.0, 0.0]}],
            "provenance": provenance,
        }
    )
    cam.wcs.declare(
        {
            "id": "wcs",
            "code": "G54",
            "datum": "work:datum_top",
            "z_zero": "stock_top",
            "provenance": provenance,
        }
    )
    cam.setups.declare(
        {
            "id": "setup",
            "spindle_axis": "+Z",
            "order": 1,
            "stock": "stock",
            "fixture": "fixture",
            "wcs": "wcs",
            "tolerance": {
                "gouge_budget_mm3": 1.5,
                "rest_budget_mm3": 3.0,
                "max_deviation_mm": 0.5,
                "rejects_mm3": 1.5,
            },
            "provenance": provenance,
        }
    )
    cam.operations.declare(
        {
            "id": "drill",
            "setup": "setup",
            "kind": "drill",
            "feature": "work:drill_a",
            "tool": "drill_5mm_hss",
            "depth_mm": 4.0,
            "provenance": provenance,
        }
    )
    return capture(layout, store)


if __name__ == "__main__":
    req = decode(sys.stdin.buffer.read(8193))
    # No CAM emitter/parser runs in this builder. Dependency/build refusal detail
    # is test-only probe evidence, never a product error or native CAM program.
    try:
        epoch = build_fixture()
        result = {"epoch_b64": base64.b64encode(epoch).decode()}
    except BaseException as exc:
        import traceback

        result = {
            "fixture_refused": type(exc).__name__,
            "detail": str(exc),
            "trace": traceback.format_exc(),
        }
    sys.stdout.buffer.write(canonical({"binding": req["binding"], "result": result}))
