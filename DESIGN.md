<!--
Copyright 2026 The Hephaestus Authors
SPDX-License-Identifier: Apache-2.0
-->

# CAM owned-group and terminal-projection repair design

## Scope and invariants

This repair starts at clean `feat/cam` commit
`daecd836715ca69f21186dc43775e069b7db2612` (tree
`1aa4d40dcfdaefcfd62004ef969c0a16c9071d32`) and changes only two residual
failures: recycled process-group ownership and preterminal CAM projection.
Captured setup census, measured numerical bytes, typed interruption rows,
sample/move caps, the absolute CAM deadline, the fixed cleanup budget, and all
existing epoch/native-integrity checks remain unchanged.

The two non-negotiable invariants are:

1. A signal is sent only while a non-recycled identity proves ownership of its
   target. Reaping the worker leader is the final cleanup step, so its PID is an
   ownership anchor until every owned same-group descendant is gone.
2. A projected row is live authority only when an immutable completion record
   binds the exact request and status bytes and the projection-state CAS makes
   that record current. Streamed or merely prepared rows are historical facts,
   never projected success.

## Process ownership state machine

| State | Authoritative identity/storage | Transition | Allowed signal/reap |
|---|---|---|---|
| `parent-lease` | caller's refcounted Linux subreaper lease | guardian starts in its own session | none |
| `guardian-startup` | guardian PID and guardian session/process-group held by the parent | worker spawn begins | parent may use the existing narrow adopted-child proof for the guardian startup group only |
| `worker-registered` | `(worker PID, /proc start-time)` sent before caller code | caller target starts; its first operation may be `setsid` | exact worker signal only until group identity is established |
| `worker-group-owned` | live or unreaped worker leader with matching start-time; `pgid == worker PID` | target and inherited descendants run | exact pidfd/worker signal and `killpg(worker PID)` |
| `cleanup-frozen` | exact leader is stopped or already an unreaped zombie | group is killed; adopted same-group descendants settle | reap only specifically enumerated adopted children whose `/proc` pgrp equals the owned leader, excluding the leader |
| `descendants-drained` | unreaped leader PID still prevents numeric reuse | no owned same-group descendant remains | reap exact leader last |
| `acknowledged` | guardian acknowledgement follows leader-last cleanup | parent accepts normal cleanup | no fallback signal |
| `stale-registration` | current PID/start pair differs or PID is absent | guardian already reaped leader or another helper-owned path completed | **no signal and no group wait**; leader-last invariant means no owned same-group descendant can remain |
| `released` | all helper-owned PIDs absent; receiver/descriptors closed | release subreaper refcount | restore exact prior process policy after final concurrent lease |

The worker leader's unreaped kernel identity is the storage boundary that
prevents PID and process-group aliasing. `/proc` start-time and pidfd protect the
live-leader check; neither is treated as proof about a recycled group. Direct
adoption plus pgrp identity protects descendant reaping. The application parent
never calls `waitpid(-1)` and never waits an unrelated PID.

### Process failure/ownership table

| Failure | Required owner action | Result |
|---|---|---|
| guardian dies before worker spawn | parent reaps guardian; no worker exists | bounded clean return |
| guardian dies during spawn before registration | parent first proves an adopted member of the guardian's isolated startup group, then kills/reaps that group | no speculative group signal |
| guardian dies after registration, before worker `setsid` | parent validates and stops exact worker; pgrp is not worker PID, so kill exact worker only; registration precedes caller descendants | leader reaped last |
| guardian dies after worker `setsid` | parent validates/stops leader, proves `pgid == worker PID`, kills group, reaps adopted matching-pgrp descendants, then exact leader | strict PID absence |
| worker leader dies with descendants | guardian/parent observes death without reaping (`waitid(..., WNOWAIT)`), kills the still-anchored group, drains descendants, reaps leader last | no recycled-group window |
| descendant dies first | owner reaps only adopted matching-pgrp PID | leader remains anchor |
| cleanup acknowledgement is lost after completed cleanup | registration is stale/absent; parent sends no signal | unrelated recycled group survives |
| guardian cleanup raises | guardian attempts leader-last cleanup; absent acknowledgement invokes the same parent proof | fixed-budget fail closed |
| concurrent bounded requests | each request has a distinct registered leader; shared subreaper policy is lock/refcount protected | no cross-request waits/signals |
| unrelated live child or adopted orphan exists | it is neither exact worker nor matching owned pgrp | remains caller-waitable |
| fixed cleanup deadline expires | raise cleanup failure; never broaden waits or target selection | no semantic downgrade |

`waitid(WNOWAIT)` replaces liveness checks that can reap implicitly. Adopted
children are enumerated from the surviving owner's `/proc/.../children`, then
checked against the owned pgrp and reaped by exact PID. This is Linux-specific;
there is no macOS claim. Deliberate descendant session escape remains outside
the existing inherited-group contract.

## CAM completion and projection state machine

Each whole-program request receives a parent-generated unpredictable
`request_id`. The identifier is projection metadata only and never enters a
public `ProgramStatus` row.

