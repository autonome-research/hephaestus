<!--
Copyright 2026 The Hephaestus Authors
SPDX-License-Identifier: Apache-2.0
-->

# Opt-in local CAM execution MVP

## Authority and acceptance

The user-approved execution-MVP CONTRACT (2026-10-12) supersedes incompatible
historical Stage R stop-only, bubblewrap-only lifetime, two-image, shared-UID
NPROC and destructive qualification requirements. Historical evidence is retained;
**legacy Stage R is not accepted**. The original MVP demo did not activate
existing callers; the later ordinary CAM adapter is documented below.

One trusted host controller starts a dedicated **non-delegated systemd user
service**, with its cgroup established before bubblewrap/worker execution.
Systemd owns descendant lifetime and aggregate limits; bubblewrap owns namespaces,
read-only filesystem exposure, privilege and network isolation. No guardian,
bubblewrap patch, preexec hook, numeric process signaling or global rlimit change.
The installed manager, kernel, Python/dbus and bubblewrap are trusted dependencies.
An unrestricted malicious same-UID host account is outside this threat model.

Acceptance requires real computed output, exact frozen input/config/job binding,
verified applied policy, finite expiry, bounded streams/tmpfs, hostile-output
validation, and positively confirmed whole-group termination before atomic,
create-only host publication. A missing unit is never termination evidence.
An atomic manager reference retains unit identity through receipt classification.
Unknown query/identity/cleanup quarantines the state and forbids further admission;
there is no retry or automatic restart recovery. Cancellation is not success.
Final live tests and a separate independent reviewer are required for acceptance;
author tests alone do not claim that review.

## Scope and intended implementation

New API/module: `hephaestus.core.executor.sandbox.execution_mvp`. Linux cgroup v2,
systemd user manager with memory/pids/cpu controllers, dbus-python, bubblewrap with
user/pid/network/cgroup namespaces and sized tmpfs are mandatory. No unsandboxed
fallback or dependency installation. Default budget: 256 MiB, zero swap, 32 tasks,
100% CPU, 15 s runtime plus 2 s stop grace, 1 MiB stdout, 64 KiB stderr, 8 MiB
scratch tmpfs. Configurable bounded fault profiles are not legacy cap proofs.

The worker receives only a frozen request stream, detached read-only Python/source
closure, private proc/dev and bounded tmpfs. It receives no host home, credentials,
bus socket, cgroupfs, output directory or manager descriptor. Its result is a
single closed-schema JSON envelope; it cannot supply publication paths. The host
checks canonical bytes, types, digests and binding after manager termination.
Publication is an atomic hard-link of a complete host-only file, never replacement.
Receipts and retained identity facts remain in the private controller state.

Inspect/reuse small pure existing CAM functions where practical. A limited CAM
text/toolpath computation is not full native machining generation, collision or
removal verification, and **completion is not machining approval**.

## Run / demo / API / cancel

This is a **source-checkout opt-in**, not an installed-wheel command. It uses only
installed dependencies; it never invokes an installer. The measured lane is Linux
x86-64, Arch-style `/usr/lib`, distro CPython 3.14 with dbus-python, systemd 261 and
bubblewrap 0.12.0. Other library layouts fail closed rather than guessing a mount
closure. No other-platform or pinned-release claim is made.

From the repository root, one command computes the authored demo (choose a fresh
private directory; existing input/output is never overwritten):

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD/core/src" /usr/bin/python3 -B \
  -m hephaestus.core.executor.sandbox.execution_mvp demo --directory /private/new-demo
```

For your own **disposable fixture**, create a regular JSON file containing exactly:

```json
{"width_mm":24,"height_mm":16,"depth_mm":1,"feed_mm_min":120}
```

Each value must be finite, positive and at most 1000. Input is at most 4096 bytes.
Then run:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD/core/src" /usr/bin/python3 -B \
  -m hephaestus.core.executor.sandbox.execution_mvp run \
  --input /private/input.json --output /private/output --state /private/state --seconds 15
```

Existing state/output directories must be owned, nonsymlink, mode 0700. Missing
ones are created privately. The terminal JSON receipt names the create-only
`output/<job>.json` result. Protocol `heph-execution-mvp-2-no-emission` includes
only a program SHA256, move count, geometry and round-trip verdict, never program
text. Emission/parsing and the complete host motion oracle run only in memory.
Receipts contain stream counts/digests, never stream prefixes or raw exceptions.
The host independently checks the seven-move rectangle against the frozen geometry;
it does not accept a worker's success label or digest alone.

Python API (same environment):

```python
from pathlib import Path
from hephaestus.core.executor.sandbox.execution_mvp import Profile, run, cancel
receipt = run(Path("/private/input.json"), Path("/private/output"),
              Path("/private/state"), Profile(seconds=15, tasks=32))
```

