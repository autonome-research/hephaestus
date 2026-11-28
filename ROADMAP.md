<!--
Copyright 2026 The Hephaestus Authors
SPDX-License-Identifier: Apache-2.0
-->

# Roadmap

Short and current. The owner edits it. Agents read it first (see
[AGENTS.md](AGENTS.md)) and name the item their work advances. Each item says what
the user can do when it is finished.

Last updated: 2026-11-27.

## Now

1. **`origin/main` is the version that works.** Land the five locally verified
   UX, camera and turn-control repairs (PR #129).
   *Done when:* the PR is merged with CI green.
2. **Interface and process refinements.** The owner's list of tweaks to the web
   workspace, landed as small PRs.
   *Done when:* the owner has checked each tweak in the browser.
3. **The end-to-end gate stays green.** `cd web && pnpm test:e2e` (Gate G4)
   passes on `main` locally and in CI.
   *Done when:* the suite passes on a fresh checkout of `main`.

## Next

4. **Reuse pi's provider logins in the provider UI.** Offer the providers and
   models that pi already has credentials for, so no separate sign-in is needed.
   A prototype exists on the local branch `wip/durable-spike-import`
   (its agent/durable/providers directory). Port only this feature, as a standalone PR on the
   current runtime.
   *Done when:* on a fresh project the user picks a pi-authenticated provider and
   model and chats, without entering a key.
5. **Decide on CAM (Stage 14).** `feat/cam` (43 commits) and the snapshot branch
   `wip/cam-uncommitted-20261127` hold the work. Two known defects block it: a
   worker death in multi-setup runs reports `partial=false` with setups missing,
   and killing the cleanup guardian leaves its worker alive. Either fix them and
   land CAM behind a flag, or park it explicitly.
   *Done when:* the owner has chosen, and the chosen path is merged or recorded
   here as parked.

## Later

6. **Branch and worktree cleanup.** Prune broken worktrees and delete merged
   branches, from a list the owner approves.
7. **Durable runtime, side by side.** If still wanted, bring pi durable in as a
   separate sidecar package selected by configuration, with the current runtime
   as the default. It must not replace the current agent runtime in one step.

## Parked

- **Full durable migration** (local branch `wip/durable-spike-import`). It
  replaces the agent runtime outright and was never integrated or accepted. Keep
  it for reference only.
