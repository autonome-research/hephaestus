<!--
Copyright 2026 The Hephaestus Authors
SPDX-License-Identifier: Apache-2.0
-->

# 01 — Part-Script Contract

The contract every Hephaestus part script is written against, and the contract
the executor MUST implement. It is deliberately source-compatible with the two
recovered Smith scripts (`cat_step_shelf`, `cat_step_gusset`) except where
noted EXTENSION; those scripts are held as private CI fixtures (see
`repo_conventions.md`) mounted at `corpus/reference/` only inside the isolated
private verifier and MUST execute under this contract unmodified in the
restricted reference-parity portion of
Gate G0B; ordinary PRs use public clean-room fixtures.

## 1. Execution model

A part script is a Python module executed top-to-bottom, statement by
statement, in a namespace pre-populated by the executor. There are no imports
in part scripts; the injected namespace is the entire API surface. The script
communicates its output by assigning to `part.*`.

## 2. Injected namespace

- **build123d, complete.** Everything from `from build123d import *`:
  `Box`, `Polyline`, `make_face`, `extrude`, `fillet`, `chamfer`, `Pos`,
  `Rot`, `Plane`, `Axis`, `Align`, `Color`, `Compound`, selectors
  (`.faces()`, `.edges()`, `.sort_by()`, `.filter_by()`), booleans via
  `+ - &`, joints, etc. Hephaestus does not wrap or rename build123d.
- **`math`** (observed in use: `math.sqrt`, `math.degrees`, `math.atan2`).
- **`Param`, `PARAMS`, `p`** — bounded parameters (§3).
- **`hc`** — project-shared constants (§4).
- **`part`** — the output object (§5).
- **`tag`** — topology tagging (§5.3).
- **`check`, `CHECKS`, `approx`** — EXTENSION, persistent assertions and the
  deterministic numeric comparison helper used by those assertions (§6).
- **`import_step(name)`** — EXTENSION (`INGEST.md` §1), the imported STEP solid
  as a term in the expression. `name` MUST be a string literal path relative to
  the project's `imports/`; the executor resolves, hashes and stages the file
  before the worker runs, so this is not script I/O and `open` stays absent.
- **`import_mesh(name, units=…)`** — EXTENSION (`MESH_INGEST.md` §1.1, Stage
  12A), a triangle mesh from `imports/` as a **`MeshAsset`**, not a shape. Both
  arguments MUST be string literals: the path for the same reason
  `import_step`'s is, and the unit because §1.5 bakes its scale into the staged
  geometry before the build runs, so a unit the freeze cannot read is a unit the
  geometry cannot be staged at. `units` is required and comes from the closed
  set `{"mm", "cm", "m", "in"}` — STL, PLY, OBJ and OFF carry no unit, the
  engine is millimetres throughout, and inferring one from the bounding box is a
  guess dressed as a measurement. Omitting it is `mesh_units_undeclared`. A
  `MeshAsset` is a **measurement target**, not geometry: it carries counts, a
  bbox, and a quality record whose every defect is measured and named rather
  than repaired, and it is refused at `part.geometry`. Converting one to a solid
  is `mesh_to_solid` (12B), behind a mandatory validity gate.
- **`import_point_cloud(name, units=…)`** — EXTENSION (`MESH_INGEST.md` §2.3,
  Stage 12A), an `.xyz` point cloud as a **`PointCloudAsset`**. Same grammar,
  same closed unit set. It is a distinct kind because it is not a shape: no
  faces, no volume, no area, no topology, and the record carries none of those
  names. Passing one where a shape is expected is `point_cloud_not_a_shape`.
