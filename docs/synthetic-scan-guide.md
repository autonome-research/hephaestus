# Synthetic contralateral scan: cosmetic/research walkthrough

**Not for people, diagnosis, prosthetic fitting, pressure distribution, gait, biocompatibility, load-bearing or manufacturing safety.** `leg-left.stl` is generated nonpatient test geometry (`tests/fixtures/synthetic_scenarios/scan/make_leg_scan.py`, SHA-256 `5bdd00484c7da439d12f7ffd7ef00375f5d19df3a5bc9434850511ba2c804596`). Its author declares millimetres, +Z long axis, +X asymmetry/bulge, project origin unchanged. These are fixture assumptions, not automatically inferred from an STL. There is no universal scan registration, anatomical interpretation or clinical tolerance here.

In a private disposable project, with the installed secure bwrap backend (no `--unsafe-local-executor`):

```sh
heph init /path/to/private-synthetic-project
cd /path/to/private-synthetic-project
heph import add /path/to/hephaestus-cam/tests/fixtures/synthetic_scenarios/scan/leg-left.stl --units mm --part leg_cover_left
heph build leg_cover_left --json
heph scan leg-left.stl --units mm --json
```

Create `parts/leg_cover_right.py` with ordinary `heph part create leg_cover_right --file /path/to/authored.py --json`, containing:

```python
# Synthetic cosmetic resemblance only. YZ reflection is *authored geometry*.
scan = import_mesh("leg-left.stl", units="mm")
left = mesh_to_solid(scan, intent="measurement_target")
part.geometry = mirror(left, about=Plane.YZ)
```

This fixture happens to be a watertight manifold that the `mesh_to_solid` validation accepts; most arbitrary patient/partial scans are not eligible for this solid/sewing/export path. Never use reflection as a rigid alignment transform. Align as posed only after separately declaring compatible coordinate orientation and origin; `principal` is refused for scans. If units, orientation, geometry validity or alignment is unknown, **stop/ask**, never infer fit.

```sh
heph build leg_cover_right --json
heph import list --json
heph scan check leg_cover_right leg-left.stl --units mm --align as_posed --json
```

`compare_to_scan(part="leg_cover_right",scan="leg-left.stl",units="mm",align="as_posed")` is the ordinary model tool and returns the same core two-directed sampled facts; the private deterministic SCRIPTED caller in the recorded run proves routing, **not natural-language/model interpretation**. The independent existing scenario (`tests/scenarios/test_scan_leg.py`, `_mesh_oracle.py`) checks both directed means/maxima within **0.001 mm** and unmirrored max within **1e-9 mm**, retaining its exact sample/method/refusal guards. Reuse its vertex-to-triangle mathematics, not the product's measured answers. Reusing the product's BRep sample *locations* in direction B is disclosed; it is **not** continuous Hausdorff distance. The authored mirror differs by a maximum around 9.856 mm scan→part and 9.609 mm part→scan on this fixture, not a tolerance or pass/fail criterion for a person.

`heph serve --web --project /path/to/private-synthetic-project` opens the normal built UI. In Properties, the project file-picker registers actual selected bytes and units; registration alone does not create a part. In Checks, enter the already-imported STL filename, select its recorded units, explicitly attest known as-posed orientation and press **Compare explicitly**. The read-only panel calls the same core comparator as CLI/tool, displays hashes, both directed means/maxima, method, counts, source script/build and limits; there is no automatic compare/build/prompt. Wrong registered units, missing declarations, unbuilt or stale source and incompatible input refuse. An external script edit becomes historical/unverified when freshness polling observes it; explicitly rebuild and explicitly compare again. Foreground polling is bounded (5-second interval plus read), not a promise during a suspended browser. Every fresh build read carries a server-authored input lease covering source, consumed configuration, effective parameters, toolchain, imports/admission units and publication provenance—not merely geometry. A comment-only edit/rebuild invalidates old results and outstanding comparison responses even when the artifact is identical and no intermediate stale state was observed. Read errors, observed source reverts and part switches also require an explicit fresh comparison; lease renewal cannot resurrect a discarded receipt. The server pins the acquired build operand and revalidates inputs after measurement, refusing races rather than retrying. The comparison receipt also binds the canonical scan hash, units, fixed as-posed alignment, no additional declared transform and deterministic sampling settings. Do not use a green general project placeholder check as scan evidence.

For this *validated sewn BRep only*, normal inert STEP and GLB export/download are supported. Reopen and inspect exported STEP millimetre/Z-up and export GLB metre/Y-up; viewport source GLB is millimetre/Z-up. An unsewn scan/point cloud has **no asserted watertight STEP export**. Editable script remains in `parts/`; no CAM program or machine emission is requested. Keep source file hash, admission units, authored script, artifact ref, alignment, sample settings and export history together. No patients, real providers or machine hardware are involved.
