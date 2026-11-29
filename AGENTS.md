<!--
Copyright 2026 The Hephaestus Authors
SPDX-License-Identifier: Apache-2.0
-->

# Instructions for coding agents

Read this file first, then [ROADMAP.md](ROADMAP.md). These rules hold for every
agent and every harness (pi, Claude Code, Codex, thread-phase workflows).

## What matters

Hephaestus has to work for a person using it: `heph` builds, checks and renders
build123d parts, and `heph serve --web` gives them a browser workspace with an
agent. A change is valuable to the extent that it moves a [ROADMAP.md](ROADMAP.md)
item toward something the user can observe. Evidence supports that goal. It is
not the goal.

## Definition of done

A change is done when all of these hold:

1. It is committed on a branch in this repository and has a PR against `main`.
2. CI is green, or each failure is explained and shown to be unrelated.
3. The roadmap item's acceptance criterion is met, stated as something the user
   can do (for example, "a fresh `heph init` project can attach a provider and
   build a part from chat").

"A reviewer accepted it" is not one of the conditions.

## Working rules

- **Work in git, in this repository.** Use a branch per change and commit after
  every step that works. Do not copy the tree into scratch directories to work on
  "candidates". Work that is not in git does not exist.
- **Keep changes small.** A PR should be reviewable in one sitting. If a change
  needs a design decision (replacing a runtime, removing a feature, changing a
  dependency's major version), stop and ask before you write the code.
- **Run things.** Typecheck, test, and launch the app. Static reasoning about
  code that has never run is not verification.
- **Review budget: at most two review rounds per change.** Classify findings as
  *blocking* (incorrect, unsafe, or breaks the acceptance criterion) or
  *follow-up*. Fix the blocking ones. Write the follow-ups down in the PR and
  move on. Do not give a reviewer the previous rejection; give it the diff and
  the acceptance criterion.
- **Constraints expire.** A restriction added after an incident (do not run X,
  do not touch Y) applies to that incident's fix only, unless the user makes it
  permanent.
- **Check direction, not just steps.** Every few steps, say in one line which
  roadmap item the recent work advanced. If you cannot, stop and ask.
- **Resuming is not an incident.** After a sleep, disconnect, or rate limit,
  continue from the last commit.
- **Ask the user about direction.** Do not ask "may I make the next small fix?".

## Commands

The setup is `./scripts/bootstrap.sh` (see [CONTRIBUTING.md](CONTRIBUTING.md)).
CI pins Python 3.13, Node 22.19.0 and pnpm 10.34.5. Run pnpm from inside `web/`
or `agent/`.

| What | Command |
|---|---|
| Python types | `uv run pyright` |
| Python tests (pick the area) | `uv run pytest core/tests -q`, `uv run pytest tests/agent_runtime -q`, … |
| Agent sidecar | `cd agent && pnpm typecheck && pnpm test && pnpm lint` |
| Web client | `cd web && pnpm typecheck && pnpm test && pnpm lint` |
| End-to-end (Gate G4) | `cd web && pnpm build && pnpm test:e2e` |
| Docs and headers | `uv run python scripts/docs_check.py`, `uv run python scripts/license_headers.py --check` |
| Run the app | `heph init DIR && heph serve --web --project DIR` |

## Reference, not instructions

[mission_plan.md](mission_plan.md), [verification.md](verification.md) and
[repo_conventions.md](repo_conventions.md) record how the project was staged and
gated. Use them for background and for the clean-room boundary in
[CONTRIBUTING.md](CONTRIBUTING.md). They do not override this file or the roadmap.