- **`mesh_to_solid(asset, intent=…)`** — EXTENSION (`MESH_INGEST.md` §4.3,
  Stage 12B), a `MeshAsset` sewn into a B-rep solid, **behind a mandatory
  validity gate**. `intent` is required and comes from the closed set
  `{"measurement_target", "boolean_operand"}`; there is no `"offset_operand"`
  and there will not be one, because offsetting a mesh-derived solid was
  measured returning a sealed, genus-0, plausible solid whose volume is five
  million times too small (§4.2). The sew runs under a killable-subprocess
  ceiling (`mesh_sew_timeout`), and a `BRepCheck_Analyzer.IsValid()` verdict of
  False refuses `mesh_solid_invalid` carrying the analyzer's status list and the
  §3 quality record. The result refuses `offset` / `shell` / `thicken` /
  `fillet` / `chamfer` on itself (`mesh_derived_operation_refused`, §5.1);
  a boolean against authored geometry is the one operation §5.1 measured as
  working, and it is not refused.
- **`section_polylines(asset, plane, spacing=…)`** — EXTENSION
  (`MESH_INGEST.md` §5.3, Stage 12B), the ordered contours where a plane crosses
  a scan. `plane` is a `Plane` or an `(origin, normal)` pair. A contour that does
  not close comes back **open**, flagged `open_section_contour`, and is never
  joined end to end: the plane crossed a hole in the scan, and closing it would
  fabricate limb surface the scanner never saw. A plane that misses is
  `empty_section`, not an empty success. `spacing` resamples by arc length and
  is recorded on each returned record.
- **`loft_sections(polylines, closed=True)`** — EXTENSION (`MESH_INGEST.md`
  §5.2, Stage 12B), the section → B-spline → loft helper. It returns an ordinary
  **analytic** `Solid`, which is the whole point: `offset`, `thicken` and
  `fillet` on it are plain build123d, working on authored geometry rather than
  on a facet soup. An open contour is refused `open_section_contour`, and a loft
  the kernel leaves uncapped is refused `mesh_solid_invalid`. It exists as an
  injected helper rather than as script code because `GeomAPI_PointsToBSpline`
  is unreachable from a part script — see the next bullet.
- Nothing else. `open`, `__import__`, filesystem and network access are
  absent; attempting them is a build error. That rule is exactly why the five
  terms above are listed: a part script has no route to `trimesh`, to
  `GeomAPI_PointsToBSpline`, to `BRepBuilderAPI_Sewing`, to any other OCP
  symbol, or to the filesystem, so a mesh capability that were not injected here
  would be unreachable from a script rather than merely undocumented. Stage 12B
  asserts this as an **exact set equality** on the injected names (G12B.29), so
  an undocumented addition fails a gate just as a missing one does.

**A note, and a note precisely so no reader mistakes it for a change.** The
namespace gains no name and loses none. One *derived* constant is exported from
`namespace.py`: `SELECTOR_NAMES`, the injected key set minus the two dunder keys
and minus the harness handles (`p`, `part`, `tag`, `hc`, `check`, `CHECKS`,
`import_step`, `import_mesh`, `import_point_cloud`, `mesh_to_solid`,
`section_polylines`, `loft_sections`, `approx`). All five mesh
terms join the handles for exactly the `import_step` reason and one stronger: a
selector addresses topology, and mesh topology carries no identity at all
(`MESH_INGEST.md` §2.4). The three 12B terms have a second reason of their own —
each of them *makes* geometry, and a selector names a region of geometry already
built. So `SELECTOR_NAMES` is unchanged by Stage 12, in both waves, and G12B.29
asserts that too.
`PARTS_STORE.md` §2.1's parse-time rule for a store
generator's `interface` region has to cite a *static* set, and `build_namespace`
assembles the real one at execution time from `build123d.__all__`. It is pinned
by that equation, so there is one definition of the namespace and not two, and a
build123d upgrade cannot silently widen or narrow what an interface selector may
name. Excluding the handles restates the existing contract rather than adding
policy: `hc` / `check` / `CHECKS` are already forbidden in a store generator and
`p` is the bind region's alone.

## 3. Parameters

```python
PARAMS = {
    "groove_count":     Param(5,   min=2,   max=10),
    "groove_width":     Param(3.0, min=2,   max=6),
    "brace_slot_clear": Param(0.3, min=0.0, max=0.8),
}
```