| State | Durable data | Transition/authority |
|---|---|---|
| `captured` | captured input epoch and ordered setup census | no success authority |
| `measuring` | private streamed `_CamProgress`; immutable measured values in memory | historical facts only |
| `prepared` | final `current_statuses(..., complete=True)` result sent on the ordered pipe before publication | complete candidate, but not live/projected authority |
| `completion-prepared` | status blob plus immutable completion blob binding version, `request_id`, status blob hash and full-census fact | blobs are nonauthoritative until projection CAS |
| `committed` | one `ProgramProjection` contains the exact request id, status blob and completion blob; project-state pointer CAS succeeds under project-config then lexical part locks | **linearization point for durable terminal acceptance and live projection** |
| `acknowledged` | terminal `result` message for the same request | normal direct return |
| `recovered-commit` | terminal message missing, but bounded parent read finds the current projection and validates exact completion/status/request binding | return the already prepared typed result; no inference from progress or missing acknowledgement |
| `interrupted` | no matching committed projection | convert captured/progress rows to typed death/timeout rows; do not alter projection |
| `historical-stale` | committed status bytes remain immutable while epoch/completion validation contributes stale reasons | readable history, never current passing authority |

The project-state pointer CAS is the single visibility/acceptance boundary. The
completion blob exists before the CAS, so a crash before CAS leaves the prior
valid projection untouched. A crash after CAS leaves a self-contained durable
commit that a reader and the supervising parent can validate. Recovery requires
the matching projection to remain current and unstale; a later epoch change
therefore cannot resurrect the earlier prepared success. There is no
best-effort invalidation path.

### Completion/failure table

| Boundary/failure | Direct result | Projection |
|---|---|---|
| death/timeout before census | existing census-unavailable blocking sentinel | previous projection unchanged |
| death/timeout after census or progress, before preparation | one blocking row per captured setup; measured bytes unchanged | previous projection unchanged |
| death after preparation, before projection CAS | blocking historical rows | previous projection unchanged; prepared blobs do not authorize |
| death after projection CAS, before terminal pipe acknowledgement | exact prepared typed result recovered only from matching durable completion | matching projection is live |
| normal terminal acknowledgement | prepared facts after final current-epoch revalidation | matching projection is live when current; otherwise the same historical facts are stale and blocking |
| missing completion metadata (old projection) | never used to recover a request | rows remain readable but gain `completion_evidence_unavailable` stale authority |
| corrupt/missing completion blob or mismatched request/status hash | never accepted | rows remain historical and blocking through stale authority |
| corrupt/missing status blob | no fabricated success | explicit blocking projection read; completion cannot validate |
| concurrent request B fails before commit after valid A | B blocks | A remains current; B never swaps the pointer |
| concurrent A and B both commit | each direct result binds its own request; missing-ack recovery requires the current exact token | pointer CAS order chooses current projection; neither failure erases the other |
| input/declaration/native bytes move | existing `current_programs` and locked `stale_epoch` checks apply before commit | immutable status bytes retained; stale reasons block live use |

## Locking, bounded work, and consumers

Measurement, native hashing, review work, and serialization stay outside
writer locks. Final status normalization occurs before commit. `_project`
retains project-config then lexical part-lock order and the existing final
native/epoch checks. It writes only fixed-size metadata plus already-built
canonical status bytes inside the killable worker. The parent recovery path is
strictly O(1): one lock-free projection pointer read and two content-addressed
blob reads, with no lock acquisition, census/store walk, geometry, retry loop,
or reviewer call.

Selected requests and single-setup/historical checks do not project and retain
the existing terminal-message rule. Full requests alone use durable completion
recovery. `projected_statuses`, CLI/bridge/reviewer/ladder consumers all receive
the same completion-gated rows; no consumer may infer success from `_CamProgress`.
All `run_bounded_pass` consumers retain their protocols and refusal vocabulary;
only `kill_process_group=True` cleanup ownership changes.

## Acceptance controls

Before implementation, rerun the original deterministic recycled-group probe
and post-publication-death probe unchanged and preserve unique failing receipts.
Focused green controls must include:

- stale registration sends no signal; normal, dead-leader, pre/post-`setsid`,
  guardian-loss and descendant cleanup retain strict PID absence;
- lost acknowledgement after leader-last cleanup cannot target a recycled
  group; unrelated child/orphan waitability and concurrent subreaper leases;
- full CAM death/timeout before preparation leaves any prior healthy projection
  intact and emits complete blocking census rows;
- death after durable commit but before pipe acknowledgement recovers the exact
  committed result; death before commit blocks and cannot publish late;
- missing/corrupt/mismatched completion evidence blocks projected authority;
- a subsequent/concurrent healthy request remains valid and a failed request
  cannot erase it;
- projected/current statuses, CLI, bridge, reviewer and ladder agree; selected
  requests never project; no private transport marker leaks;
- BRep/bundle corruption remains blocking and exact restoration preserves
  simulation/collision bytes; existing epoch/storage/review/collision controls,
  caps, elapsed ceilings and full/selected census semantics remain unchanged.
