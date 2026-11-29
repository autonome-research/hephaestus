<!--
Copyright 2026 The Hephaestus Authors
SPDX-License-Identifier: Apache-2.0
-->

# `web/` — the Hephaestus workspace client

An observation and provenance instrument that happens to have an editor
(`INTERFACE.md` §0). It is a **pure client** of `server/http`: it holds no
geometry logic and computes no fact (§1). Numbers, IDs, verdicts and provenance
are the server's; pixels, camera and hover state are the client's.

## Commands

```console
$ cd web
$ pnpm install --frozen-lockfile
$ pnpm build       # tsc --noEmit && vite build → web/dist
$ pnpm typecheck
$ pnpm lint
$ pnpm test        # vitest: workspace state, URL, token handshake
$ pnpm test:e2e    # Playwright — see e2e/README.md; build first
```

Run pnpm from **inside** the package directory, never with `--dir`: the flag moves
the install but not the version resolution, because corepack picks the
`packageManager` field by walking up from the current directory and there is
deliberately no root manifest (`CONTRIBUTING.md`, "pnpm: the pin, and where its
settings live"; [`../docs/install.md`](../docs/install.md)).

To drive it against a live project:

```console
$ cd <project> && heph serve --web            # prints http://127.0.0.1:8760/#t=<token>
$ cd web && HEPH_WEB_API=http://127.0.0.1:8760 pnpm dev
```

Vite's dev server is a development convenience proxying `/api` (including the
`/api/v1/events` WebSocket) to a running `heph serve --web` (§3). In production
the built assets ship inside the wheel and `--web` serves them from
`importlib.resources`.

## Layout

| Path | What lives there |
|---|---|
| `src/copy.ts` | **Every** human-facing string, in one file, so clean-room hygiene is auditable in one place (§3) |
| `src/system/tokens.css` | The design-token file; `*.module.css` beside each component (§3) |
| `src/state/workspace.ts` | §4.5's closed record, the **single pin authority**, and URL serialization |
| `src/state/react.ts` | `useSyncExternalStore` binding + the URL sync |
| `src/api/` | The `/api/v1` fetch path, the §2.4 refusal envelope, the wire types, TanStack Query wiring |
| `src/components/Fact.tsx` | §4.6's `<Fact>` primitive — the only element that may mint `data-source` |
| `src/components/rail/` | §13's read-only half: part tree, git dirty markers, versions |
| `src/components/stage/` | Stage tabs, Monaco script view, viewport, and Inspector shell |
| `src/components/inspector/` | Properties, checks, DFM, results, sourcing, provenance, and export panels |
| `src/stream/` | §7/§8 transcript model plus composer context, gating, socket resync, history paging, and threading |
| `src/components/stream/` | Session tabs, Composer, tool chips, thoughts, images, interactive `ask_user`, and transcript rendering |
| `src/components/ProvidersPanel.tsx`, `src/components/SignInDialog.tsx` | Runtime attachment, provider selection, and credential flows |
| `src/components/inspector/ExportPanel.tsx`, `src/api/exports.ts` | Export selection, admission, and download flows |
| `eslint-rules/no-derived-fact.js` | §1's boundary, made mechanical |
| `test/fixtures/record-normalized-events.mjs` | Records `normalized-events.json` by running the sidecar's own normalizers; see below |

## The rules this code exists to keep

**The pin has exactly one authority.** `artifact_ref` and `pin_mode` are not
writable through `update()`; there are three doors (`hold`, `followCurrent`,
`observeCurrent`) and `observeCurrent` — the only path a server response may
take to the pin — is a no-op while held. Publishing a new build never advances a
held pin (§4.5, G5.6).

**Nothing displayed is computed here.** Every fact renders through `<Fact>` with
a `data-source` naming the response field. `heph/no-derived-fact` rejects a
derived `value` (arithmetic, `.length`, `Math.*`, coercions, folding array
methods), a non-static `source`, and a `data-source` on any element that is not
`<Fact>`. The geometry count in the tree is the server's explicit
`build.geometry_count` field, never a recount of `geometries` (§6.1, G4.2).