`Param(default, min=..., max=..., doc="", step=None)` declares a bounded
numeric parameter (`doc`/`step` are EXTENSIONs; Smith's observed form is
positional default + min + max). `p.<name>` reads the effective value:
default unless overridden by the build request (CLI `--param`, tool
`set_params`, or a client slider). The executor MUST validate overrides
against bounds and reject out-of-range values with a build error naming the
parameter. `PARAMS` MUST appear before first use of `p`; the executor
publishes the dict so clients can generate controls (this is what Smith's
"Globals" sliders are).

Integer-valued defaults declare integer params; float defaults declare floats.

## 4. Project-shared namespace: `hc`

`globals.py` at the project root defines the project-shared namespace; every
part script sees its public names as attributes of `hc` (read-only from
parts). Observed usage crossing part boundaries: `hc.shelf_d`, `hc.shelf_w`,
`hc.hex_half_width`, `hc.tab_w`, `hc.tab_depth`, `hc.ply_t`,
`hc.gusset_joint_z`, `hc.brace_x_offset`. This is the mechanism by which
mating parts agree on interface dimensions (mortise positions, sheet
thickness) without duplicating numbers.

`globals.py` contains two kinds of names:

- **Project parameters.** `globals.py` MAY declare its own `PARAMS` dict with
  the same `Param(default, min=..., max=...)` form as parts (§3). These are
  the user-tunable, bounds-validated, slider-generating knobs of the whole
  design — observed in Smith as "the Globals" (its agent offers the 220 mm
  rise and 250×200 shelf size as changeable "via the Globals"). Effective
  values are readable inside `globals.py` as `p.<name>` and from parts as
  `hc.<name>`; overrides live at project level (`hephaestus.toml` `[params]`,
  CLI `--global-param`, `set_params(scope="project")`).
- **Derived constants.** Plain assignments, computed freely from project
  params and `math` (`hex_half_width = shelf_w / 2 + ply_t`, …). Not
  independently tunable; they change when the params they derive from change.

`globals.py` executes under the injected namespace minus `part` (it declares
values, not geometry). Dependency tracking — EXTENSION: the executor records
which `hc` names each part reads; changing a project param or editing
`globals.py` marks exactly the consuming parts dirty, and `heph build
--stale` rebuilds them. Part-level `PARAMS` (§3) remain for knobs meaningful
to one part only; a part MUST NOT shadow an `hc` name in its own `PARAMS`
(lint error), so every tunable has exactly one home.

Naming: `hc` is retained for source compatibility ("harness constants").

## 5. Part output object

### 5.1 Geometry

```python
part.geometry = Compound(children=[shelf_a, shelf_b, *corner_splines, collar])
```

Required. A single shape or a `Compound`. Child `.label` strings become the
geometry-tree row names (observed: 25 labeled geometries listed in Results);
unlabeled children get the binding name from the source map, prefixed `_` if
the binding was underscore-private (observed: `_placed_spline`). `.color`
renders in rgb views.

### 5.2 Manufacturing metadata

String-valued fields, all optional, schema'd for lint but free-text valued
(observed set, verbatim from the recovered scripts):

```python
part.description       # "Laser-cut laminated hexagonal cat cubby shell…"
part.material_spec     # "Three laminations of 6 mm Baltic birch plywood, BB/BB grade"
part.process           # "laser_cut"  (registry-known values enable DFM packs)
part.stock_form        # "sheet"
part.blank_size        # "Three 210 x 125 x 6 mm nested profiles"
part.general_tolerance # "+/-0.25 mm cut profile; tabs -0.15 mm per side"
part.finish            # "Lightly sand laser char; clear water-based poly (pet-safe)"
part.assembly_method   # "PVA-laminate each face first; register the six faces…"
part.joint             # "PVA-laminated beam; each ply has two top tabs…"
```

