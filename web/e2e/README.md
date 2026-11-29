<!--
Copyright 2026 The Hephaestus Authors
SPDX-License-Identifier: Apache-2.0
-->

# `web/e2e` — the Gate G4 Playwright suite

`pnpm test:e2e`, run from inside `web/`, is the literal Gate G4 command (`mission_plan.md`
Stage 4). It runs Playwright against a **real** `heph serve --web` on the public
clean-room fixture `corpus/public_fixtures/workspace/`.

```console
$ cd web
$ pnpm install --frozen-lockfile
$ pnpm exec playwright install chromium   # once per machine
$ pnpm build                              # `serve --web` serves web/dist
$ pnpm test:e2e
```

Run pnpm from **inside** `web/`, never with `--dir`: the flag moves the install but
not the version resolution, because corepack picks the `packageManager` field by
walking up from the current directory and there is deliberately no root manifest
(`CONTRIBUTING.md`, "pnpm: the pin, and where its settings live";
[`../../docs/install.md`](../../docs/install.md)).

`pnpm build` in `web/` is a real prerequisite, not a convenience: since
`http/serve.py::with_bundle`, the serving process serves the built bundle at
`/` and the API under `/api/`, so the browser loads the app from the same origin
that answers its requests — the topology a wheel-installed operator gets. With
no `dist/`, `heph serve --web` says so on stderr and serves the API alone.

## Isolated chat integration checks (no provider or production server)

From inside `web/` (with dependencies and Chromium installed as above):

```console
$ pnpm exec playwright test -c playwright.synthetic.config.ts
```

This separate configuration starts its own loopback Vite source server on
15273, refuses server reuse, intercepts all workspace HTTP/WebSocket traffic,
and points the fallback API proxy at unusable port 9, never production 8760.
It needs no web build, credentials, project writes or provider calls.
`synthetic/execution.spec.ts` covers admission, drafts, refusal, reconnect,
missed-terminal reconciliation, Stop and tool/question presentation;
`synthetic/layout.spec.ts` measures pointer/keyboard interaction and overflow at
843, 1000, 1024, 1279 and 1440px. Screenshots and failure traces go under
`/tmp/hephaestus-integration-validation/browser/`.

These tests use the actual browser application with synthetic API evidence;
they do **not** validate packaged-sidecar/provider E2E or the CAD viewport.
Run the real Gate G4 suite above separately on an owned public fixture after
building and staging matching artifacts, never against a live user project.

## What stands the world up

| File | What it does |
|---|---|
| `global-setup.ts` | spawns the harness and waits for its handshake; every failure is fatal and named |
| `harness/serve_fixture.py` | materializes the fixture, builds `tread` + `riser`, starts the scripted provider, starts **`heph serve --web`**, reopens the committed transcript's two sessions, then stays alive |
| `harness/world.ts` | reads the handshake; `api()`, `apiBytes()`, `route()`, `open()`, `uuid7()` |
| `harness/no_agent_serve.py` | a **second** `heph serve --web` with no `providers.json`, for §7A.12 case 6. Started and stopped by `composer.spec.ts` itself, because `agent_unavailable` is a property of a differently configured serve rather than of a different page |
| `global-teardown.ts` | SIGTERMs the harness, which unwinds the server (and its `serve.json`) |

The scripted model runs **in the harness process**, and `.heph/providers.json`
points the served process's sidecar at it. The workspace process is the shipped
one; a fake model inside it would make the gate a test of a modified server.

## Clause map

