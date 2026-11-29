<!--
Copyright 2026 The Hephaestus Authors
SPDX-License-Identifier: Apache-2.0
-->

# Contributing to Hephaestus

Hephaestus is an Autonome Research Labs project, licensed Apache-2.0. Code,
docs, registry content, and benchmark tasks are all welcome. So are bug reports
that come with a part script that reproduces the problem.

Before anything else, please read the [clean-room
boundary](#the-clean-room-boundary). It is the one rule that can make a
contribution unmergeable no matter how good it is.

## Getting set up

Public v0.1 is the engine-first CLI (`heph`). `web/` exists on `main`;
`heph serve --web` is the optional operator workspace. MCP is optional and not
required.

```console
$ git clone https://github.com/autonome-research/hephaestus && cd hephaestus
$ ./scripts/bootstrap.sh                     # everything; --check reports and stops
$ uv run heph --version
```

`scripts/bootstrap.sh` reports every missing prerequisite at once and then runs
the same commands this section documents by hand — `uv sync --dev`, the agent
install/bundle/stage, and the web install/build — so it is the fastest way to
find out what a new machine is short of. `--check` changes nothing; `--no-web`
stops after the sidecar. If you only touch Python, `uv sync --dev` on its own is
still the install. Details and the per-step breakdown:
[docs/install.md](docs/install.md).

The TypeScript agent and the web operator chrome are separate packages with
separate lockfiles, not members of one root workspace (`repo_conventions.md`,
"Stage 4 `web/` accepted versions"). Install them when you are changing those
trees or running their checks. Running the engine tests needs bubblewrap on
Linux x86_64 — see [docs/install.md](docs/install.md) for what each capability
requires and what fails closed without it.

```console
$ (cd agent && pnpm install --frozen-lockfile)  # the TypeScript agent
```

Python is driven with `uv run …`; the two Node packages by running pnpm from
**inside** `agent/` or `web/`, rather than with `pnpm --dir` — `--dir` moves the
install but not the version resolution, for the corepack reason below.

### pnpm: the pin, and where its settings live

Both Node packages declare `"packageManager": "pnpm@10.34.5"`. A pnpm you invoke
**directly** honours that field and re-executes as the pinned version, including
across `--dir` (measured with pnpm 11.25.0 against a package pinning 10.34.5:
the install reports `using pnpm v10.34.5`). The visible cost is a one-time
download, and for someone coming from pnpm 11 a second store and one
`node_modules` rebuild, because the majors use incompatible store versions.
That convergence is deliberate: there is no config spelling all the plausible
pnpm versions read, so the pin is what keeps a stray one from producing a
quietly under-built tree. To run your own instead: `--pm-on-fail=ignore`
(pnpm 11) or `manage-package-manager-versions=false` (pnpm 10). Installs no
longer need a TTY or `CI=true`; nothing prompts.

Under **corepack** the pin does not carry itself, and this repository's shape is
the reason. Corepack resolves `packageManager` by walking up from the current
directory — `--dir` does not move that search — and there is deliberately no
repository-root `package.json`, so `corepack pnpm --dir agent …` run from the
root finds no field and uses whatever corepack has activated. pnpm will not
rescue it: the self-switch is gated on not running under corepack, and pnpm 11
reports the mismatch as an error (*"Corepack invoked pnpm with this version, and
pnpm does not switch versions when running under corepack"*) rather than
switching. Either run pnpm directly, or `corepack prepare pnpm@10.34.5
--activate` once, or `cd agent`/`cd web` first — the last is what
`scripts/bootstrap.sh` does and what the command blocks here are written as,
because it is the one form correct for every route at once.

Two settings are what make those installs promptless, and both live in
`agent/pnpm-workspace.yaml` and `web/pnpm-workspace.yaml` — **not** in an
`.npmrc`. Neither pinned pnpm major
accepts them as rc keys, and an rc value is a string, where `"false"` is truthy;
there is deliberately no `.npmrc` in either tree.

- `confirmModulesPurge: false` — recreating `node_modules` is a question pnpm
  asks before acting, and a script or an agent shell with no TTY cannot answer
  it (`ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY`). Answering yes unattended is
  safe: `node_modules` is reconstructible from the lockfile.
- `allowBuilds:` — a name→boolean map of which dependency install scripts may
  run. Record a verdict for **every** package pnpm detects a script on, `false`
  included: an unlisted one counts as "automatically ignored", which is exactly
  what makes pnpm 11 fail the install (`ERR_PNPM_IGNORED_BUILDS`). Write the
  reason beside each entry, as the existing ones do. Do not reach for the older
  split-list spelling — `onlyBuiltDependencies`, `onlyBuiltDependenciesFile`,
  `neverBuiltDependencies`, `ignoredBuiltDependencies` — and not because pnpm 11
  rejects it: all four are in that release's `UNTYPED_WORKSPACE_SETTING_KEYS`, so
  they parse without even an unknown-setting warning. They are simply never
  consulted (only `pnpm approve-builds` reads them, to delete them when it
  rewrites the file), which leaves pnpm 11 at `ERR_PNPM_IGNORED_BUILDS` all the
  same. `allowBuilds` is the one spelling both pinned majors read, and
  `agent/pnpm-workspace.yaml` records the measurement. Do not commit what
  `pnpm approve-builds` writes without reading it, either: which spelling it
  emits depends on the major that ran it.

Neither file is a multi-package workspace declaration: both omit `packages:` on
purpose, for the reason `repo_conventions.md` gives for having no
repository-root `pnpm-workspace.yaml` (it would hoist `agent/`'s lockfile).

Default local checks (engine / CLI; no `web/` required):

```console
$ uv run ruff check . && uv run ruff format --check .
$ uv run pyright
$ uv run pytest                               # every suite; HOURS (see below)
$ (cd agent && pnpm typecheck && pnpm test)
$ uv run python scripts/docs_check.py         # links, paths, §refs, command forms
$ uv run python scripts/license_headers.py --check
```

There is **one** pytest command, and it is slow — that is the honest cost of its
being true. `testpaths` names all five suite directories (`opstore/tests`,
`core/tests`, `server/tests`, `contract/tests`, `tests/`), so a bare `pytest` is
the whole suite rather than a subset that looks green. `bench` is deliberately
absent until it has tests, and `scripts/lint_repo.py` (rule `test-dirs-collected`) fails if any
directory holding tests falls outside that list.

**Budget it in hours, not minutes.** Around 6000 tests are selected by
default, and a great many of them start a real subprocess — a `heph` verb, a
Node sidecar, a `heph serve`, a kernel build. Measured 2026-09-07 on a 14-core
Linux host with a staged sidecar: roughly **1000 tests in 90 minutes**, i.e. a
full pass in the 5–7 hour range. That is a gate you run before a release or
overnight, not an inner loop. For the inner loop, name the directory or the file
you are working in (`uv run pytest server/tests -q`, `uv run pytest
tests/release -q`) — and note that the marker default (`-m "not slow and not
pinned_image"`) still applies, so a narrowed run is narrowed the same way CI's
stock lanes are. CI is not slower than this; it is *wider and parallel*, which
is a different thing: each lane in `.github/workflows/ci.yml` runs one slice of
the same suite.

Neither linter nor type-checker takes a path: `pyproject.toml` is the only
declaration of what they cover, and a workflow step that spells its own list is
how the two drift.

Two structural lanes are worth knowing by name, because both assert something no
functional test can see. `tests/engine_boundaries/test_cli_startup_budget.py` pins the CLI's
import closure — registering a verb may not pull the CAD kernel, the mesh or
raster stacks, the solver's numerics or the MCP and web servers, and the assertion
is on module names in a subprocess, never on wall time, which measures the runner
rather than the boundary (`docs/cli.md` states the same budget as a promise to the
user). `tests/release/` holds the configuration's own invariants: what is linted,
what is type-checked, where the pnpm pin comes from, and which directories a bare
`pytest` reaches.

Two marker groups are deselected by default, and both run somewhere:

| marker | what it is | where it runs |
|---|---|---|
| `slow` | Stage 7H wheel lanes: build every wheel, provision a venv | the release matrix, on the built artifact |
| `pinned_image` | renderer-pinned goldens (`tests/render`, the G4.7 section golden) | the `render goldens (pinned image)` CI job |

A `pinned_image` test fails **by name** off the pinned image rather than
skipping — a golden is valid only for the (container image, renderer) pair it
was baselined on, and a suite that quietly passed on the wrong rasterizer would
be asserting nothing. To run them locally, use the image, not a bare selection:
`docker/ci/README.md` has the recipe.

```console
$ uv run pytest -m pinned_image     # only inside the pinned CI image
$ uv run pytest -m slow             # the wheel lanes; minutes
```

### Proving the sidecar lanes are actually running

`scripts/bootstrap.sh` gets you a working checkout; what it does **not** do is
put a `pnpm` on your PATH, because the pin does not travel that way (above). The
test helpers resolve pnpm the same way the script does, so the bridge suites run
after a documented bootstrap — but a skip is easy to miss in a green run. Set
the variable that turns one into a failure:

```console
$ HEPHAESTUS_REQUIRE_SIDECAR=1 uv run pytest tests/agent_runtime -q
```

Every CI job that installs Node sets it. `HEPHAESTUS_SKIP_SIDECAR_BUILD=1`
reuses the already-staged sidecar instead of re-bundling; it refuses when the
staged tree was built from different sources, and names the one command that
fixes it. `HEPHAESTUS_PNPM` overrides the resolution entirely.

### Optional: operator workspace (`heph serve --web`)

`web/` is in-tree on `main`. It is optional operator chrome, not the agent
core. Install and test it when you are changing that tree, running Gate G4, or
serving the workspace client (`heph serve --web` serves `web/dist` at `/`).

```console
$ (cd web && pnpm install --frozen-lockfile)  # the web workspace client
$ (cd web && pnpm exec playwright install chromium)
$ (cd web && pnpm build)   # `heph serve --web` serves web/dist at /
$ (cd web && pnpm typecheck && pnpm lint && pnpm test)
$ (cd web && pnpm test:e2e)  # the Gate G4 command; see web/e2e/README.md
```

## The clean-room boundary

This project derives from **observed behavior** of a commercial product — screen
recordings, on-screen scripts, and error text captured by a user of that
product — plus public build123d documentation. That is the entire provenance,
and it has to stay that way.

**Not accepted, under any framing:**

- decompiled or disassembled code from any product;
- scraped non-public assets;
- proprietary model weights or prompts;
- verbatim message text or UX copy from the reference product. Acceptance tests
  assert on error/result **fields and information content**, never on someone
  else's wording;
- **third-party component data vendored into a registry.** The operator's
  2026-08-29 decision is *reference, do not vendor* (`PARTS_STORE.md` §7): a
  parts store may carry your own generator source and the nominal dimensions of
  a published standard, and may *reference* a datasheet by URL and content hash
  with its terms declared. It may not carry vendor CAD, vendor PDFs, drawing
  images, artwork, or a vendor's dimension table copied wholesale. Publishing
  refuses any file in a `parts` tree that is not `registry.toml`, `part.json`,
  `generator.py` or `*.md`. If a component pack cannot be authored without
  vendoring something, it does not ship — say so in the PR rather than
  vendoring it.

**Trademark hygiene:** no "Smith" or "Arche" naming in code identifiers,
packages, or file names. The reference product is named only in prose, factually,
where naming it is the honest thing to do. The same rule covers component ids in
a parts registry: generic or standard-derived (`bearing_608`), never
`<vendor>_<sku>`. A vendor name and part number are factual reference and belong
in a record's `datasheet` block, which redistributes nothing.

If you have seen a commercial CAD product's source, say so in your PR. It does
not necessarily disqualify a contribution, but it has to be a known fact rather
than a discovered one.

CI license-checks dependencies. A new dependency under a copyleft or
source-available license will fail the check, and the fix is a different
dependency, not an exception.

## The benchmark corpus is off limits as reference material

`corpus/` defines the benchmark. It is split into a **public** half (in this
repository, for the leaderboard and community reproduction) and a **private**
gate half (a separate restricted repository, fetched only by the gate workflow),
so that stage gates cannot be passed by training-data leakage or by overfitting
skills to published tasks.

Therefore, in registry content — skills packs especially:

- **never reference a corpus task by name.** This is grepped in CI.
- **never reproduce a task's target geometry.** This is checked by a reviewer.

A skills pack that teaches "how to build the `nest-gusset` part" is not a skills
pack; it is an answer key, and it silently destroys the measurement everyone
else relies on.

## What a change has to clear

- **Conventional commits**, PR-only `main`. Required checks are `ci.yml` plus
  the current stage's gate workflows.
- **Never weaken an existing behavioral test.** A test that fails because
  behavior legitimately changed gets an updated assertion *and* an explanation
  in the PR. A test that fails because it is inconvenient gets neither.
- **Quality bars** (`repo_conventions.md`): ruff + pyright strict everywhere the
  root config covers; 90% line coverage on `opstore/` and `core/`; eslint + tsc
  strict for `agent/`. The **lint tier** for both TypeScript packages is the
  untyped recommended preset *plus* three type-aware rules —
  `no-floating-promises`, `no-misused-promises`, `await-thenable` — chosen from
  a recorded measurement rather than adopted wholesale; each config file
  records the count and the wall time behind the choice. Property-based tests for kernel services; crash-injection
  tests for the durable store.
- **A test that waits on another thread or process bounds the wait and fails by
  name.** The global pytest timeout is a coarse net that keeps a job from dying
  nameless; it is not the mechanism. A regression test that hangs when its
  regression recurs is not a regression test.
- **A negative assertion waits on a positive edge, not on a fixed sleep.** "It
  did not respawn" asserted after `sleep(0.5)` is only as strong as the sleep,
  and on a loaded runner the event it denies may simply not have arrived yet.
- **A time-based assertion is either a derived ceiling with recorded provenance
  or an explicitly labelled hang detector.** There is no third kind, and raising
  a bare budget to silence a flake makes the assertion meaningless without
  saying so.
- **A per-test Hypothesis `settings` block never re-enables the wall-clock
  deadline** (`deadline=None`). The deadline is per example and measures the
  runner, not the property.
- **Everything a tool excludes is excluded for one written reason.** The ruff
  exclusion list, the docs checker's document set and its command-form
  allowance each carry the reason beside the entry, and a test asserts it.
- **No test may pass by resolving a global `pi` or `thread-phase`
  installation.** The packaged sidecar is the only sidecar.
- **Public tool/event schemas are a contract.** Changing one requires an
  explicit contract amendment; CI diffs the Python declaration, the committed
  schema, the generated TypeBox definitions, the MCP declarations, and the
  documentation against each other.

Two changes have their own PR types because they move numbers rather than code:

- **Re-baseline PR** — a kernel or renderer upgrade. May touch the lockfile and
  the CI image tag and regenerate render goldens with `heph goldens --update`
  (which refuses on a dirty tree). It relaxes **no** thresholds; CI attaches
  before/after golden archives for review.
- **Agent-runtime upgrade PR** — a Pi version bump. Re-runs the
  full bridge, session-resume, event-shape, cancellation, and isolation suites,
  and may not alter public tool or event schemas.

## Licensing and file headers

| What | License |
|---|---|
| Code and docs | Apache-2.0 |
| Registry skills and docs content | CC-BY-4.0 |
| Registry part generators and DFM rules | Apache-2.0 |

By contributing you agree your contribution is licensed under those terms.

The root `LICENSE` licenses the repository; Apache-2.0 requires nothing further.
The per-file header rule this repository actually applies — checked by
`uv run python scripts/license_headers.py --check` — is deliberately narrow:

**Required** on files that are read or shipped detached from the tree, where
there is no `LICENSE` next to them to answer the question:

- standalone documents — `*.md` at the repository root and everything under
  `docs/`;
- the build, packaging and release machinery — `scripts/*.py`,
  `*/hatch_build.py`, `packaging/pyproject.toml`.

**Not required** on source modules. They ship inside wheels that carry the
license in their metadata, and the repository's existing modules do not carry
headers — a rule that made the convention retroactively false would be a
statement about a repository we do not have. A header on a source file is
welcome; it is simply not mandated, and adding them wholesale is its own
mechanical PR, not a rider on a feature change.

**Exempt by nature**, and the checker will not ask for a header here:

- `registries/**` tree content — a registry is pinned by a Merkle digest over
  its bytes, so adding a header *changes the digest* and breaks every consumer's
  pin. A comment is not free here; it is a version bump.
- `corpus/**`, `spikes/**`, and recorded fixtures under `tests/**/fixtures/` and
  `server/tests/fixtures/` — those bytes are evidence. Reformatting evidence
  edits it.
- `bench/results/**` and `bench/archive/**` — archived measurements, written by
  the harness, never by hand.
- generated files (they carry whatever their generator emits) and formats with
  no comment syntax (JSON, lockfiles).

The header itself is two lines:

```python
# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
```

```markdown
<!--
Copyright 2026 The Hephaestus Authors
SPDX-License-Identifier: Apache-2.0
-->
```

`scripts/license_headers.py --apply` inserts a missing one in the right comment
syntax and leaves an existing one alone.

## Contributing registry content

Adding a DFM pack, a material, a part generator, or a skill has its own guide,
because pinning and review work differently there:
[docs/registry-contributions.md](docs/registry-contributions.md).

## Contributing a benchmark task

Public-split tasks live in `corpus/tasks/` with a reference implementation in
`corpus/solutions/`. Two rules make a task real:

1. **A reference solution must pass the task's own checks in CI.** A task no
   reference solution passes is a broken task, not a hard task.
2. **The checks must measure, not assert prose.** "The bracket should be
   strong" is not a check; a mass budget, an envelope, and a clearance are.

Tasks rotate: when a private gate task is promoted to the public leaderboard, a
new private task replaces it. If you have a good task and would rather it gate
than publish, say so in the PR and it can go to the private split instead.

## Reporting a bug

The best bug report is a minimal project: `hephaestus.toml`, `globals.py`, and
one part script, plus the `heph build --json` output. Build results are
content-addressed and carry their own metrics, so that JSON usually contains the
answer already.

Please do **not** attach reference geometry or scripts you obtained from a
commercial product. See [the clean-room boundary](#the-clean-room-boundary).