These nine names plus `part.geometry` are the WHOLE assignable `part.*`
surface. Assigning anything else (`part.metadata = {...}`, `part.material =
...`) is a §8 build error at the statement, naming the valid fields —
never a silent no-op. The string-valuedness is ENFORCED the same way: a
non-string value (`part.blank_size = (210, 125, 6)`) is a build error
naming the expected prose form, because a silently stored tuple resurfaces
later as "missing" metadata the author reasonably believes they wrote. Added 2026-08-02: the corpus sweep showed models
writing their metadata as a dict the namespace swallowed, then failing
grades for "missing" metadata they had reasonably believed they wrote.
Per-feature metadata goes through `part.feature(name).<field>` (§5.3).

`part.process` values that match a DFM registry pack (`laser_cut`,
`cnc_router`, `fdm`, `waterjet`, …) make that pack's rules runnable against the part.

### 5.3 Topology tags and per-feature metadata

```python
tag(outer_top_panel.faces().sort_by(Axis.Z)[-1], "tread_top")
part.feature("tread_top").surface_finish = (
    "Outer ply through-slots expose middle ply as 6 mm deep anti-slip recesses"
)
```

`tag(topology, name)` attaches a recomputed semantic name to a
face/edge/solid; it is not a guarantee of stable topological identity.
Tags are the join key for: per-feature metadata (`part.feature(name).*`),
measurement tools (`measure(part, "tread_top", …)`), artifact-bound selection
bundle face/edge tables, selection resolution, and checks. The executor records tag → (solid, topology
index, creating statement) in the source map.

Tags are *recomputed by re-running the tagging statement's selector* on each
build, not persisted by topological id. This avoids the classical
topological-naming problem's hard failure (dangling references) but inherits
its soft failure: after an edit, a selector like
`.faces().sort_by(Axis.Z)[-1]` resolves successfully yet may select a
*different* face, and nothing in the resolution itself detects the drift.
The executor therefore fingerprints every tagged topology at build time and
emits a **descriptor-change heuristic**, not an identity verdict. Defaults are
explicit: a face warns when centroid Euclidean displacement exceeds 1.0 mm,
normal angle exceeds 5.0°, or relative area delta exceeds 2%; an edge warns
when midpoint displacement exceeds 1.0 mm or relative length delta exceeds 2%;
a solid warns when centroid displacement exceeds 1.0 mm or relative volume
delta exceeds 2%. Relative delta uses `abs(new-old)/max(abs(old), 1e-9)`.
There is no suppression based on overall bbox/volume change. The comparison
baseline is the successful current artifact captured when the build invocation
freezes its inputs; its opaque artifact ref is included in warning evidence.
If no successful current artifact exists, no drift warning is emitted. Failed,
preview, raced, and superseded builds never advance the baseline, so warning
results do not depend on completion order.

This heuristic intentionally has false positives (an intended edit to the same
face) and false negatives (a selector swap to a symmetric/equal-descriptor
neighbor). The warning text says `tag_descriptor_changed`, lists each measured
delta/threshold, and recommends inspection or a stronger persistent CHECK; it
MUST NOT claim topology identity changed. Warnings surface in the build result,
Results panel, and agent context. Skills teach selectors that survive edits
(filter by normal + position window rather than bare sort-order indexing).

**One reserved name form: `<instance>__<name>`** (`PARTS_STORE.md` §2.2). A tag
name containing the infix `__` is a *store-instance interface tag*, emitted by a
pasted component fragment rather than hand-written, and two rules apply to it
and to nothing else:

- **Re-tagging one is a refusal, not the ordinary last-wins overwrite.** The
  second `tag()` call raises `duplicate_tag` naming both tagging statements.
  Last-wins is reasonable and deterministic for a hand-authored script; for two
  pasted fragments it is a silent correctness failure, because a constraint
  anchored on the surviving tag is measured against whichever fragment was
  pasted lower in the file.
- **One that does not resolve into the final `part.geometry` compound is a
  build ERROR, not a `tag_unresolved` warning.** For a hand-authored tag the
  warning is right: the author is iterating. For a store fragment it means the
  pasted instance's anchors are dead, and a green build would hand the author
  anchors that fail only later, at constraint time, as
  `unaddressable_anchor`.