| Clause | Where | Note |
|---|---|---|
| G4.0 | `playwright.config.ts` | one browser, no retries, one worker, no `--pass-with-no-tests` |
| G4.1 | `corpus/public_fixtures/workspace/` | see its `README.md` for the §14 requirement ledger |
| G4.2 | `dom.spec.ts` | tree rows == `geometry_count` **over HTTP**; the three-number invariant is `tests/web_workspace` |
| G4.3 | `dom.spec.ts` | DOM ↔ projection **set equality**; projection ↔ `part.*` is `tests/web_workspace` |
| G4.4 | `dom.spec.ts` | badges vs a subprocess `heph check --json`, expectations derived from the subprocess's own document |
| G4.5 | `viewport.spec.ts` | before/after delta inside a decoded solid-pass mask, via `helpers/maskDelta.ts` |
| G4.6 | `viewport.spec.ts` | pairwise centroid distances out of `window.__hephaestus_viewport__` |
| G4.7 | `viewport.spec.ts` | the plate's **server** bytes against the committed golden |
| G4.8 | `stream.spec.ts` | `heph agent` from the command line, streaming into an already-attached panel |
| G4.9 | `stream.spec.ts` | `data-history-pages` > 1 on the panel root over the committed >250-event transcript, with §8(b)'s negative half beside it: at the latest page the count is an attribute and no counter row is drawn |
| G4.10 | `stream.spec.ts` | nested tab with `data-thread-kind="quick_edit"`, child transcript reopened |
| G4.11 | `stream.spec.ts` | every archived `(session_id, ordinal)` id in the DOM exactly once |
| G4.12 | `harness/archive.ts` | named screenshots attached; **never** compared to anything |
| G4.D | `stream.spec.ts` | containment + groundedness over `JSON.parse(payload.text)`, `R` read from `schemas/tools/*` |
| G4.X | `dom.spec.ts` | the DFM action's findings, with topology descriptors |
| §7A | `composer.spec.ts` | the composer (INTERFACE.md §7A, §19.17/§19.20/§19.26/§19.28/§19.30). §7A.12's cases 1, 2, 6 and 7: a part created by the composer's own turn appears in the tree with **no manual reload**, the context chip row is droppable and the disclosure matches `POST /context/preview` byte for byte, a serve with no runtime renders the composer disabled with its named cause and the path, and `POST /sessions` refuses `quick_edit` and a partless `part`. Cases 3 and 4 are pytest by §7A.12's own instruction ("it asserts on the ops layer, not the DOM"): `server/tests/test_context_envelope.py` and `server/tests/test_request_binding.py`. Case 5 is `ask.spec.ts`. **Every session here is created in the browser** — §7A.9 forbids this and G4.8 sharing a fixture, because a G4.8 driven through the composer would test a self-observation instead of a cross-process round trip |
| §7A.7 | `ask.spec.ts` | a browser answers a suspended `ask_user`: `self` / `other` on two attached tabs, and `abandoned` in place after a cancel. Under G4's `ask_user widgets` deliverable (INTERFACE.md §0.2's Stage-4 row), not a new clause |
| **G10A** | `export.spec.ts` | egress (INTERFACE.md §22, Stage 10A): the panel's download equals the recorded blob byte for byte, the token is in no URL the browser issues, the pin survives a newer build, the DFM pack's kerf is reported, `/artifacts/{ref}/bytes` refuses the export ref **and** a `build`-relabelled ref naming the same blob, the key ladder's three clauses, and a `gc.collect()` that leaves the export and its source build reachable. **A different gate from G4/G5** — G4 and G5 do not mention export and the Stage 10 amendment edits neither |

**G10A's "same digest" clause is discharged on the replay path, and the reason is
measured.** `step` and `dxf` are not byte-deterministic — OCCT stamps wall-clock
time into the STEP `FILE_NAME` header and the DXF writer does the same — so two
fresh executions over one frozen artifact differ whenever they cross a second
boundary; and for the four formats that *are* deterministic (`stl`, `glb`,
`3mf`, `svg`) a fresh-key re-export produces the identical content-addressed
stem and is refused `target_exists` by the create-only install. The digest half
therefore rides the idempotency-key replay, which is what §22.2 says the key is
for, and the pin half is asserted on geometry. `export.spec.ts`'s header carries
the full argument.

**The scripted model dispatches on the request, not on turn order.**
`serve_fixture.py::scripted_turns` hands `FakeOpenAI` a list of identical
resolvers, each of which reads the request: a conversation with a tool result in
it gets the closing text turn, a prompt carrying the handshake's
`ask.sentinel` gets the `ask_user` suspension, anything else gets G4.8's
`run_checks`. A positional script made every spec's turns depend on which specs
had already run, which is a coupling that only ever bites when someone adds a
spec.

## Model selection (#120)

`pnpm exec playwright test e2e/models.spec.ts` uses this same packaged world,
not the synthetic server. The disposable provider has two declared models:
its historical image-capable default and a second text-only model. The test
starts on the non-default, sends a text turn, changes model through the actual
picker, and checks both server readback and the **model identities received by
the provider's HTTP handler**. The harness records only request indices/model
IDs in a scratch JSONL file, never headers, credentials or prompt bodies.
Selection sends no request to the model and preserves the draft/session/history;
a subsequent `ask_user` turn proves busy rejection and same-model continuation.
Browser reload checks re-adoption; durable sidecar restart is covered by the
agent tests, not claimed by this browser test.

Closed/open screenshots at 843px and 1440px and sanitized readback/request
evidence go to the test's `model-selection/` directory under Playwright's
output directory (set `--output` to an owned unique root for validation).
No shared historical evidence directory is written. The actual
narrow-width expand affordance is used, and no token remains in the captured
URL or visible page text. The existing RPC wiring regression separately checks
that the selected model's image capability reaches the next tool/model request.

## Stop delivery recovery

