# Synthetic scenario fixtures (integration regression anchors)

These fixtures anchor the three deterministic end-to-end scenarios required by
the integrated-harness contract (`CONTRACT.md` §C). They are **synthetic** and
**deterministic**; they prove the product paths work on explicitly dimensioned
inputs. They do NOT prove arbitrary natural-language interpretation: the
author tools here are deterministic parsers/renderers, not models.

## `handle/` — dimensioned blueprint -> handle + latch

- `blueprint-handle-v1.md`: fully dimensioned synthetic blueprint (markdown
  table, mm). Registered with `heph reference add` and read back through the
  same stored extraction the `read_reference` tool serves.
- `blueprint-handle-underspecified.md`: same blueprint minus the latch socket
  dimensions. The author tool refuses by naming the missing dimensions
  (needs-information); nothing is written, no fit is invented.
- `author_handle.py`: deterministic renderer (blueprint table -> part scripts
  + cross-part CHECKS). All fit arithmetic is analytic and independently
  re-derived in `tests/scenarios/test_handle_blueprint.py`.

Printable geometry does not certify load or material performance.

## `scan/` — synthetic NONPATIENT leg-shaped scan

- `make_leg_scan.py`: closed-form generator for `leg-left.stl` (watertight,
  one-sided knee-pad bulge so mirroring is measurable). Regeneration is
  byte-identical; the test asserts the committed file's hash.
- `leg-left.stl`: committed mesh (sha256 pinned in the test).
- The scenario exercises `heph import add --units mm`, `heph scan` facts, a
  contralateral (YZ-mirrored) part, and `heph scan check` measured distances
  against an independent trimesh/scipy oracle.
- **Scope**: cosmetic shape comparison of editable geometry only. This is not
  a clinical prosthetic prescription; nothing here evidences patient fit,
  pressure distribution, gait, load-bearing safety or biocompatibility. A
  functional load-bearing prosthesis is outside scope and would require
  clinician/prosthetist review and mechanical testing. No patient data of any
  kind is used.

## `rack/` — synthetic mixed-component rack

- `envelopes.json`: dimensioned component envelopes with **explicit
  synthetic-placeholder provenance**. No DGX Spark or other vendor dimension
  is traced or claimed; a real deployment must transcribe dimensions from an
  official vendor reference.
- `render_rack.py`: deterministic renderer -> part scripts + assembly
  constraint entries (declared through the engine's `ConstraintSet`, the same
  path the `declare_constraint` tool uses).
- Checks: vertical node gap, cable side gap, connector-plane flushness,
  frame/corridor no-interference, evaluated with `heph assembly check`.
  Violated-gap and dangling-anchor (unresolvable) variants are asserted.
  Thermal/structural/vendor-compliance claims are out of scope and unknown
  constraint kinds are refused by the engine.

## Native CAM fixture

`tests/fixtures/synthetic_cam/native-drill-epoch.json` is Astra's frozen
native-core epoch (see `native-core/HANDOFF.md` in the evidence root). The
scenario suite adds schema/no-emission/CLI regression and an independent
analytic cross-check over its decoded declarations; it does not re-run or
re-qualify the native contained lanes.