A tag name without the infix keeps last-wins and keeps the warning,
byte-for-byte as before. A declared component interface name may not contain
`__`, so the form has exactly one producer.

**The machine-readable tag-prefix vocabulary** (amended 2026-09-02, Stage 14B
— `CAM.md` §3.7; the `cutfile.layer_for_tag` prefixes stated here as the one
closed list both consumers read). A tag prefix routes tagged topology to a
manufacturing consumer, always by lookup and never by heuristic, and the
prefix must be followed by something — a bare prefix names no feature:

- `engrave_` / `score_` — the 2D cut-file layers
  (`core/src/hephaestus/core/cutfile.py`, `LAYER_TAG_PREFIXES`), unchanged.
- `drill_` / `pocket_` / `profile_` / `face_` — CAM operation features, each
  claimable only by the matching operation kind (`tag_prefix_mismatch`
  otherwise); `mill_` — the generic CAM prefix any operation kind may claim;
  `keepout_` — a §5.5 collision keep-out volume, never an operation feature.

§5.2 is deliberately **not** amended: the nine assignable `part.*` fields
stay nine, and no CAM state enters a part script — a setup spans the part,
the stock and the fixture, so it lives in project state (`CAM.md` §3).

## 6. Persistent checks — EXTENSION

```python
CHECKS = {
    "splines_clear_middle_panels": lambda m: m.interference(
        "corner_splines", "middle_top_panel") == approx(0, abs=1e-6),
    "envelope": lambda m: m.bbox("part") <= (380.5, 280.5, 250.5),
    "manifold": lambda m: m.sealed("part") and m.genus("part") == 0,
    "one_cat_static": lambda m: m.mass("part") <= 6.0e3,  # grams
}
```

`CHECKS` maps names to predicates over a measurement facade `m` bound to the
built geometry (backed by core kernel services; full facade API in
`tool_schema.md` §measure). Checks run on every build of the part and on
`heph check` project-wide; results are part of the build artifact and surface
in Results, CI, and the agent's context. A failing check does not abort the
build; it fails the report. Cross-part checks live in `checks/*.py` with the
same shape but a facade that can address any part.

`m.diff(part, target, align="as_posed")` (`COMPARE.md` §2) returns the §1
solid-diff facts against another part (`"part:<name>"`) or a file under
`imports/` (`"import:<relpath>"`), flattened so a predicate reads the number it
asserts on:

```python
CHECKS = {
    "matches_target": lambda m: m.diff("part", "import:target.step").iou >= 0.995,
}
```

Fields: `iou`, `common_mm3`, `a_only_mm3`, `b_only_mm3`, `chamfer_mm`,
`max_deviation_mm`, `a_to_b_mean_mm`, `b_to_a_mean_mm`, `a_samples`,
`b_samples`, `solids_delta`, `faces_delta`, `edges_delta`, `genus_delta`,
`sealed_changed`, `a_volume_mm3`, `b_volume_mm3`, `a_bbox_mm`, `b_bbox_mm`,
`align`, and `raw` (the whole nested record, which is what the check report
records as the measured value). An `import:` target is a **build input**: it is
frozen, hashed and staged with the script's own imports, so changed bytes are a
changed build exactly as for `import_step`. Because that freezing is what a
build does, `import:` targets are available to a **part script's** `CHECKS`
only; the cross-part `checks/*.py` facade runs outside any one build and
refuses an `import:` target by name rather than reading bytes no build input
attests to. Cross-part checks compare with `part:` targets, or the part's own
script carries the `m.diff` threshold. The threshold is the predicate's —
`m.diff` reports, it never decides.

`m.scan_diff(part, "scan:<relpath>", align="as_posed")` (`MESH_INGEST.md` §6/§7.3;
amendment dated 2026-08-29) returns the §6.4 `ScanDistance` facts against a
**scan** under `imports/`, flattened on exactly the `m.diff` rule:

```python
CHECKS = {
    # the socket wall clears the scan by >= 1.5 mm at every sampled scan vertex
    "clears_the_limb": lambda m: m.scan_diff("part", "scan:limb-l.stl").scan_to_part_mean_mm
    >= 1.5,
}
```

Fields: `scan_to_part_mean_mm`, `scan_to_part_max_mm`, `scan_samples`,
`part_to_scan_mean_mm`, `part_to_scan_max_mm`, `part_to_scan_upper_bound_mm`,
`part_to_scan_method`, `part_to_scan_bias`, `part_to_scan_refusal`,
`part_samples`, `scan_canonical_hash`, `part_artifact_ref`, `align`,
`declared_transform`, `quality` (the §3 record) and `raw`. There is **no `iou`
and no `chamfer_mm`**, and reading either names the refusal
(`scan_iou_unavailable`) rather than raising an attribute error: an IoU needs a
solid on both sides, and a chamfer would average an exact number with a possible
upper bound. `part_to_scan_mean_mm` and `part_to_scan_max_mm` are both populated
or both null, with `part_to_scan_upper_bound_mm` the complement of both.

A `scan:` target is a **build input** on exactly the `import:` terms — frozen,
hashed and staged with the script's own imports — so it is available to a **part
script's** `CHECKS` only, and the cross-part `checks/*.py` facade refuses one by
name. One further rule the `import:` case does not need: a scan carries no unit,
and §1.3 forbids inferring one, so the unit comes from this script's own
`import_mesh(path, units=…)` of the same path. A `scan:` target the script never
imported is `mesh_units_undeclared` at check time, and a path imported at two
units is refused as ambiguous rather than measured against either. `align`
is `as_posed` or a declared rigid transform; `principal` is refused
(`scan_principal_unavailable`). The threshold is the predicate's — `m.scan_diff`
reports, it never decides — and no predicate over a `ScanDistance` may be
presented as evidence that a socket *fits*: that is clinical judgement the
harness cannot verify (`MESH_INGEST.md` §11.3).

`m.at_pose(pose_id)` and `m.sweep(check_id)` (`KINEMATICS.md` §4; amendment
dated 2026-08-26) are the two motion read surfaces of the **project-scope**
facade only. `m.at_pose` returns a posed measurement context whose
`interference`/`clearance`/`distance` measure the posed configuration — each
addressed shape placed by the pose's forward-kinematics transform; `m.sweep`
returns the named motion check's result record, flattened so a predicate reads
what it asserts on (`verdict` — a spelling from the §4 closed set —
`samples_evaluated`, `grid_total`, `worst_values`, `worst_measured`, `min_mm`,
`tol_mm`, `miss_mm`, `reason`, `detail`, and `raw`, the whole record, which is
what the check report records as the measured value):

```python
CHECKS = {
    "latch_engages": lambda m: m.at_pose("p-closed").clearance(
        "latch/part", "housing/part") <= 0.1,
    "travel_clear": lambda m: m.sweep("mc-elbow-clear").verdict == "holds_at_samples",
}
```

Both resolve through the engine path against the run's **frozen** snapshot and
motion generations (`KINEMATICS.md` §2) — never CURRENT mid-run — and a run
that resolved motion state records those generations in its report next to
`project_snapshot_ref`. Part scripts still declare no joints, and the
enforcement is the `m.diff` import-target rule in the other direction: the
part-scope facade carries no motion resolvers, so a part-scope predicate
calling either surface raises a named refusal (`kind="contract"`, citing this
scope rule) at evaluation, recorded as that check's failure — no load-time
inspection of predicate bodies anywhere. An in-predicate motion timeout makes
that check **unverifiable** in the report, its partial per-sample facts
attached, exactly as a `COMPARE.md` §5 diff timeout does.