`pnpm exec playwright test e2e/stop-recovery.spec.ts` starts a separate owned
packaged world through `recoveryWorld.ts`, using the existing **unchanged**
16-request fake-provider script. It aborts a Stop before forwarding, explicitly
retries only after same-run reconciliation, reloads an undelivered waiting
question, withholds a delivered Stop response until the real terminal has
removed the control, and holds a browser-submitted prompt response across its
run's terminal. Server execution/question readback remains real; browser
traffic outside that fixture origin is refused. Screenshots and sanitized
run/terminal identity attachments are retained in the test output.

A fetch failure cannot distinguish a dropped request from a lost response: the
UI says delivery is uncertain, never that cancellation succeeded. Retry is an
explicit same-run action after a fresh authoritative read, not a timer. An
acknowledgement means cleanup is pending, not that the run has terminated.
Terminal events clear Stop immediately without granting send/model admission;
those still require reconciled execution authority. Delivery intent is
session-owned in memory, not durable: reload must read authority again and may
offer ordinary Stop for the active run, never invent an earlier receipt or
replay a write. Permanent store/component regressions are
`test/stream/stopRecovery.test.ts` and `test/stream/composer.test.tsx`.
`stop-unknown-receipt.spec.ts` owns another unchanged-script world: a lost
browser prompt response plus a dropped Stop must permit explicit same-run retry
after fresh authority, without enabling Send/Answer or duplicating the prompt.
`test/stream/stopUnknownReceipt.test.ts` also pins the stale-read and successor
guards for that combination.

## Image identity (owned packaged world)

`pnpm exec playwright test -c playwright.images.config.ts` runs the focused
`image-identity.spec.ts` cases; the full packaged suite also includes them. Each owns
its own disposable workspace, provider script and server, so it consumes no
shared G4 script slots. Python renders two distinct views; provider observations
validate decoded PNG/MIME/dimensions and hash-to-render-ref identity. Browser
assertions compare the live bytes with the immutable artifact endpoint, then
reload to check recorded captions and metadata-only placeholders. A separately
selected text-only session refuses without claiming that no vision model exists.
A test-only Node launcher confines sidecar sockets to the owned provider; the
browser refuses requests outside its owned server. All model replies are scripted
transport probes, never evidence of visual understanding. Evidence and fixture
cleanup records remain in the Playwright output directory.

The Sol case actually selects native `openai-codex/gpt-5.6-sol` from pinned Pi
0.80.10. Production native-provider configuration is unchanged: the owned test
launcher redirects only the exact Codex endpoint URL to loopback, without
altering model metadata, request bodies, image blocks or serialization. The fake
endpoint refuses WebSocket upgrade, then observes the same SDK execution's HTTP
SSE fallback (including zstd request decompression). It verifies the ordered
`function_call_output` text descriptors and `input_image` data URIs against live
browser and immutable-artifact bytes. There are exactly two Sol HTTP requests
per world; a separate missing-build world verifies ordinary tool failure and
zero images. These are transport/identity checks, **not Sol vision reasoning**.

`agent/test/sol-image-refusal.test.ts` runs real pinned Pi/ToolProxy loops with
synthetic malformed base64, hash mismatch, MIME mismatch, oversized dimensions,
and excess image counts: every continuation carries zero `input_image` blocks.
Its synthetic false-capability seam supplements, rather than substitutes for,
the browser's actual text-only admission test with Sol available. Network guard
units reject external HTTP, WebSocket, direct socket and unrelated loopback
attempts before connection. Existing G4 fake scripts and budgets are unchanged.

## Three things that are easy to get wrong here

**The token.** `open()` loads `#t=<token>` first and then navigates to the §4.5
route. `#t=` and `explode_t`'s `t=` are the same letter in the same fragment;
`api/token.ts` discriminates on the leading slash, and `dom.spec.ts` asserts the
token does not survive in the URL.

**Idempotency keys are UUIDv7.** §2.5's ladder refuses anything else by name, so
`crypto.randomUUID()` (v4) tests the refusal rather than the mutation. Use
`uuid7()` from `harness/world.ts`.

**`heph` verbs run under the handshake's `python`.** The materialized fixture is
outside this repository's uv workspace, so `uv run` from inside it finds no
`hephaestus`. `world().python` is the interpreter the harness itself is running.

## What is renderer-pinned, and therefore deferred in CI