**The two axes never blur.** The header shows the artifact axis (pin, build
state); the rail shows the git axis (dirty markers, versions). Dirtiness is a
`git status` fact about `parts/*.py` and is disjoint from artifact and
publication state (§13.1).

**"Publish" is never a word in the UI.** A build becoming `current` is "current
build"; a `git tag` is a "tag release" (§13.2).

**Script paging never re-reads the mutable source.** Page 0 is
`GET /parts/{part}/script`; every later page is
`GET /artifacts/{snapshot_ref}/text?offset_bytes=` at a cursor the *server*
supplied — `tool_schema.md`'s continuation rule, in its web spelling.

**History and the live stream are never merged.** They are not in one namespace:
a live event is `(run_id, seq)`, a historical one `(session_id, ordinal)`, and
`data-event-id`'s separator (`#` vs `@`) says which. History is the transcript's
prefix, the socket its suffix, the boundary a **visible seam**, and a
`4409 resync_required` leaves a **labelled break** that is never healed from
history — §2.7 is explicit that a dedupe across the two would never match
(§2.7, §2.8, §8).

**The prefix is segmented by turn before anything is grouped** (§8(f), amended
2026-09-03). Every history event carries a `turn` ordinal and every
`user_prompts` entry carries the same one, so `stream/transcript.ts` emits, per
turn in ascending order: the `[data-row="user-prompt"]` row (identity
`<session_id>@turn:<n>`), its `[data-row="turn-outcome"]` row when the record has
one, then that turn's grouped rows. Consecutive text events never group across a
turn boundary — that fusion is the defect the segmentation exists to end. Events
carrying `turn: null` lead as a prologue with no prompt row; a sidecar too old to
send `turn` falls back to segmenting at `user_prompts[].seq` by prompt index, and
the two rules are never mixed within one page. **No run structure is
reconstructed:** a turn is one thing the operator asked, a run is one live
execution, and the prefix has only the first.

**The seam says which boundary it is** (§7.4). `data-seam-kind` is `end` when
this tab held the run below the seam from its first frame, and `mid-run` when it
attached with the run already in progress — decided from held frames alone (a
live run's `seq` starts at 0, so a first frame with `seq > 0` proves frames went
by unseen), never from history.

**The tail read is prefix material, and prompts fold by `turn`** (§8(h)). The
panel retains a page's `end_cursor` and hands it back as `?after=` to read what
was recorded since. Events never repeat; a **trailing zero-event turn does**,
because it sits at the end mark and belongs to no later page — so tail output is
folded into `user_prompts` **by `turn`, keeping the later copy**, never appended.

**A tool chip never reads an unknown outcome as success.** `data-status` is
`running | ok | error`, plus §7.2's own named fallback `unknown` for a historical
result whose failure flag `normalizeEntries` could recover from neither Pi's
`isError` nor the serialized envelope's `status`. `data-field` nodes are exactly
the keys of `JSON.parse(payload.text)`, which satisfies §7.2's containment
obligation for every tool and its groundedness obligation by construction; a
result that is not a JSON object renders `data-field-state="unparsed"` with zero
fields and a stated reason (G4.D).

### Re-recording the stream fixture

The stream component tests run against **recorded** engine output, not
hand-written events, because what they assert is what the engine emits:

```console
$ (cd agent && pnpm build)
$ node web/test/fixtures/record-normalized-events.mjs
```

The output (`web/test/fixtures/normalized-events.json`) is committed with a
provenance block. Re-recording is its own change, carrying the normalization
change that caused it — the churn policy the render goldens use. It is **not**
G4.11's event archive (`tests/web_workspace/goldens/events/`, server-side, over a real
project); §14 forbids a browser-rendered golden family and this is not one.

## Implemented operator surfaces

The client now includes the Inspector panels, Composer and browser-created
sessions, interactive `ask_user` answers, provider/runtime attachment and
credential flows, export controls, and the Playwright acceptance suite. The
suite map and its prerequisites live in [e2e/README.md](e2e/README.md).

The architectural boundary is unchanged: the browser may initiate operations,
but it does not compute geometry, verdicts, provenance, or derived engineering
facts. Those remain server-owned and arrive through the documented API.