`m.program(setup_id)` (`CAM.md` §5.9/§9; amendment dated 2026-09-02 with
Stage 14C) joins them on identical terms: a **project-scope-only** read
surface returning the named setup's `ProgramStatus`, flattened so a predicate
reads what it asserts on (`state`, `coverage`, `round_trip`, `simulation`,
`collision` — each a spelling from the `CAM.md` §1.1 closed set —
`refusals`, and `raw`, the whole §5.9 record, which is what the check report
records as the measured value). An acceptance check can therefore assert
`m.program("s-op1").coverage == "covered"`. It resolves through the engine
path against the run's **frozen** snapshot, never CURRENT mid-run; a
part-scope predicate calling it raises the same named refusal
(`kind="contract"`) at evaluation, recorded as that check's failure; and an
in-predicate CAM simulation timeout (`cam_sim_timeout`) makes that check
**unverifiable**, the cheap facts and per-op progress attached. Nothing on
this surface carries program text. The operator's `heph check --project` and
the bridge both supply this frozen context; geometry sources and `m.program`
use the same manifest's artifact and bundle identities.

This is the load-bearing difference from the reference product: Smith's
`Measure Overlap` verifies once, in-loop, and the evidence evaporates;
Hephaestus checks are artifacts with history.

## 7. Geometry addressing

One selector grammar is used everywhere a string names geometry — `CHECKS`
predicates, the `measure`/`inspect_part(focus=…)` tools, cross-part checks,
and DFM findings. Resolution rules, in precedence order within a part:

1. `"part"` — the part's full `part.geometry` compound.
2. A **tag** name (§5.3) — the tagged topology.
3. A **geometry label** — a `.label` string of any node in the geometry tree.
   Duplicate labels are deterministically deduplicated in tree order with
   `#2`, `#3`, … suffixes (observed in Smith's Results: `corner_splines`,
   `corner_splines#2` … `#5`); the bare name addresses the first, `name#k`
   the k-th, and `name#*` the fused compound of all of them.
4. A **binding name** from the source map — the shape (or, for a list binding
   such as `corner_splines = []` accumulated in a loop, the fused compound of
   its members; `name#k` selects the k-th element in append order).

A name matching more than one rule at the same level, or a name resolving to
nothing, is an addressing error whose message lists the candidates /
near-misses — never a silent guess. Cross-part addressing prefixes the part:
`"cat_step_gusset/center_lamination"`. Nested compounds flatten for label
lookup; a label on a compound addresses the whole subtree. The build result's
`geometries` array is exactly the resolvable label set, so what the user sees
in the Results tree and what the agent can measure are the same namespace by
construction.

## 8. Build result

Machine-readable (JSON) and rendered-for-model (text) forms of the same
record:

```
{
  "part": "cat_step_shelf",
  "status": "ok" | "failed",
  "current": true,
  "artifact_ref": "artifact:build:sha256:…",
  "project_snapshot_ref": "artifact:project-snapshot:sha256:…" | null,
  "input_hashes": { "script": "sha256:…",
                    "hc_dependencies": "sha256:…", "part_params": "sha256:…",
                    "effective_params": "sha256:…", "toolchain": "sha256:…",
                    "imports": {"bracket.step": "sha256:…"} },
  "audit_hashes": { "globals_source": "sha256:…",
                    "project_param_state": "sha256:…" },
  "metrics": { "solids": 25, "faces": 438, "bbox_mm": [380.0, 280.0, 250.0],
               "volume_mm3": ..., "sealed": true, "genus": 0 },
  "checks": { "splines_clear_middle_panels": {"pass": true, "measured": 0.0}, … },
  "geometries": [ {"label": "outer_top_panel", "solids": 1, …}, … ],
  "params": { "groove_count": 5, … },
  "source_map_ref": "artifact:source-map:sha256:…",
  "metadata": { "description": "…", "blank_size": "210.0 x 125.0 x 6 mm", … },
  "warnings": [ {"kind": "tag_descriptor_changed", "tag": "tread_top", "detail": "…"} ],
  "checkpoints": [
    {"index": 0, "line": 1, "statement": "PARAMS = {…}",
     "span": [1, 0, 4, 1], "bound": ["PARAMS"], "shapes": [],
     "artifact_ref": null},
    {"index": 3, "line": 44, "statement": "tread_shelf = slotted_shelf - groove_cutter",
     "span": [44, 0, 44, 48], "bound": ["tread_shelf"], "shapes": ["tread_shelf"],
     "artifact_ref": "artifact:build-checkpoint:sha256:…"}
  ],
  "error": null | {
      "line": 46, "col": 14, "type": "ValueError",
      "message": "Failed creating a fillet with radius of 6, try a smaller value or use max_fillet() to find the largest valid fillet radius",
      "frame": ["44 | tread_shelf = slotted_shelf - groove_cutter", "45 |", "> 46 | tread_shelf = fillet(…)", …],
      "built_through": {"line": 44, "statement": "tread_shelf = slotted_shelf - groove_cutter"},
      "last_good": { "bodies": 1, "solids": 1, "size_mm": [250.0, 200.0, 18.0],
                     "volume_mm3": 868892.28, "sealed": true, "genus": 0 },
      "last_good_artifact_ref": "artifact:build-checkpoint:sha256:…",
      "hint": "inspect_part(name, artifact_ref=last_good_artifact_ref) renders this exact snapshot"
  }
}
```