G4.7 compares against a committed golden, and a golden is valid only for its
`(container image, renderer version)` pair (`verification.md` Tier 2). §14 says
the browser gate runs "inside the same pinned CI container image as
`tests/render`" — and that image landed 2026-08-28 (`docker/ci/Dockerfile`,
built and pushed by `ci-image.yml`, consumed by digest). So this suite is no
longer deferred: `ci.yml`'s `render goldens (pinned image)` job runs
the Gate G4 browser command there, alongside `tests/render` and
`tests/web_workspace/test_g4_section_golden.py`. The stock-runner jobs deselect the
two pytest modules by the `pinned_image` MARKER and never run the browser gate. Both G4.7 halves **fail by name** on an unmatched renderer
rather than skipping, so the pin can never quietly become a pass.
`docker/ci/README.md` has the recipe for running them locally in that image
without the container writing build state into your worktree.

Note the two halves do not agree about *when* they may run. The pytest half
refuses up front on the renderer **string**; the Playwright half builds the
fixture live and compares **bytes**, so it passes on any host whose pixels
happen to match. Measured 2026-08-28 on an Arch host at llvmpipe 22.1.8: the
served plate is byte-identical to the golden baselined on llvmpipe 20.1.2, so
the pytest guard is stricter than the assertion it guards. Conservative and
deliberate — but do not read a green e2e G4.7 on a dev host as evidence that
the pytest half would pass there.

## `helpers/` — harness code, never app code

Nothing under `web/src` imports it and `pnpm build` never sees it. §5.4 puts
G4.5's whole mechanism in the harness ("All three steps run in the **test
harness**, never in the workspace… the app ships no pixel reader").

| Module | What it is |
|---|---|
| `helpers/png.ts` | an 8-bit truecolour PNG decoder over `node:zlib`; refuses 16-bit/indexed/greyscale/interlaced **by name** |
| `helpers/maskDelta.ts` | `maskForPalette`, the `inside`/`band`/`control` partition at dilation radius 2, and `assertVisibilityDelta` (inside ≥ 0.10, control ≤ 0.01) |

Both are unit-tested from `../test/pngDecode.test.ts` and
`../test/maskDelta.test.ts`, against files a separate encoder wrote.

**Sizing the canvas to the pass.** `inspect_part` exposes no width/height, so
the pass is always 960×720 and the *canvas* is what moves: `viewport.spec.ts`
lifts the viewport to a fixed 960×720 box at the origin with
`pointer-events: none`, so the frame is whole and the Results toggle underneath
stays genuinely clickable. Take the frames with explode collapsed — at `t = 0`
the viewport frames the plain scene bbox, which is the extent the `mask` channel
frames, so the two cameras agree by construction.

## Selectors this suite reads

`[data-tree-row]`, `[data-geometry-index]`, `[data-geometry-label]`,
`[data-source]`+`[data-value]`, `[data-panel]`, `[data-inspector-panel]`,
`[data-field]`, `[data-check]`+`[data-badge]`, `[data-dfm-finding]`,
`[data-dfm-descriptor]`, `[data-visibility-toggle]`, `[data-testid="viewport"]`
with `data-glb-state` / `data-artifact-ref` / `data-section-state`,
`[data-viewport-canvas]`, `[data-appearance]` / `[data-appearance-control]`,
`[data-explode-t]`, `[data-section-control]` with
`data-section-plane`, `[data-section-plate]`+`data-plate-ref`,
`[data-testid="stream-panel"]` — which carries `data-stream`,
`data-history-state` and `data-history-pages` **unconditionally**, since
§7.4(a)/§8(a) make the drawn badge and the drawn page counter exception-only and
a gate cannot read a row that is not mounted (§7.4(b), §8(c)) —
`[data-testid="transcript"]`, `[data-history-bar]` and `[data-stream-state]`
(the two DRAWN exceptions, absent in the steady state),
`[data-session-create]` / `[data-session-ask]` / `[data-session-create-menu]`,
`[data-session-strip]` with `[data-session-create-menu]` / `[data-session-create]`
as its LEADING interactive element and no collapse control at all (§4.1(h) C25,
amended 2026-09-20 — the former `streamHeader` band is struck, and so is the
Stream's collapsed state: the column has one drawn state),
`[data-jump-latest]` horizontal outside the transcript scroller (§7.4 C20),
`[data-session-tab]` with
`data-thread-depth` / `data-thread-kind`, `[data-event-id]`+`data-surface`,
`[data-tool-name]`+`data-status`+`data-tool-call-id` (with §7.2 (a)'s
`data-chip-repeat` / `data-event-ids` / `data-tool-call-ids` on a coalesced
row), `[data-chip-detail]`+`[data-chip-detail-count]`, `[data-field-state]`,
`[data-image-state]`+`data-mime-type`, `[data-terminal-state]`,
`[data-testid="no-token"]`.

G4.6 reads the scene graph rather than the DOM, through
`window.__hephaestus_viewport__.solids()` (`../src/viewport/testHook.ts`). The
pairwise **subtraction** is the harness's, not the app's.