While a request is active, its unpredictable id is the suffix of
`state/job-<id>/intent.json`. From another trusted host terminal:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD/core/src" /usr/bin/python3 -B \
  -m hephaestus.core.executor.sandbox.execution_mvp cancel --state /private/state --job <id>
```

The API equivalent is `cancel(Path("/private/state"), job_id)`. Cancellation is a
retained request, not an immediate promise of termination; await the controller's
receipt. A per-job decision lock linearizes accepted cancellation against final
publication. Completed requests reject cancellation, never resend/retry. Exit codes:
0 success (or cancellation request accepted), 2 terminal non-success, 3 cleanup
unknown, 4 admission/platform/input error. Unknown never means empty/success.

## Boundary, accounting and restart details

`StartTransientUnit(AddRef=true)` atomically retains the unit on a private host bus
connection. Type=exec, ExitType=cgroup, Restart=no, Delegate=no, KillMode=control-group,
SendSIGKILL=yes, OOMPolicy=kill and finite startup/runtime/stop limits are read back.
The controller validates the InvocationID, cgroup path/id/inode, resource properties
and kernel memory/swap/pids/CPU values **before sending any input**. The manager
starts `/usr/bin/env -i` then execs bwrap in that same cgroup. No manager environment
values or credentials are read. The worker sees only an explicit environment,
read-only stdlib/native libraries and exact copied pure source modules. Package
initializers that eagerly import native CAD are intentionally absent from the
detached namespace closure; `profile_moves`, `emit_program` and `round_trip` are
unchanged existing source bytes. No native CAD installation is needed.

A held unit reference is not a guardian or an alternate cleanup mechanism. Terminal
classification requires continuous invocation identity, inactive/failed state,
zero main/control PIDs, an empty manager process census, and either the original
empty cgroup or manager-confirmed removal. On this manager, ControlGroupId retains
the old inode after ControlGroup becomes empty; this is explicitly checked, not
mistaken for reuse. A missing unit/query/owner change is inconclusive. No GC/unref
or failed-state reset occurs before the durable receipt. All pipe close paths are
explicit. The product controller starts **no direct subprocesses**; the manager
owns/reaps the service. The live driver owns/reaps its sacrificial controllers.

Empty service cgroups can disappear before a host reads final local pressure
counters. Therefore success additionally requires unchanged monotonic **hierarchical
manager-ancestor** pids max and memory max/OOM counters across the job. This is a
conservative publication veto, **not a shared task budget**: all actual resource
limits remain per-job. Unrelated desktop pressure may yield `resource_pressure`
and refuse an otherwise good result. Counter identity loss/regression quarantines.
Local observed pids pressure is `task_limit`; manager OOM is `memory_limit`. Even a
worker that catches EAGAIN and emits otherwise valid output cannot silently publish.
The current kernel must expose hierarchical pids events without `pids_localevents`.

Use one stable private state directory, one sequential controller, and a trusted
host output directory. A state lock prevents overlapping controllers there;
existing MVP units also block admission. Never choose another state directory to
bypass quarantine. On restart, missing or inconclusive receipts block admission
before creating another unit, even if finite expiry probably ran. Operator review
must inspect fresh exact identities/receipts; the product intentionally provides
no automatic recovery, reset, retry, durable exactly-once journal or GC command.
Controller death means no host publication and leaves its intent quarantined.
Expiry still bounds worker lifetime independently. If the controller dies after
atomic publication, a complete result may already exist; do not auto-resend.

Profiles: memory 32 MiB–1 GiB, tasks 8–256, runtime 2–60 s, CPU 1–200%; defaults
above. Startup is bounded at 5 s, stop grace 2 s, and manager RPCs 3 s. Fresh host
and manager-ancestor memory/task headroom is checked before every job. `/tmp` is
an 8 MiB tmpfs; root is read-only, no host-writable bind exists. Other namespace
memory, processes and tmpfs metadata remain charged to MemoryMax/TasksMax. Core
dumps are disabled and descriptors limited to 128. Stdout/stderr never go to an
unbounded worker journal; bounded pipes and bounded host evidence are used.

## Ordinary native CAM host adapter (source-checkout lane)

The original MVP demo above remains opt-in. **CAM check** now routes from the
ordinary Python 3.13 `.venv/bin/heph cam check`, `CadOps.check_program` and the
generated `check_program` agent tool to the same frozen-epoch controller. The
trusted 3.13 caller captures project inputs and alone rechecks freshness and
projects a complete current record. It launches a *direct, reaped* trusted
`/usr/bin/python3` (3.14) host child through `native_cam_adapter`, with a
closed <=8192-byte JSON request, <=65536-byte receipt, suppressed streams,
explicit trusted source/dependency paths and allowlisted environment. This host child runs
`native_cam_execution.run_epoch`; it is **not** the native worker or a second
project publisher. The controller still owns the systemd/cgroup/bwrap job and
stable per-project quarantine state. No 3.13 dbus-python ABI graft, installer,
unsandboxed fallback, web dependency reuse or additional guardian is used.

The host request/acknowledgement uses closed `heph-native-host-1` envelopes.
Before launch the parent generates a fresh job ID and nonce, independent of the
project request ID and epoch. The controller uses that job ID (exclusive mkdir)
and retains the exact host request in its existing intent. The parent checks the
acknowledgement against its own expectation and the owned intent, identity,
receipt, frozen epoch/source manifest, resource binding and expected output.
Success additionally requires consistent successful terminal facts, pressure
observations, the pre-publication termination record and output bytes/digest.
Definite failure likewise requires correlated owned terminal facts; a cleanup
string alone is insufficient. The public caller repeats validation before any
classification or current projection. Replaying an earlier same-epoch receipt
cannot create a new current projection, even if it held a real successful result.

Missing, malformed, extra-field, wrong-type, uncorrelated or inconsistent
acknowledgements remain `native_check_unknown`. A create-only
`state/host-unknown.json` admission veto retains transport uncertainty even when
no job facts exist; it never replaces a controller receipt, clears itself, or
retries. Existing unresolved intents retain their quarantine too. This is not a
new recovery journal or another lifetime owner. Bounded no-follow regular-file
reads are shared for host request, acknowledgement and owned facts. The trusted
helper starts with `-I -S -B`, adds only checkout source roots and the installed
`/usr/lib/python3.14/site-packages` dependency directory, and runs no user-site,
`sitecustomize`, `.pth` or ambient Python-startup hooks. Distro dependencies remain
trusted installed code, not a newly sealed distribution; no packages are installed.
These negatives qualify faulty trusted transport, not a native-worker escape or
resistance to unrestricted same-UID modification of trusted state/dependencies.

The caller's monotonic deadline is forwarded across the interpreter boundary;
the host clamps its native profile to remaining whole seconds. Native checking,
capture, preparation and projection have a 120-second product ceiling. The
135-second Pi tool RPC bound in source allows acknowledgement of the controller's
bounded cleanup after a 120-second job. The normally resolved packaged sidecar
was found stale in independent review; artifact alignment and physical agent
cancellation/round-trip proof remain a separate gate. 180 seconds is the **test** envelope, not an
increased product bound. Missing distro interpreter/manifest/closure or malformed
host acknowledgement fails closed. A confirmed worker failure is distinct from
lost/unknown cleanup; a lost host never grants success, automatically retries or
reuses quarantined state. On loss of the caller the helper receives a parent-death
signal; the independent finite unit expiry is not mistaken for clean termination.
The guard is installed after imports and checks PPID 1: post-owned-identity
caller-death tests do not qualify every pre-guard or subreaper startup window.
A caller interruption reaps only its owned direct helper and leaves unresolved
native state for operator review, not a fabricated clean receipt. The shared
controller's positively identified `cancel(state, job)` is available for a
trusted caller after its job identity exists; Pi `session.cancel` currently
aborts the model run but is **not proven to cancel an already executing Python
CAM tool synchronously**. Do not claim that stronger property.

A scripted fake-provider selected the generated Pi tool and reached the real
`ToolProxy`, Python `ToolDispatcher`, `CadOps` and native worker on a synthetic
project; the test Python peer substitutes only for the sidecar's transport, not
for dispatch or native result. This proves deterministic routing, **not** real
model design competence or a complete production sidecar/HTTP full-harness lane.
Existing GET `/cam/status` still reads only the recorded projection and reports
`unknown` without native identity verification; it does not execute a CAM check
or upgrade a historical record to clean current authority.

## Native immutable-epoch foundation (explicit opt-in)

`native_cam_input.capture` binds the locked project epoch, five declaration
ledgers, config, registry bytes, part bundles, BReps and geometry namespaces into
a bounded hash-addressed transport. Missing/corrupt inputs have no live-store
fallback. `native_cam_execution.run_epoch` requires an explicit frozen dependency
root and its manifest digest. `native_cam_closure.freeze` builds that finite
closure from already installed audited distributions; it never installs packages.

The adapter reuses the same controller/manager/cgroup/bwrap lifecycle. Native
limits are 4 GiB, zero swap, 1024 tasks, 200% CPU and **120 seconds**, including
admission/preparation; 180 seconds is only the external test envelope. Scratch
is a bounded 64 MiB tmpfs. The installed CPython 3.13/native dependency closure is
separate from the distro host interpreter and is reverified before publication.

Inside containment, native CAM generation, in-memory emission/parsing, removal
booleans and weighted scene collision checks use the existing engine. The closed
summary binds tool/holder/scene, removal quantities and resolution-floor operands,
budgets, move/sample counts and explicit unmodelled-stock scope. Native stdout
and stderr are discarded; only the summary reaches the controller. A completed
check with a gouge/collision is blocking evidence, not a clean verdict.

**The worker summary is historical sampled evidence, not projection authority.**
The CLI/API now share `native_cam_public`: only the trusted host can confer
current authority after freshness checks and project a complete current result.
Missing audited dependencies fail closed; the legacy ownership path is not used.
No machining approval, continuous collision coverage or in-process-stock
collision model is claimed.

### Native coverage wire v2 (F01 repair)

`heph-native-cam-2-no-emission` adds closed `coverage_details` and
`collision_details` to each setup. Old count-only summaries are rejected.
Covered rows carry `(tag, operation)`; uncovered rows carry each tag and a
closed reason, with exact claimant identities for duplicate/global refusals.
Every relevant CAM tag must occur exactly once across these lists. Relevant
parts are the stock origin part plus this setup's operation parts. Aliases
remain **separate tags**; their claim identity is the frozen source-map
`(part, kind, solid, topology)` placement. Claims include operations in all
active setups, including unselected setups, but exclude withdrawn setups.
Keepouts and non-CAM tags are not machining features.

The bounded topology census has one ordered row per relevant part, an array
per solid and an entry per face: null for noncylinders, otherwise the existing
coverage check's rounded `(centre-x, centre-y, centre-z, radius)` key. Solid
and face totals bind to the frozen build metrics (maximum 20,000 faces total).
The host derives untagged rows `(part, solid, face)` from this complete census,
deduplicating cylinder keys and suppressing a key named by **any** resolvable
face tag, not merely CAM tags. Missing/extra/duplicate feature accounting,
face/part omissions and count/identity disagreement reject. Unsupported or
inconsistent topology accounting fails closed, never falls back to CURRENT.

Cylinder classifications/keys, order-occlusion geometry and collision/removal
quantities remain native measurements: the host does **not** repeat OCCT or
claim to prove those measurements against the BRep. Occlusion identities are
bounded to ordered local operation pairs; collision events bind to declared
operations/bodies/scene and their count/maximum. Their completeness relative
to geometry still depends on the contained native computation. Declaration
coverage identities and all their counts are independently checked on host.

Public coverage/event lists retain these validated identities, rather than
empty arrays falsely implying absence. Public operations carry a bounded
per-operation sample/move/tool summary (not full feed or move listings), marked
`native_operations_summary_only`. The historical `native_aggregate_only`
record flag remains the native freshness/projection discriminator; it does not
mean coverage identities are absent (`native_coverage_identities` is true).
The public mapping-shaped report fields need no schema widening. Program text
still exists only in worker memory and is never part of these records.

## Scoped acceptance and limitations

Run only the new unit suite and the sequential real driver, not the historical
Stage R destructive inventory or broad project suites:

```sh
PYTHONPATH="$PWD/core/src" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B \
  -m unittest discover -s core/tests -p test_execution_mvp.py -v