`input_hashes` identify the immutable snapshot used by the build, including
canonical effective values after request-local overrides, the exact consumed
`hc` name/value projection, the pinned toolchain, and (`INGEST.md` §1) the
sha256 of every `imports/` file the script imported — a changed imported file
is a changed input exactly as an edited script is. Full `globals.py` and
project-param state are audit hashes, not invalidators when the consumed
projection is unchanged. `current` is true only when `status="ok"`, persisted
script/part-param/toolchain hashes and the consumed-`hc` projection still match
live project state at publication, and the request supplied no transient
overrides. Failed builds and transient
parameter previews have `current=false`; failed/preview/raced builds may remain
available as evidence but MUST NOT clear stale markers or replace the prior
successful current artifact. A trusted invocation id freezes these inputs so a
lost-response retry returns the original result rather than rebuilding newer
state. `artifact_ref`, `source_map_ref`, and `last_good_artifact_ref` are opaque
project-scoped capabilities, never mutable filesystem paths. `checkpoints` is
the incremental executor's per-statement list (architecture §3.1): every
top-level statement that completed, in order, with its source span and the
names it bound. A checkpoint's `artifact_ref` is set only when publication
minted a last-good blob for that stop; intermediate stops carry `null`.
Records written before this field existed read back as an empty list.

The failed-build text rendering MUST carry the same fields as the captured
Smith error (line/col, type, source frame, built-through statement, last-good
metrics, inspect hint) — that error shape is demonstrably sufficient for an
agent to self-repair; G0B validates its structural failure contract and G1
acceptance-tests rendering.

**The worker result also carries `tag_fingerprints`**, one descriptor per tagged
topology, and each descriptor carries `geom_type` from the closed set `PLANE |
CYLINDER | CIRCLE | LINE | OTHER` alongside `kind`, `point`, `scalar` and (for
faces) `normal`. It is read off the OCP adaptor **in the worker**, where the
shape lives: the scratch tree holding the BRep is deleted before any caller sees
it, so a surface or curve type computed anywhere else would have nothing to
read, and `kind` alone is a three-way face/edge/solid label that cannot tell a
plane from a cylinder. `OTHER` for a solid is by definition, not by failure — a
solid has no single adaptor. A descriptor recorded before this field existed
reads back as `OTHER`; an out-of-set *value* is refused.

## 9. Style conventions (lint, not law)

Recovered scripts show a consistent idiom the skills packs will teach and the
linter will nudge toward: module-scope constants prefixed `_`
(`_layer_t = 6.0`), profile-then-extrude construction, comments explaining
manufacturing intent rather than code mechanics, colors assigned per
lamination/role, and `part.*` metadata as the final block. `heph lint` warns
on: geometry unreachable from `part.geometry`, unlabeled multi-solid
compounds, params never read, tags never referenced, and missing
`description`/`process`.
