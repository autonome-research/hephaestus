// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";
import { expect, type Page, type Route, type WebSocketRoute } from "@playwright/test";
import type { CancelDocument, CreatedSessionDocument, ExecutionSnapshot, HistoryUserPrompt, SessionModelState } from "../../src/api/sessions";
import { models, modelState } from "../../test/fixtures/models";

export const SID = "synthetic-session";
export const OTHER = "synthetic-other";
export const RUN = "synthetic-current-run";
export const OLD = "synthetic-older-run";
export function execution(run: string | null = null, state?: string): ExecutionSnapshot {
  return { epoch: "synthetic-epoch", version: 1, run_id: run,
    active_run_id: state ? null : run, admission_available: run === null || state !== undefined,
    terminal: state && run ? { run_id: run, terminal_id: `terminal-${run}`, state, payload: { reason: "fixture outcome" } } : null };
}
const fixture = (name: string): unknown => JSON.parse(readFileSync(`test/fixtures/${name}.json`, "utf8"));
export async function setup(page: Page, initial = execution()) {
  const faults: string[] = [];
  page.on("pageerror", error => faults.push(error.message));
  let version = 0;
  const control = {
    execution: initial, sessionsFail: false, stale: false,
    model: { ...modelState } as SessionModelState, modelReads: 0, holdModel: false,
    created: null as CreatedSessionDocument | null,
    pendingModel: null as Route | null,
    async releaseModel() {
      await expect.poll(() => control.pendingModel !== null).toBe(true);
      const next = models.providers.flatMap(p => p.models).find(m => m.provider_id === control.model.pending_selection?.provider_id
        && m.model_id === control.model.pending_selection.model_id);
      if (next?.input == null || !next.available) throw new Error("Invalid synthetic model selection");
      control.model = { ...control.model, current: { provider_id: next.provider_id, model_id: next.model_id, name: next.name, input: next.input },
        selected: { provider_id: next.provider_id, model_id: next.model_id },
        pending_selection: null, state: "ready", reason: null, revision: { ...control.model.revision, version: control.model.revision.version + 1 } };
      const route = control.pendingModel!; control.pendingModel = null;
      await route.fulfill({ json: { status: "ok", session_id: SID, model_state: control.model,
        execution: { ...control.execution, version: ++version } } });
    },
    prompts: [{ turn: 0, seq: 0, run_id: OLD, text: "Recorded fixture request", outcome: { state: "completed" } }] as HistoryUserPrompt[],
    events: [
      { run_id: SID, seq: 0, turn: 0, kind: "text_delta", payload: { text: "Recorded narration stays visible." } },
      { run_id: SID, seq: 1, turn: 0, kind: "tool_call", tool_call_id: "recorded-call", payload: { name: "inspect_part", arguments: { name: "bracket" } } },
      { run_id: SID, seq: 2, turn: 0, kind: "tool_result", tool_call_id: "recorded-call", payload: { toolName: "inspect_part", text: '{"status":"ok","fixture_payload":"recorded result"}', isError: false } },
    ],
    mutations: [] as { path: string; body: unknown }[],
    pending: null as Route | null, sockets: [] as WebSocketRoute[],
    tailReads: 0, sessionReads: 0, faults,
    async frame(kind: string, payload: unknown, seq: number, run = RUN, toolCallId?: string) {
      await expect.poll(() => control.sockets.length).toBeGreaterThan(0);
      control.sockets.at(-1)!.send(JSON.stringify({ session_id: SID, run_id: run, seq, kind, payload,
        ...(toolCallId ? { tool_call_id: toolCallId } : {}) }));
    },
    async release(status = 200, body: unknown = { status: "ok", run_id: RUN, run_status: "completed", terminal: { state: "completed" } }) {
      await expect.poll(() => control.pending !== null).toBe(true);
      const pending = control.pending!;
      control.pending = null;
      await pending.fulfill({ status, json: body });
    },
  };
  await page.routeWebSocket("**/api/v1/events", socket => {
    control.sockets.push(socket);
    socket.onMessage(() => undefined);
  });
  // No request can reach a real service, even if a new component starts making writes.
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/v1", "");
    if (request.method() !== "GET") {
      control.mutations.push({ path, body: request.postDataJSON() as unknown });
      if (path === "/context/preview") {
        await route.fulfill({ json: { status: "ok", block: "Synthetic advisory context preview", truncated: false, sources: [] } }); return;
      }
      if (path === "/sessions") {
        const body = request.postDataJSON() as { profile: "orchestrator" | "part"; part?: string; model: { provider_id: string; model_id: string } };
        const choice = models.providers.flatMap(p => p.models).find(m => m.provider_id === body.model.provider_id && m.model_id === body.model.model_id);
        if (choice?.input == null || !choice.available) throw new Error("Invalid synthetic creation choice");
        control.created = { status: "ok", session_id: "synthetic-created", profile: body.profile, part: body.part ?? null, resumed: false,
          model_state: { ...modelState, current: { provider_id: choice.provider_id, model_id: choice.model_id, name: choice.name, input: choice.input }, selected: body.model }, execution: execution() };
        await route.fulfill({ json: control.created }); return;
      }
      if (path.endsWith("/model") && request.method() === "PUT") {
        const body = request.postDataJSON() as { model: { provider_id: string; model_id: string }; expected_model_revision: { epoch: string; version: number } };
        const reason = control.execution.active_run_id !== null ? "run_in_flight"
          : control.model.state === "changing" ? "model_change_in_progress"
          : JSON.stringify(body.expected_model_revision) !== JSON.stringify(control.model.revision) ? "model_changed" : null;
        if (reason !== null) {
          await route.fulfill({ status: 409, json: { status: "error", reason, message: reason, session_id: SID,
            model_state: control.model, execution: { ...control.execution, version: ++version } } }); return;
        }
        control.model = { ...control.model, state: "changing", pending_selection: body.model,
          revision: { ...control.model.revision, version: control.model.revision.version + 1 } };
        control.pendingModel = route;
        if (!control.holdModel) await control.releaseModel();
        return;
      }
      if (path.endsWith("/prompt")) {
        const body = request.postDataJSON() as { expected_model_revision?: { epoch: string; version: number } };
        const current = path.includes(SID) ? control.model : modelState;
        const reason = body.expected_model_revision === undefined ? "model_revision_required"
          : current.state === "changing" ? "model_change_in_progress"
          : body.expected_model_revision.epoch !== current.revision.epoch || body.expected_model_revision.version !== current.revision.version ? "model_changed" : null;
        if (reason !== null) {
          await route.fulfill({ status: reason === "model_revision_required" ? 428 : 409,
            json: { status: "error", reason, message: reason, session_id: SID, model_state: current,
              execution: { ...control.execution, version: ++version, admission_available: current.state === "ready" && control.execution.admission_available } } }); return;
        }
        control.pending = route; return;
      }
      if (path.endsWith("/cancel")) {
        // Required fields match the shipped Stop receipt, not the old invented
        // questions_cancelled spelling; keep the model script/budget untouched.
        await route.fulfill({ json: { status: "ok", run_id: path.split("/")[2]!, session_id: SID,
          abandoned_questions: 0 } satisfies CancelDocument }); return;
      }
      await route.fulfill({ status: 409, json: { status: "error", reason: "fixture_unexpected_mutation", message: "Unexpected synthetic mutation" } }); return;
    }
    if (path === "/providers/models") { await route.fulfill({ json: models }); return; }
    if (path.endsWith("/model")) {
      control.modelReads++;
      if (control.sessionsFail) { await route.fulfill({ status: 503, json: { status: "error", reason: "agent_unavailable", message: "Synthetic read failure" } }); return; }
      const sid = path.split("/")[2];
      const model = sid === SID ? control.model : control.created !== null && sid === control.created.session_id ? control.created.model_state : modelState;
      const snapshot = sid === SID ? control.execution : execution();
      await route.fulfill({ json: { status: "ok", session_id: sid, model_state: model,
        execution: { ...snapshot, version: control.stale ? 0 : ++version,
          admission_available: snapshot.admission_available && model.state === "ready" } } }); return;
    }
    if (path === "/sessions") {
      control.sessionReads++;
      if (control.sessionsFail) { await route.fulfill({ status: 503, json: { status: "error", reason: "agent_unavailable", message: "Synthetic read failure" } }); return; }
      const rows = [SID, OTHER, ...(control.created ? [control.created.session_id] : [])].map(session_id => ({ session_id,
        profile: session_id === control.created?.session_id ? control.created.profile : "orchestrator",
        part: session_id === control.created?.session_id ? control.created.part : null,
        parent_session_id: null, thread_state: "unlinked", readable: true, unreadable_reason: null,
        execution: session_id === SID ? { ...control.execution, version: control.stale ? 0 : ++version } : { ...execution(), version: ++version } }));
      await route.fulfill({ json: { status: "ok", sessions: rows,
        profiles: [{ profile: "orchestrator", can_delegate: true, part_scoped: false, requires_part: false }] } }); return;
    }
    if (path.endsWith("/history")) {
      if (control.created !== null && path.split("/")[2] === control.created.session_id) {
        await route.fulfill({ json: { status: "ok", session_id: control.created.session_id,
          events: [], user_prompts: [], cursor: null, done: true, end_cursor: "new-tail" } }); return;
      }
      const tail = url.searchParams.has("after");
      if (tail) control.tailReads++;
      await route.fulfill({ json: { status: "ok", session_id: SID, events: tail ? [] : control.events,
        user_prompts: control.prompts, cursor: null, done: true, end_cursor: "opaque-fixture-tail" } }); return;
    }
    if (path.endsWith("/thread")) {
      await route.fulfill({ json: { status: "ok", session_id: path.split("/")[2], parent_session_id: null, thread_state: "unlinked", nodes: [] } }); return;
    }
    if (path === "/project") { await route.fulfill({ json: fixture("project") }); return; }
    if (path === "/parts") { await route.fulfill({ json: fixture("parts") }); return; }
    if (path === "/providers") { await route.fulfill({ json: { status: "ok", providers: [], config_path: "/synthetic/providers.json", config_exists: true, config_malformed: false, file_mode: "0600", file_mode_private: true, credential_allowlist: [], auth_source: null, auth_source_linked: false, egress_acknowledged: [], adopted_sources: [], credential_sources: [], attach: { state: "attached", cause: null } } }); return; }
    // Explicit named absence for unrelated inspector reads, not invented CAD data.
    await route.fulfill({ status: 404, json: { status: "error", reason: "not_found", message: "Not part of this synthetic fixture" } });
  });
  await page.goto(`/#t=synthetic-local-only`);
  await page.waitForFunction(() => document.querySelector("[data-pin-mode]") !== null);
  await page.evaluate(sid => { location.hash = `#/p/bracket?s=${sid}`; }, SID);
  // C25 (2026-09-20): the Stream is always mounted, so there is no collapsed
  // strip to click through before the composer exists.
  await expect(page.locator("[data-composer-input]")).toBeVisible();
  return control;
}
export const input = (page: Page) => page.locator("[data-composer-input]");
export const send = (page: Page) => page.locator("[data-composer-send]");
export const stop = (page: Page) => page.locator("[data-composer-cancel]");
export const status = (page: Page) => page.locator("[data-current-turn]");

/*
 * The composer's model control is ICON-ONLY (2026-09-20). Every per-message
 * setting moved inside the message box, and the sentence the button used to
 * print — "Model for this conversation. Current model: <id> · <capability>.
 * Effort: <level>" — is now its accessible name, not its text. The creation
 * dialog's copy of the control still spells the identity out, because there
 * the choice IS the subject of the surface rather than a setting on it.
 *
 * Cases that assert the identity SURVIVES something — a remount, a dialog
 * round-trip, a capacity change — read it from here, so the clause keeps
 * addressing the identity and not the typography that happened to carry it.
 */
export const modelName = (page: Page) =>
  // The button has no `aria-label`: its accessible name is its content, the
  // visible model name plus the screen-reader sentence after it.
  page.locator("[data-model-button]").textContent();