PYTHONPATH="$PWD/core/src" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B \
  core/tests/execution_mvp_live.py --root /private/new-live-evidence
```

For qualification, set an explicit allowlisted driver environment and private
HOME/TMP/XDG paths as in the evidence handoff. The live driver does so for its own
actors. Fault budgets are sequential: 12 tasks, 40 MiB for OOM, 2–4 s expiry. The
actor source seam is private to acceptance tests, has its own frozen source digest,
and is not enabled by CLI. Live evidence covers repeatability, isolation/network/
FD closure, bounded scratch/streams, malformed/binding/geometry/nonzero output,
resource faults including caught task refusal, timeout, cancellation, orphaned
launcher/descendant, controller death and real bus disconnection. Unit-only tests
cover inaccessible identity-reuse/collector branches and publication collisions;
they are not claimed as observed manager responses. Test pidfds target only freshly
owned sacrificial actors; the product has no numeric signaling or pidfd dependency.

This is a working local **execution MVP with a small actual CAM computation**,
not full native geometry generation, machining simulation, tooling selection,
post qualification, default application integration or manufacturing approval.
Disk retention across many successful operator requests is operator-managed.
Unrestricted malicious host accounts, kernel bugs, system-manager compromise and
storage power-loss guarantees beyond fsynced local atomic file publication are
outside the claim. Independent adversarial review is still required; an author
cannot supply independent acceptance of their own bytes. See the evidence-root
`implementation/HANDOFF.md`, `CANDIDATE.json`, `TEST-RESULTS.json` and `INTEGRITY.json`.
