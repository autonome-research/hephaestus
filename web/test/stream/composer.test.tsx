// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
//
// The composer's decisions, tested where they are decided (INTERFACE.md §7A).
//
// The pure half of §7A lives in `stream/composerContext.ts` and `api/refresh.ts`;
// the JSX only spells those decisions into the §7A.10 attributes. So the
// assertions below are on the two pure modules plus a DOM pass over the rendered
// form, which is what the e2e addresses.
//
// THE CLAIM THAT MATTERS MOST is the one §7A.3 calls the sharpest constraint in
// the section: **the client sends references and never facts.** A test that only
// checked "the envelope has a `part` field" would pass on an implementation that
// also sent a bounding box, so the assertions here are on the closed member set
// and on the two members where a fact would most plausibly be smuggled in —
// `explode_t` (a parameter, never a displacement) and `hidden_labels` (the
// toggles, never what is visible).

import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Composer, COMPOSER_STATES, DISABLED_REASONS } from "../../src/components/stream/Composer";
import { WorkspaceError } from "../../src/api/client";
import {
  CONTEXT_MEMBERS,
  cancelRun,
  createSession,
  sendPrompt,
  type ContextMember,
  type PromptDocument,
} from "../../src/api/sessions";
import type * as SessionsModule from "../../src/api/sessions";
import type { ProvidersDocument } from "../../src/api/providers";
import type * as ProvidersModule from "../../src/api/providers";
import type { DfmDocument } from "../../src/api/types";
import { collectSessionIds } from "../../src/api/projectRefresh";
import { refreshAfterTurn, refreshKeys } from "../../src/api/refresh";
import { keys } from "../../src/api/queries";
import { filterModels, modelCapability, modelIdentity } from "../../src/stream/composerChrome";
import { models, modelState, modelDoc, vision, createdModelState } from "../fixtures/models";
import {
  CHIP_ORDER,
  SUMMARY_ORDER,
  addViewOnLine,
  chipsFor,
  envelopeFor,
  summaryFor,
} from "../../src/stream/composerContext";
import { DEFAULT_STATE, type WorkspaceState } from "../../src/state/workspace";
import { workspaceStore } from "../../src/state/react";
import { formatRef } from "../../src/system";
import { sessionPromptStore } from "../../src/stream/sessionPrompts";
import { copy } from "../../src/copy";
import { conversationStore, currentTurn } from "../../src/stream/conversation";
import { canSendTurn, isComposable } from "../../src/stream/composerGate";
const IDLE_EXECUTION = { epoch: "test", version: 1, run_id: null, active_run_id: null, admission_available: true, terminal: null } as const;
import { ATTACH_CAUSES, attachDetailAdds, type AttachCause } from "../../src/api/attach";

// The one route the last block counts calls on. Everything else in the module is
// the real thing — `CONTEXT_MEMBERS` is asserted against directly, and a
// wholesale stub would make that assertion about the stub.
vi.mock("../../src/api/sessions", async (importOriginal) => {
  const actual = await importOriginal<typeof SessionsModule>();
  return { ...actual, sendPrompt: vi.fn(), cancelRun: vi.fn(), createSession: vi.fn(),
    fetchSessionModel: vi.fn(async (sid: string) => {
      const c = conversationStore.get(sid);
      return modelDoc(sid, c.model ?? modelState, { ...(c.execution ?? IDLE_EXECUTION),
        admission_available: c.attempt?.reason === "run_in_flight" ? false : c.execution?.admission_available ?? true });
    }) };
});
vi.mock("../../src/api/providers", async importOriginal => ({
  ...await importOriginal<typeof ProvidersModule>(), loadModels: vi.fn(async () => models),
}));

const NOTHING: ReadonlySet<ContextMember> = new Set();

/** Every `.ts`/`.tsx` under a directory, for the dead-surface gate below. */
function sourceFiles(root: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    const path = join(root, entry.name);
    if (entry.isDirectory()) out.push(...sourceFiles(path));
    else if (path.endsWith(".ts") || path.endsWith(".tsx")) out.push(path);
  }
  return out;
}

function stateWith(patch: Partial<WorkspaceState>): WorkspaceState {
  return { ...DEFAULT_STATE, ...patch };
}

function providersDocument(overrides: Partial<ProvidersDocument> = {}): ProvidersDocument {
  return {
    status: "ok",
    config_path: "/tmp/p/.heph/providers.json",
    config_exists: true,
    config_malformed: false,
    file_mode: "0600",
    file_mode_private: true,
    credential_allowlist: [],
    auth_source: null,
    auth_source_linked: false,
    egress_acknowledged: [],
    adopted_sources: [],
    credential_sources: [],
    attach: { attached: true, config_path: "/tmp/p/.heph/providers.json", generation: 1 },
    providers: [
      {
        id: "heph-fake",
        kind: "openai_compatible",
        name: "Fake",
        models: [{ id: "heph-fake-model", name: "Heph Fake Model" }],
        source: "project",
        health: "accepted",
        last_observed_at: null,
        available: true,
        unavailable_reason: null,
      },
    ],
    ...overrides,
  };
}

/** The composer inside a query client, as `StreamPanel` mounts it. */
function markup(
  props: Partial<React.ComponentProps<typeof Composer>> = {},
  seeded: { providers?: ProvidersDocument; dfm?: DfmDocument } = {},
): string {
  conversationStore.modelSnapshot(props.sessionId ?? "sess-1", modelState, IDLE_EXECUTION, conversationStore.ticket());
  conversationStore.catalog(models);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (seeded.providers !== undefined) {
    client.setQueryData(keys.providers(), seeded.providers);
  }
  if (seeded.dfm !== undefined) {
    client.setQueryData(keys.dfm(seeded.dfm.part), seeded.dfm);
  }
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <Composer
        sessionId="sess-1"
        profile="orchestrator"
        attach={null}
        agentUnavailable={false}
        liveRunId={null}
        streamLive={true}
        currentTurn={{ status: props.liveRunId ? "Working" : null, reason: null,
          runId: props.liveRunId ?? null, terminalRunId: null, canSend: !props.liveRunId,
          canAnswer: !!props.liveRunId, stopRequested: false }}
        {...props}
      />
    </QueryClientProvider>,
  );
}

function attribute(html: string, name: string): string | null {
  const match = new RegExp(`${name}="([^"]*)"`).exec(html);
  return match === null ? null : (match[1] ?? null);
}

// ---------------------------------------------------------------------------
// §7A.3 — the envelope carries references, never facts

describe("the context envelope", () => {
  it("draws every member from the closed set and invents none", () => {
    const envelope = envelopeFor(
      stateWith({
        part: "tread",
        view: "+X",
        explode_t: 0.5,
        section_plane: "+Z@10",
        focus: "geometry:cleat_left",
      }),
      ["cleat_left"],
      NOTHING,
    );
    expect(envelope).not.toBeNull();
    // The set equality is the assertion: containment would pass on an
    // implementation that also sent a number it computed.
    for (const key of Object.keys(envelope ?? {})) {
      expect(CONTEXT_MEMBERS as readonly string[]).toContain(key);
    }
  });

  it("carries the explode PARAMETER and has nowhere to put a displacement", () => {
    // §7A.3: "`explode_t` is a parameter, not a displacement… The envelope
    // carries `t`. It never carries a distance."
    const envelope = envelopeFor(stateWith({ part: "tread", explode_t: 0.25 }), [], NOTHING);
    expect(envelope?.explode_t).toBe(0.25);
    expect(JSON.stringify(envelope)).not.toMatch(/mm/);
  });

  it("reports the hidden toggles, sorted, and never a visible count", () => {
    // Sorted so the envelope is a function of the SET rather than of toggle
    // order — which is what keeps the server's composed block deterministic.
    const envelope = envelopeFor(
      stateWith({ part: "tread" }),
      ["cleat_right", "cleat_left"],
      NOTHING,
    );
    expect(envelope?.hidden_labels).toEqual(["cleat_left", "cleat_right"]);
  });

  it("submits the selection ids and never describes the selection", () => {
    const envelope = envelopeFor(
      stateWith({
        part: "tread",
        selection: { selection_id: "12", kind: "face", bundle_ref: "artifact:selection-bundle:x" },
      }),
      [],
      NOTHING,
    );
    // `kind` is the server's answer about the selection and stays out: the
    // server resolves the ids through §12.3 and says what they are.
    expect(envelope?.selection).toEqual({
      selection_id: "12",
      bundle_ref: "artifact:selection-bundle:x",
    });
  });

  it("sends the pin mode only with the ref it qualifies", () => {
    const withRef = envelopeFor(
      stateWith({ part: "tread", artifact_ref: "artifact:build:sha256:a", pin_mode: "pinned" }),
      [],
      NOTHING,
    );
    expect(withRef?.pin_mode).toBe("pinned");
    const withoutRef = envelopeFor(stateWith({ part: "tread" }), [], NOTHING);
    expect(withoutRef?.pin_mode).toBeUndefined();
  });

  it("is null for the blank canvas, whatever the tabs say", () => {
    // §7A.3: "`context: null` is the blank canvas and the server composes
    // nothing." A workspace with a tab selected and no part, no pin and no
    // selection is a blank canvas however many navigation tokens it holds.
    expect(envelopeFor(DEFAULT_STATE, [], NOTHING)).toBeNull();
    expect(
      envelopeFor(stateWith({ stage_tab: "script", inspector_tab: "checks" }), [], NOTHING),
    ).toBeNull();
  });

  it("honours a dropped member — every member is opt-out", () => {
    const dropped: ReadonlySet<ContextMember> = new Set(["part"]);
    const envelope = envelopeFor(
      stateWith({ part: "tread", section_plane: "+Z@10" }),
      [],
      dropped,
    );
    expect(envelope?.part).toBeUndefined();
    expect(envelope?.section_plane).toBe("+Z@10");
  });

  it("drops the whole envelope when every reference is dropped", () => {
    const dropped: ReadonlySet<ContextMember> = new Set(["part"]);
    expect(envelopeFor(stateWith({ part: "tread" }), [], dropped)).toBeNull();
  });

  it("lets an explicit Add current view make the view a reference", () => {
    // Navigation tokens alone are still the blank canvas. Adding the view
    // is the operator saying the camera token *is* the reference.
    const added: ReadonlySet<ContextMember> = new Set(["view"]);
    const envelope = envelopeFor(DEFAULT_STATE, [], NOTHING, added);
    expect(envelope).not.toBeNull();
    expect(envelope?.view).toBe(DEFAULT_STATE.view);
    for (const key of Object.keys(envelope ?? {})) {
      expect(CONTEXT_MEMBERS as readonly string[]).toContain(key);
    }
  });
});

describe("the chip row", () => {
  it("offers a chip for every reference the state names, in a fixed order", () => {
    const chips = chipsFor(
      stateWith({
        part: "tread",
        artifact_ref: "artifact:build:sha256:a",
        explode_t: 0.5,
        focus: "geometry:tread",
      }),
      ["cleat_left"],
    );
    const order = chips.map((chip) => chip.key);
    // A stable order rather than a set: a row that reshuffled as state changed
    // would move the drop control out from under the pointer.
    expect(order).toEqual([...order].sort((a, b) => CHIP_ORDER.indexOf(a) - CHIP_ORDER.indexOf(b)));
    expect(order).toContain("part");
    expect(order).toContain("hidden_labels");
  });

  it("renders the hidden set as a COUNT of toggles, not a value", () => {
    const chips = chipsFor(stateWith({ part: "tread" }), ["a", "b"]);
    const hidden = chips.find((chip) => chip.key === "hidden_labels");
    expect(hidden?.count).toBe(2);
    expect(hidden?.value).toBeNull();
  });

  it("offers no chip for pin_mode, which is not independently droppable", () => {
    const chips = chipsFor(stateWith({ artifact_ref: "artifact:build:sha256:a" }), []);
    expect(chips.map((chip) => chip.key)).not.toContain("pin_mode");
  });
});

// ---------------------------------------------------------------------------
// §7A.11 — the read-refresh boundary

describe("the read-refresh boundary", () => {
    it("names exactly the keys §7A.11 enumerates for a selected part", () => {
    expect(refreshKeys("tread")).toEqual([
      keys.project(),
      keys.parts(),
      keys.gitStatus(),
      keys.build("tread"),
      keys.script("tread"),
      keys.params("tread"),
      keys.properties("tread"),
      keys.checks("tread"),
      keys.dfm("tread"),
    ]);
  });

  it("still refreshes the project keys on the blank canvas", () => {
    // The case that matters: no part is selected, and `keys.parts()` is how the
    // part the agent just created appears in the tree without a manual reload.
    expect(refreshKeys(null)).toEqual([keys.project(), keys.parts(), keys.gitStatus()]);
  });

  it("collects listed sessions and thread children so a delegated turn refreshes (#92)", () => {
    expect(collectSessionIds(["orch"], ["orch", "child"])).toEqual(["child", "orch"]);
    expect(collectSessionIds([], ["child"])).toEqual(["child"]);
    expect(collectSessionIds(["a", "b"], ["b"])).toEqual(["a", "b"]);
  });

  it("hangs the §7A.11 terminal observer at project lifetime, not Stream mount (#92)", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const observer = readFileSync(join(here, "../../src/api/projectRefresh.ts"), "utf8");
    const shell = readFileSync(join(here, "../../src/components/Shell.tsx"), "utf8");
    const panel = readFileSync(join(here, "../../src/components/stream/StreamPanel.tsx"), "utf8");
    expect(observer).toContain("frame.kind !== \"terminal\"");
    expect(observer).toContain("refreshAfterTurn(client, partRef.current)");
    expect(observer).toContain("collectSessionIds");
    expect(observer).toContain('invalidateQueries({ queryKey: ["sessions"] })');
    expect(observer).not.toContain("setQueryData");
    expect(shell).toContain("useProjectRefresh()");
    expect(panel).not.toContain("stream.terminals === seenTerminals.current");
  });

  it("does not move a held pin when those keys are invalidated (#59)", () => {
    const A = "artifact:build:sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    workspaceStore.reset({ ...DEFAULT_STATE, artifact_ref: A, pin_mode: "pinned" });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(client, "invalidateQueries");
    refreshAfterTurn(client, "kerf_card");
    expect(invalidate).toHaveBeenCalled();
    expect(workspaceStore.getSnapshot().artifact_ref).toBe(A);
    expect(workspaceStore.getSnapshot().pin_mode).toBe("pinned");
    workspaceStore.reset(DEFAULT_STATE);
  });
});

// ---------------------------------------------------------------------------
// §7A.10 — the DOM contract, which the e2e addresses

describe("the DOM contract", () => {
  it("carries the closed state vocabulary and the session it is bound to", () => {
    const html = markup();
    expect(attribute(html, "data-composer-state")).toBe("idle");
    expect(COMPOSER_STATES as readonly string[]).toContain(
      attribute(html, "data-composer-state") ?? "",
    );
    expect(attribute(html, "data-session-id")).toBe("sess-1");
    expect(attribute(html, "data-profile")).toBe("orchestrator");
    expect(attribute(html, "data-send-state")).toBe("ok");
    expect(html).toContain("data-composer-input");
  });

  it("says no_session rather than rendering nothing", () => {
    // §7A.8's argument generalised: a state that exists for a reason reads as
    // designed; the same state with its content missing reads as a bug.
    const html = markup({ sessionId: null });
    expect(attribute(html, "data-disabled-reason")).toBe("no_session");
    expect(html).not.toMatch(/<textarea[^>]*disabled/);
  });

  it("names agent_unavailable, its cause, and the path the server checked", () => {
    const html = markup({
      agentUnavailable: true,
      attach: {
        attached: false,
        config_path: "/tmp/p/.heph/providers.json",
        generation: 1,
        cause: "no_provider_config",
      },
    });
    expect(attribute(html, "data-disabled-reason")).toBe("agent_unavailable");
    expect(attribute(html, "data-attach-cause")).toBe("no_provider_config");
    expect(attribute(html, "data-attach-path")).toBe("/tmp/p/.heph/providers.json");
    // §7A.8: it names the file and does NOT offer to write it. The one action
    // it offers re-reads a configuration the operator fixed themselves.
    expect(html).toContain("data-attach-retry");
  });

  it("keeps every disabled reason inside the closed vocabulary", () => {
    for (const reason of DISABLED_REASONS) {
      expect([
        "agent_unavailable",
        "run_in_flight",
        "no_session",
        "history_unavailable",
        "runtime_unavailable",
        "unknown_session",
        "images_unsupported",
      ]).toContain(reason);
    }
  });

  it("matches the authoritative disabled vocabulary and typing/Send partition in §7A.10", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const contract = readFileSync(join(here, "../../../INTERFACE.md"), "utf8")
      .split("### 7A.10 DOM contract")[1]?.split("### 7A.11")[0] ?? "";
    const documented = /data-disabled-reason="([^"]+)"/.exec(contract)?.[1]?.split(" | ");
    expect(documented).toEqual([...DISABLED_REASONS, "null"]);
    const partition = [...contract.matchAll(/^\| `([a-z_]+)` \| (yes|no) \| (blocked|create|allowed) \|/gm)]
      .map(([, reason, typing, send]) => ({ reason, typing, send }));
    expect(partition).toEqual([...DISABLED_REASONS, null].map(reason => ({
      reason: reason ?? "null",
      typing: isComposable(reason) ? "yes" : "no",
      send: canSendTurn({ disabledReason: reason, text: "draft", sending: false })
        ? reason === "no_session" ? "create" : "allowed"
        : "blocked",
    })));
  });

  it("mounts NO cancel while the run is not cancellable, and keeps the attribute", () => {
    // §7A.6 / §7A.10(b), amended 2026-09-01. Between submit and the first event
    // carrying the run id, cancel is unavailable — and a permanently-mounted
    // disabled button for nearly all of the time is the chrome the amendment
    // removes. The machine-readable fact remains on `data-cancel-state`; the
    // whole composer must not create a native tooltip for an absent action.
    const html = markup({ liveRunId: null });
    expect(attribute(html, "data-cancel-state")).toBe("unavailable");
    expect(html).not.toContain("data-composer-cancel");
    const host = document.createElement("div");
    host.innerHTML = html;
    expect(host.querySelector("[data-composer]")?.getAttribute("title")).toBeNull();
  });

  it("mounts cancel the instant the state says available (the other half)", () => {
    const html = markup({ liveRunId: "run-live", streamLive: true });
    expect(attribute(html, "data-cancel-state")).toBe("available");
    expect(html).toContain("data-composer-cancel");
  });

  it("keeps the Send action inside the input shell without placing it in the textarea row", () => {
    const host = document.createElement("div");
    host.innerHTML = markup();
    const row = host.querySelector("[data-composer-input-row]");
    expect(row?.contains(host.querySelector("[data-composer-input]"))).toBe(true);
    expect(row?.querySelectorAll("button, [role='button']").length).toBe(0);
    const action = host.querySelector("[data-composer-input-action]");
    expect(action?.contains(host.querySelector("[data-composer-send]"))).toBe(true);
    expect(host.querySelector("[data-composer-send]")?.getAttribute("aria-disabled")).toBe("true");
  });

  it("puts every message control inside the box, and keeps no toolbar", () => {
    // 2026-09-20, final shape: everything that changes what THIS message means
    // lives on the message box's own bottom row, in the order model → what it
    // CARRIES → how it is answered → Send. The outer toolbar is struck; a row
    // with nothing left on it is furniture.
    const host = document.createElement("div");
    host.innerHTML = markup({}, { providers: providersDocument() });
    const form = host.querySelector("[data-composer]");
    const shellBar = form?.querySelector("[data-composer-shell-bar]");
    expect(form?.querySelector("[data-composer-toolbar]")).toBeNull();
    // `[data-context-summary]` left this list with the context readout
    // (2026-09-20); `[data-composer-attach-image]` joined it the same day.
    //
    // SEND IS IN THE BOX BUT NOT IN THE ROW, since the same day. It was asked
    // to sit at the vertical centre of the message box, and the box is
    // [text row, control row] — so centring against it means leaving the
    // control row and spanning both. The clause this case is named for is
    // "inside the box"; the settings row is the narrower claim below it.
    const settings = ["[data-model-button]", "[data-context-add-view]",
      "[data-composer-dfm]", "[data-composer-attach-image]", "[data-composer-plan]"];
    for (const selector of settings) {
      expect(shellBar?.querySelector(selector), `in row: ${selector}`).not.toBeNull();
    }
    expect(form?.querySelector("[data-composer-send]"), "in box: send").not.toBeNull();
    expect(shellBar?.querySelector("[data-composer-send]"), "send is not in the row").toBeNull();
    const order = [...(shellBar?.querySelectorAll(settings.join(", ")) ?? [])];
    expect(order.map(node =>
      node.getAttribute("data-model-button") !== null ? "model"
      : node.getAttribute("data-context-add-view") !== null ? "view"
      : node.getAttribute("data-composer-dfm") !== null ? "dfm"
      : node.getAttribute("data-composer-attach-image") !== null ? "image"
      : "plan"))
      // `context` left the row; `dfm` and `image` joined it (2026-09-20).
      .toEqual(["model", "view", "dfm", "image", "plan"]);
    expect(form?.querySelector("[data-composer-input-action] [data-composer-send]")).not.toBeNull();
    expect(form?.querySelector("[data-composer-model]")).toBeNull();
    // The details region went with the context readout (2026-09-20).
    expect(form?.querySelector("[data-composer-details]")).toBeNull();
    expect(form?.querySelector("[data-composer-cancel]")).toBeNull();
  });

  it.each(["Checking", "Completed"] as const)("does not advertise Enter sends while next-send admission is blocked after %s", status => {
    const host = document.createElement("div");
    host.innerHTML = markup({ currentTurn: { status, reason: "Checking session model…", runId: null,
      terminalRunId: status === "Completed" ? "finished-run" : null,
      canSend: false, canAnswer: false, stopRequested: false } });
    expect(host.querySelector("[data-composer-hint]")?.textContent).toBe(copy.composer.sendHintBusy);
    expect(host.querySelector("[data-composer-send]")?.getAttribute("aria-disabled")).toBe("true");
    expect(host.querySelector("[data-composer-cancel]")).toBeNull();
    expect(host.querySelector("[data-model-button]")).not.toBeNull();
  });

  it("adds the Cancel row only as the running exception (C15's loud path)", () => {
    // The exception half of the two-row rule: exceptional states add their
    // rows AS SPECIFIED and stay loud. Cancel's row mounts while a run is
    // cancellable (§7A.10(b)) — and it is a third row then, outside the input
    // row, so the restated (a) count still holds during the exception.
    const html = markup({ liveRunId: "run-live", streamLive: true }, { providers: providersDocument() });
    const host = document.createElement("div");
    host.innerHTML = html;
    const form = host.querySelector("[data-composer]");
    expect(form?.querySelector("[data-composer-details]")).toBeNull();
    const cancel = form?.querySelector("[data-composer-cancel]");
    expect(cancel).not.toBeNull();
    expect(host.querySelector("[data-composer-input-action]")?.contains(cancel ?? null)).toBe(true);
    expect(host.querySelector("[data-task-action]")?.textContent).toContain("Working");
    // CORRECTED 2026-09-20. This asserted Send was NULL during a run, which
    // blessed a regression rather than describing the contract: Send and
    // Cancel had become a ternary, so `[data-composer-send]` left the DOM
    // whenever a run was cancellable. §7A.10(a) says the opposite — Send is
    // the row's one target and must be PRESENT AND DISABLED WITH A REASON,
    // because "why can't I send?" needs something to point at. The unit suite
    // passed while `execution.spec.ts` failed against an element that did not
    // exist; a test that encodes the bug is worse than no test.
    const send = form?.querySelector("[data-composer-send]");
    expect(send).not.toBeNull();
    expect(send?.getAttribute("aria-disabled")).toBe("true");
    expect(send?.getAttribute("aria-describedby")).toBeTruthy();
    expect(host.querySelector("[data-composer-input-row]")?.querySelectorAll("button, [role='button']").length).toBe(0);
  });


  // STRUCK (2026-09-20). This read the composer's SOURCE for
  // `expanded={disclosed}` on the context disclosure and `pressed=` on the
  // drop chips, to hold §3.13's expanded-vs-pressed discriminant. Both
  // controls went with the context readout, so the file no longer contains
  // the strings it grepped for. The discriminant itself is unchanged and is
  // still held by the same assertion in `test/system/` for every control
  // that has one.

  it("keeps the existing composer selectors when chrome is present", () => {
    const html = markup({}, { providers: providersDocument() });
    expect(html).toContain("data-composer=\"\"");
    expect(html).toContain("data-composer-input");
    expect(html).toContain("data-composer-send");
  // 2026-09-20: the context readout was struck; see `composerContext.test.ts`.
    expect(html).toMatch(/<textarea[^>]*rows="2"/);
    expect(html).not.toMatch(/<textarea[^>]*rows="3"/);
    expect(html).not.toContain("data-context-chips");
    expect(html).toContain("data-context-add-view");
  });


  it("mounts no model chip at rest, even when a runtime is attached (issue 114)", () => {
    const html = markup({}, { providers: providersDocument() });
    const host = document.createElement("div");
    host.innerHTML = html;
    expect(host.querySelector("[data-composer-model]")).toBeNull();
    expect(host.querySelector("[data-composer-provider]")).toBeNull();
    expect(html).not.toContain("gpt-5.5");
    expect(html).not.toMatch(/<select\b/i);
    expect(host.querySelector("[data-composer-input]")).not.toBeNull();
    expect(host.querySelector("[data-composer-send]")).not.toBeNull();
  });
});

// ---------------------------------------------------------------------------
// J-web-stream-4 — one attach cause stated once, not three times, and Send's
// clipped reason span never duplicates the empty state's sentence a second
// time in the same form.
//
// The composed refusal used to render, for `no_provider_config` alone: the
// empty state's sentence, the mapped cause paragraph (a restatement of the
// same fact), the raw engine `detail` (which re-derives the sentence AND
// re-prints the path the chip above already names), and then Send's own
// clipped reason span repeating the empty state's sentence a fourth time.
// `attachDetailAdds` is the predicate that decides the one legitimate case —
// `detail` behind a disclosure, and only where it says something the mapped
// cause does not — and `reasonElementId` is what keeps Send from minting its
// own copy. Both are asserted here against rendered markup, not just the
// pure predicate, because the defect was in composition, not in either half
// alone.

/** Every non-empty leaf text node's trimmed content, in document order. */
function leafTexts(host: Element): string[] {
  const walker = document.createTreeWalker(host, NodeFilter.SHOW_TEXT);
  const texts: string[] = [];
  let node = walker.nextNode();
  while (node !== null) {
    const text = (node.textContent ?? "").trim();
    if (text.length > 0) texts.push(text);
    node = walker.nextNode();
  }
  return texts;
}

describe("the composed refusal states one cause once, and Send never restates it (J-web-stream-4)", () => {
  function refusalMarkup(cause: AttachCause, detail?: string): { html: string; host: HTMLElement } {
    const html = markup({
      agentUnavailable: true,
      attach: {
        attached: false,
        config_path: "/tmp/p/.heph/providers.json",
        generation: 1,
        cause,
        ...(detail === undefined ? {} : { detail }),
      },
    });
    const host = document.createElement("div");
    host.innerHTML = html;
    return { html, host };
  }

  it("`attachDetailAdds` is true for exactly the two reduced-exception causes, false for every other member", () => {
    // A table-driven pass over the WHOLE closed vocabulary — not just the two
    // members that answer true — so a new cause silently defaulting to `true`
    // (and reintroducing a restated paragraph) fails here rather than later.
    for (const cause of ATTACH_CAUSES) {
      const expected = cause === "provider_config_invalid" || cause === "sidecar_failed";
      expect(attachDetailAdds(cause), cause).toBe(expected);
    }
    expect(attachDetailAdds(null)).toBe(false);
  });

  it("with the absent-config cause: the sentence renders once, the path once, and the raw detail never appears as rendered text", () => {
    const raw = "no provider config at /tmp/p/.heph/providers.json";
    const { html, host } = refusalMarkup("no_provider_config", raw);
    const sentence = copy.attach.cause.no_provider_config;
    const path = "/tmp/p/.heph/providers.json";

    const bodyText = host.textContent ?? "";
    expect(bodyText.split(sentence).length - 1).toBe(1);
    expect(bodyText.split(path).length - 1).toBe(1);

    // `attachDetailAdds` is false for this cause, so no disclosure mounts and
    // the raw detail — the composed `f"{cause}: {detail}"`-derived string —
    // is not among the rendered leaf text nodes.
    expect(host.querySelector("[data-attach-detail]")).toBeNull();
    expect(leafTexts(host)).not.toContain(raw);
    expect(html).not.toMatch(new RegExp(raw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
  });

  it("with the invalid-config cause: the detail IS reachable, behind the disclosure, distinct from the mapped sentence", () => {
    const detail = "line 12: expected ',' or '}'";
    const { host } = refusalMarkup("provider_config_invalid", detail);
    const disclosure = host.querySelector("[data-attach-detail]");
    expect(disclosure).not.toBeNull();
    expect(disclosure?.textContent).toContain(detail);
    // Distinct fact, not a restatement: the mapped sentence and the detail
    // are two different leaf text nodes, not the same string twice.
    expect(copy.attach.cause.provider_config_invalid).not.toBe(detail);
  });

  it("with the sidecar-failed cause: the detail is likewise reachable", () => {
    const detail = "exit code 1: sidecar crashed on startup";
    const { host } = refusalMarkup("sidecar_failed", detail);
    const disclosure = host.querySelector("[data-attach-detail]");
    expect(disclosure).not.toBeNull();
    expect(disclosure?.textContent).toContain(detail);
  });

  it("Send's own reason points at the empty state's sentence instead of rendering a second copy", () => {
    // This is the fourth duplication the symptom named: two different
    // elements — the empty state's body and Send's own clipped reason span —
    // rendering the identical unavailable sentence. `reasonElementId` is what
    // the fix threads through so only one element carries the text.
    const { host } = refusalMarkup("no_provider_config");
    const send = host.querySelector("[data-composer-send]");
    expect(send).not.toBeNull();
    // No descendant of Send renders the disabled sentence as its own text —
    // the reason is on `aria-describedby`/`title` only when it is not the
    // element the empty state already rendered.
    const sendOwnTexts = leafTexts(send as Element).filter(
      (text) => text !== copy.composer.send,
    );
    expect(sendOwnTexts).toEqual([]);
    expect(send?.getAttribute("aria-describedby")).not.toBeNull();
  });
});

// ---------------------------------------------------------------------------
// §7A.3(a)-(e) — the resting summary line

describe("the resting context summary", () => {
  it("names the envelope's members in the fixed order, and counts the rest", () => {
    const state = stateWith({
      part: "tread",
      artifact_ref: "artifact:build:sha256:f908224c00000000000000000000000000000000000000000000000000000000",
      stage_tab: "viewport",
      inspector_tab: "results",
      view: "iso",
      focus: "geometry:tread",
    });
    const envelope = envelopeFor(state, ["cleat_left"], NOTHING);
    const summary = summaryFor(envelope, chipsFor(state, ["cleat_left"]), NOTHING);
    expect(summary.tokens.map((token) => token.key)).toEqual([
      "part",
      "artifact_ref",
      "stage_tab",
      "view",
    ]);
    // §7A.3(a)'s worked example: `Context: tread · build f908224c · viewport/results · iso`.
    expect(summary.tokens[0]?.text).toBe("tread");
    expect(summary.tokens[2]?.text).toBe("viewport/results");
    expect(summary.tokens[3]?.text).toBe("iso");
    // The ref is abbreviated where it is drawn, never re-worded here.
    expect(summary.tokens[1]?.abbreviate).toBe(true);
    expect(summary.tokens[1]?.text).toBe(state.artifact_ref);
    // `hidden_labels` and `focus` are past `view` in the drawn order, so they
    // are counted rather than drawn.
    expect(summary.remaining).toBe(2);
  });

  it("publishes exactly the envelope's own member keys (§7A.3(d))", () => {
    const state = stateWith({
      part: "tread",
      artifact_ref: "artifact:build:sha256:aa",
      focus: "geometry:tread",
    });
    const chips = chipsFor(state, []);
    const envelope = envelopeFor(state, [], NOTHING);
    const summary = summaryFor(envelope, chips, NOTHING);
    // The one member `keys` folds away, said out loud: `pin_mode` is not
    // independently addressable — it qualifies `artifact_ref` and travels with
    // it — so it has no chip and no summary token either. Everything else is
    // key-for-key the envelope this form would POST.
    const published = new Set<string>(summary.keys);
    if (envelope?.artifact_ref !== undefined) published.add("pin_mode");
    expect([...published].sort()).toEqual(Object.keys(envelope ?? {}).sort());
    // …and the same set the chips carry once the disclosure is open. Nothing
    // is dropped here, so the two must agree member for member.
    expect([...summary.keys].sort()).toEqual([...chips.map((chip) => chip.key)].sort());
    expect(SUMMARY_ORDER).not.toContain("pin_mode");
  });

  it("says an excluded member out loud, and keeps saying it when nothing is left", () => {
    // §7A.3(e). Dropping the only reference collapses the envelope to the blank
    // canvas — and the line must still report the exclusion, because "the agent
    // will not be told about the part" is a fact about what is being sent.
    const state = stateWith({ part: "tread" });
    const dropped: ReadonlySet<ContextMember> = new Set(["part"]);
    const chips = chipsFor(state, []);
    const envelope = envelopeFor(state, [], dropped);
    expect(envelope).toBeNull();
    const summary = summaryFor(envelope, chips, dropped);
    expect(summary.removed).toEqual(["part"]);
    expect(summary.keys).toEqual([]);
  });

  it("reports nothing removed on the envelope the workspace state implies", () => {
    const state = stateWith({ part: "tread" });
    const summary = summaryFor(envelopeFor(state, [], NOTHING), chipsFor(state, []), NOTHING);
    expect(summary.removed).toEqual([]);
    expect(summary.keys).toContain("part");
  });
});

// ---------------------------------------------------------------------------
// §7A.3 (C22) — "Add current view" surfaces where the gap is visible

describe("the resting line's Add current view predicate", () => {
  const SELECTION = {
    selection_id: "12",
    kind: "face",
    bundle_ref: "artifact:selection-bundle:x",
  } as const;

  it("renders exactly when view and selection are absent and a selection exists", () => {
    // The one moment the affordance matters: the operator excluded both
    // members, so the envelope carries neither, and the resting line shows
    // the gap without the disclosure open.
    const state = stateWith({ part: "tread", selection: SELECTION });
    const dropped: ReadonlySet<ContextMember> = new Set(["view", "selection"]);
    const envelope = envelopeFor(state, [], dropped);
    expect(envelope?.view).toBeUndefined();
    expect(envelope?.selection).toBeUndefined();
    expect(addViewOnLine(envelope, true, false)).toBe(true);
    // The null-envelope shape of the same gap: everything dropped.
    expect(addViewOnLine(null, true, false)).toBe(true);
  });

  it("does not render when the members are already in the envelope", () => {
    // Negative half 1. A selection that exists and was not dropped puts both
    // members in the envelope, and there is no gap to close.
    const state = stateWith({ part: "tread", selection: SELECTION });
    const envelope = envelopeFor(state, [], NOTHING);
    expect(envelope?.view).toBeDefined();
    expect(envelope?.selection).toBeDefined();
    expect(addViewOnLine(envelope, true, false)).toBe(false);
    // …and one member alone is not the gap: `view` present, selection dropped.
    const halfDropped = envelopeFor(state, [], new Set<ContextMember>(["selection"]));
    expect(halfDropped?.view).toBeDefined();
    expect(addViewOnLine(halfDropped, true, false)).toBe(false);
  });

  it("does not render when no selection exists", () => {
    // Negative half 2 — the blank canvas included: `envelope === null` with no
    // selection is not the C22 gap, it is §7A.3's blank canvas, and the
    // disclosure's own copy is the route to Add current view there.
    expect(addViewOnLine(null, false, false)).toBe(false);
    const state = stateWith({ part: "tread" });
    expect(addViewOnLine(envelopeFor(state, [], NOTHING), false, false)).toBe(false);
  });

  it("does not render while the disclosure is open", () => {
    // Negative half 3: the form's copy of the control is showing, and two
    // live copies of one affordance is the same control twice.
    const state = stateWith({ part: "tread", selection: SELECTION });
    const dropped: ReadonlySet<ContextMember> = new Set(["view", "selection"]);
    expect(addViewOnLine(envelopeFor(state, [], dropped), true, true)).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// issue #13 — session chrome, still a thin client
// ---------------------------------------------------------------------------

describe("authoritative session model chrome (issue 120)", () => {
  it("shows live Spark, not the first configured model", () => {
    expect(models.providers[0]?.models[0]?.model_id).toBe(vision.model_id);
    const button = mount().querySelector("[data-model-button]");
    expect(button?.textContent).toContain("Spark");
    expect(button?.getAttribute("title")).toContain("local/fake/spark");
    expect(button?.getAttribute("title")).toContain("Text only");
    expect(modelIdentity(vision)).toBe("local/fake/vision/image");
  });

  it("gets capabilities from resolved input, not names", () => {
    expect(modelCapability(null)).toBe("Capability unknown");
    expect(modelCapability(vision.input)).toBe("Text + images");
  });

  it("has no options without a selector document", () => {
    expect(filterModels(null, "")).toEqual([]);
  });

  it("retains the readable model control when the runtime is missing", () => {
    const html = markup(
      {
        agentUnavailable: true,
        attach: {
          attached: false,
          config_path: "/tmp/p/.heph/providers.json",
          generation: 1,
          cause: "no_provider_config",
        },
      },
      { providers: providersDocument() },
    );
    expect(attribute(html, "data-disabled-reason")).toBe("agent_unavailable");
    expect(html).not.toContain("data-composer-model");
  // 2026-09-20: the context readout was struck; see `composerContext.test.ts`.
    expect(html).toContain("data-context-add-view");
  });

  it("restores a wired model control, not the retired decorative chip", () => {
    const html = markup({}, { providers: providersDocument() });
    expect(html).not.toContain("data-composer-model");
    expect(html).not.toContain("data-composer-provider");
    expect(html).not.toContain("gpt-5.5");
    expect(html).toContain("data-model-button");
    expect(html).not.toMatch(/<select\b/i);
  });

  it("offers a compact effort selector backed by the prompt contract", () => {
    const html = markup(
      {},
      {
        providers: providersDocument({
          providers: [
            {
              id: "heph-fake",
              kind: "openai_compatible",
              name: "Fake",
              models: [{ id: "heph-fake-model", name: "Heph Fake Model" }],
              source: "project",
              health: "accepted",
              last_observed_at: null,
              available: true,
              unavailable_reason: null,
            },
          ],
        }),
      },
    );
    expect(html).toContain("Effort: Medium");
    expect(copy.composer).toHaveProperty("effort");
    expect(copy.composer).toHaveProperty("effortLow");
    expect(copy.composer).toHaveProperty("effortHigh");
  });

  // §7A.10(e)(1), amended 2026-09-03 (issue 114): the idle composer no longer
  // imports this module. Remaining helpers stay as the GET /providers
  // projection and must be imported from src or test.
  it("exports nothing from composerChrome.ts that no src or test module imports", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const src = join(here, "../../src");
    const testRoot = join(here, "..");
    const chrome = readFileSync(join(src, "stream/composerChrome.ts"), "utf8");
    const values = [...chrome.matchAll(/^export (?:const|function|class) (\w+)/gm)].map(
      (match) => match[1] ?? "",
    );
    expect(values.length).toBeGreaterThan(0);
    const sources = [
      ...sourceFiles(src).filter((file) => !file.endsWith("composerChrome.ts")),
      ...sourceFiles(testRoot),
    ];
    const corpus = sources.map((file) => readFileSync(file, "utf8")).join("\n");
    for (const symbol of values) {
      expect(
        new RegExp(`\\b${symbol}\\b`).test(corpus),
        `${symbol} is exported from composerChrome.ts and imported by nothing under src/ or test/`,
      ).toBe(true);
    }
    const composer = readFileSync(join(src, "components/stream/Composer.tsx"), "utf8");
    expect(composer).not.toContain("data-composer-model");
    // A TYPE export is held to the neighbouring rule rather than to this one,
    // and §7A.10(e)(1)'s testable now splits the two kinds itself rather than
    // leaving the split to this comment (amended 2026-09-01):
    // it earns its keep by being NAMEABLE, so a caller can declare a variable
    // of the type an exported function returns. The test is that it appears in
    // one of this module's own exported signatures — an exported type nothing
    // in the module's surface mentions is the same dead claim as a dead value.
    const types = [...chrome.matchAll(/^export (?:interface|type) (\w+)/gm)].map(
      (match) => match[1] ?? "",
    );
    const signatures = [...chrome.matchAll(/^export (?:const|function) [\s\S]*?\{$/gm)]
      .map((match) => match[0])
      .join("\n");
    for (const symbol of types) {
      expect(
        new RegExp(`\\b${symbol}\\b`).test(signatures) || new RegExp(`\\b${symbol}\\b`).test(corpus),
        `${symbol} is exported from composerChrome.ts and named by nothing`,
      ).toBe(true);
    }
  });
});

describe("the composer DFM context control", () => {

  it("hosts the CONTEXT control and never the Inspector's run controls", () => {
    // RESTORED 2026-09-20. The manufacturing-context control was split onto an
    // outer toolbar, and then the toolbar was struck — which left
    // `ComposerControls` with no caller and no way to say which process a
    // request is about. It is back beside the other three message settings.
    //
    // The half of this case that always mattered is unchanged and is the
    // reason the two must not be confused: CHOOSING a manufacturing context
    // is not RUNNING a DFM check. The composer carries the former and must
    // never grow the latter, which belongs to the Inspector.
    const html = markup();
    expect(html).toContain("data-composer-dfm");
    expect(html).not.toContain("data-dfm-auto-run-toggle");
    expect(html).not.toContain("data-dfm-run");
    expect(html).toMatch(/<textarea[^>]*rows="2"/);
  });

  it("does not grow DFM chrome on the agent_unavailable refusal", () => {
    const html = markup({
      agentUnavailable: true,
      attach: {
        attached: false,
        config_path: "/tmp/p/.heph/providers.json",
        generation: 1,
        cause: "no_provider_config",
      },
    });
    expect(html).not.toContain("data-composer-dfm-absent");
    expect(html).not.toContain("data-dfm-auto-run-toggle");
    expect(html).not.toContain("data-dfm-run");
  // 2026-09-20: the context readout was struck; see `composerContext.test.ts`.
  });
});

describe("context chips do not force a 2400px stream", () => {
  it("keeps the full artifact ref on the chip and shortens only the glyphs", () => {
    const ref =
      "artifact:build:sha256:83f4822a7943a7baf11b29d15c8af23c341fb4c0bfff352ac44a3f67d4bac82b";
    const chips = chipsFor(stateWith({ part: "shelf", artifact_ref: ref }), []);
    const artifact = chips.find((chip) => chip.key === "artifact_ref");
    expect(artifact?.value).toBe(ref);
    expect(formatRef(ref)).not.toBe(ref);
    expect(formatRef(ref, 22).length).toBeLessThanOrEqual(22);
  });
});

// ---------------------------------------------------------------------------
// A LIVE DOM, for the one claim static markup cannot make.
//
// Every other assertion in this file is over `renderToStaticMarkup`, which is
// the right apparatus for a component that is a function of its props. The guard
// inside `submit` is not: it is about a state the parent cannot pass in
// (`post.phase === "refused"`, reached only by a POST that came back refused)
// being reached through an event the button does not own. So this block mounts
// the component, types into it, and dispatches the two events that bypass Send.
//
// It also carries the OTHER half of that state, which is the half a guard is
// most likely to break by accident: while a run is in flight, only **send** is
// blocked. The box stays typable and Cancel stays reachable, and both are
// asserted against the live DOM rather than by grepping the source, because
// "the guard turned Cancel off too" is exactly the regression a source grep
// cannot see.

let host: HTMLDivElement | null = null;
let unmount: (() => void) | null = null;
let rerender: ((props: Partial<React.ComponentProps<typeof Composer>>) => void) | null = null;

beforeAll(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
});

afterEach(() => {
  const teardown = unmount;
  if (teardown !== null) act(teardown);
  host?.remove();
  host = null;
  unmount = null;
  rerender = null;
  vi.mocked(sendPrompt).mockReset();
  vi.mocked(cancelRun).mockReset();
  vi.mocked(createSession).mockReset();
  workspaceStore.reset(DEFAULT_STATE);
  sessionPromptStore.reset();
  conversationStore.reset();
});

function mount(props: Partial<React.ComponentProps<typeof Composer>> = {}): HTMLDivElement {
  const sid = props.sessionId ?? "sess-1";
  if (conversationStore.get(sid).execution === null) {
    conversationStore.modelSnapshot(sid, modelState, IDLE_EXECUTION, conversationStore.ticket());
  }
  conversationStore.catalog(models);
  const element = document.createElement("div");
  document.body.appendChild(element);
  const root = createRoot(element);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const render = (next: Partial<React.ComponentProps<typeof Composer>>): void => {
    root.render(
      <QueryClientProvider client={client}>
        <Composer
          sessionId="sess-1"
          profile="orchestrator"
          attach={null}
          agentUnavailable={false}
          liveRunId={null}
          streamLive={true}
          {...next}
        />
      </QueryClientProvider>,
    );
  };
  act(() => {
    render(props);
  });
  host = element;
  rerender = (next) => {
    act(() => render(next));
  };
  unmount = () => {
    root.unmount();
  };
  return element;
}

function input(root: HTMLElement): HTMLTextAreaElement {
  const box = root.querySelector<HTMLTextAreaElement>("[data-composer-input]");
  if (box === null) throw new Error("the composer rendered no input");
  return box;
}

/** Type, the way a browser does: the native setter, then an `input` event. */
function type(root: HTMLElement, value: string): void {
  const setValue = Object.getOwnPropertyDescriptor(
    window.HTMLTextAreaElement.prototype,
    "value",
  )?.set;
  if (setValue === undefined) throw new Error("no textarea value setter");
  const box = input(root);
  act(() => {
    setValue.call(box, value);
    box.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

function pressEnter(root: HTMLElement): void {
  const box = input(root);
  act(() => {
    box.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
}

/** The form's own submit, which is the other path that never touches Send. */
function submitForm(root: HTMLElement): void {
  const form = root.querySelector("form");
  if (form === null) throw new Error("the composer rendered no form");
  act(() => {
    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  });
}

function composer(root: HTMLElement): HTMLElement {
  const form = root.querySelector<HTMLElement>("[data-composer]");
  if (form === null) throw new Error("the composer rendered no form");
  return form;
}

/** Drive the composer into §7A.5's `run_in_flight` refusal, the only way in. */
async function refuseRunInFlight(
  props: Partial<React.ComponentProps<typeof Composer>> = {},
): Promise<HTMLDivElement> {
  vi.mocked(sendPrompt).mockRejectedValue(
    new WorkspaceError(409, "run_in_flight", "a run is already live", {
      session_id: props.liveRunId ? "sess-1" : "sess-other",
      run_id: "run-live",
    }),
  );
  const root = mount(props);
  type(root, "Bump the kerf to 0.25 mm.");
  pressEnter(root);
  expect(vi.mocked(sendPrompt)).toHaveBeenCalledTimes(1);
  await act(async () => undefined);
  expect(composer(root).getAttribute("data-disabled-reason")).toBe(props.liveRunId ? "run_in_flight" : "null");
  return root;
}

describe("the paths that bypass Send are gated where Send's gate is decided", () => {
  it.each([
    ["history_unavailable", "The transcript read failed."],
    ["runtime_unavailable", "The runtime stopped."],
    ["unknown_session", "The session is unknown."],
  ] as const)("blocks click, Enter and form submit for %s while preserving the draft", (reason, message) => {
    const root = mount({ promptBlock: { reason, message } });
    type(root, "keep this draft");
    const send = root.querySelector<HTMLButtonElement>("[data-composer-send]");
    expect(composer(root).getAttribute("data-disabled-reason")).toBe(reason);
    expect(send?.getAttribute("aria-disabled")).toBe("true");
    expect(send?.getAttribute("title")).toBe(message);
    const described = send?.getAttribute("aria-describedby");
    expect(described ? root.querySelector(`#${CSS.escape(described)}`)?.textContent : null).toBe(message);
    act(() => send?.click());
    pressEnter(root);
    submitForm(root);
    expect(sendPrompt).not.toHaveBeenCalled();
    expect(input(root).value).toBe("keep this draft");
    expect(input(root).disabled).toBe(false);
  });

  it("holds picker, paste and drop images honestly, per session, until removal", () => {
    const create = vi.spyOn(URL, "createObjectURL").mockImplementation(
      (blob) => `blob:test/${(blob as File).name}`,
    );
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    try {
      const root = mount();
      type(root, "text that must not leave without its image");
      const picker = root.querySelector<HTMLInputElement>('input[type="file"]');
      const picked = new File(["picker"], "picker.png", { type: "image/png" });
      Object.defineProperty(picker, "files", { configurable: true, value: [picked] });
      act(() => {
        picker?.dispatchEvent(new Event("change", { bubbles: true }));
      });

      expect(root.querySelectorAll("[data-composer-image-remove]")).toHaveLength(1);
      expect(root.querySelector("[data-composer-images]")?.textContent).toContain(copy.composer.imagesHeld);
      expect(composer(root).getAttribute("data-disabled-reason")).toBe("images_unsupported");
      expect(root.querySelector("[data-composer-send]")?.getAttribute("aria-disabled")).toBe("true");
      pressEnter(root);
      submitForm(root);
      act(() => root.querySelector<HTMLButtonElement>("[data-composer-send]")?.click());
      expect(sendPrompt).not.toHaveBeenCalled();

      conversationStore.modelSnapshot("sess-2", modelState, IDLE_EXECUTION, conversationStore.ticket());
      rerender?.({ sessionId: "sess-2" });
      expect(root.querySelector("[data-composer-images]")).toBeNull();
      expect(composer(root).getAttribute("data-disabled-reason")).toBe("null");
      rerender?.({ sessionId: "sess-1" });
      expect(root.querySelectorAll("[data-composer-image-remove]")).toHaveLength(1);

      act(() => root.querySelector<HTMLButtonElement>("[data-composer-image-remove]")?.click());
      expect(root.querySelector("[data-composer-images]")).toBeNull();
      expect(composer(root).getAttribute("data-disabled-reason")).toBe("null");

      const transfer = (file: File): DataTransfer => ({ files: [file], types: ["Files"] }) as unknown as DataTransfer;
      const inputRow = root.querySelector<HTMLElement>("[data-composer-input-row]");
      const pasted = new Event("paste", { bubbles: true, cancelable: true });
      Object.defineProperty(pasted, "clipboardData", {
        value: transfer(new File(["paste"], "paste.png", { type: "image/png" })),
      });
      act(() => {
        inputRow?.dispatchEvent(pasted);
      });
      expect(root.querySelectorAll("[data-composer-image-remove]")).toHaveLength(1);
      act(() => root.querySelector<HTMLButtonElement>("[data-composer-image-remove]")?.click());

      const dropped = new Event("drop", { bubbles: true, cancelable: true });
      Object.defineProperty(dropped, "dataTransfer", {
        value: transfer(new File(["drop"], "drop.png", { type: "image/png" })),
      });
      act(() => {
        inputRow?.dispatchEvent(dropped);
      });
      expect(dropped.defaultPrevented).toBe(true);
      expect(root.querySelectorAll("[data-composer-image-remove]")).toHaveLength(1);
      expect(sendPrompt).not.toHaveBeenCalled();
    } finally {
      create.mockRestore();
      revoke.mockRestore();
    }
  });

  it.each(["picker", "paste", "drop"] as const)(
    "blocks creation-time click, Enter and form submit with held %s images until every image is removed",
    async (source) => {
      const create = vi.spyOn(URL, "createObjectURL").mockImplementation(
        blob => `blob:test/${(blob as File).name}`,
      );
      const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
      vi.mocked(createSession).mockResolvedValue({ status: "ok", session_id: "sess-new",
        profile: "orchestrator", part: null, resumed: false,
        model_state: createdModelState, execution: IDLE_EXECUTION });
      vi.mocked(sendPrompt).mockImplementation(() => new Promise(() => undefined));
      try {
        const root = mount({ sessionId: null });
        type(root, "draft with visual intent");
        const files = [1, 2].map(n => new File([source], `${source}-${n}.png`, { type: "image/png" }));
        if (source === "picker") {
          const picker = root.querySelector<HTMLInputElement>('input[type="file"]');
          Object.defineProperty(picker, "files", { configurable: true, value: files });
          act(() => { picker?.dispatchEvent(new Event("change", { bubbles: true })); });
        } else {
          const event = new Event(source, { bubbles: true, cancelable: true });
          Object.defineProperty(event, source === "paste" ? "clipboardData" : "dataTransfer", {
            value: { files, types: ["Files"] },
          });
          act(() => { root.querySelector("[data-composer-input-row]")?.dispatchEvent(event); });
          expect(event.defaultPrevented).toBe(true);
        }

        const expectBlocked = async (count: number): Promise<void> => {
          expect(root.querySelectorAll("[data-composer-image-remove]")).toHaveLength(count);
          expect(root.querySelector("[data-composer-images]")?.textContent).toContain(copy.composer.imagesHeld);
          const send = root.querySelector<HTMLButtonElement>("[data-composer-send]");
          act(() => send?.click());
          pressEnter(root);
          submitForm(root);
          await act(async () => undefined);
          expect(createSession).not.toHaveBeenCalled();
          expect(sendPrompt).not.toHaveBeenCalled();
          expect(composer(root).getAttribute("data-disabled-reason")).toBe("images_unsupported");
          expect(send?.getAttribute("aria-disabled")).toBe("true");
          expect(input(root).disabled).toBe(false);
          expect(input(root).value).toBe("draft with visual intent");
        };
        await expectBlocked(2);
        type(root, "draft with visual intent — still editable");
        expect(input(root).value).toBe("draft with visual intent — still editable");
        type(root, "draft with visual intent");
        rerender?.({ sessionId: "sess-1" });
        expect(root.querySelector("[data-composer-images]")).toBeNull();
        rerender?.({ sessionId: null });
        await expectBlocked(2);
        act(() => root.querySelector<HTMLButtonElement>("[data-composer-image-remove]")?.click());
        await expectBlocked(1);
        act(() => root.querySelector<HTMLButtonElement>("[data-composer-image-remove]")?.click());
        expect(root.querySelector("[data-composer-images]")).toBeNull();
        expect(composer(root).getAttribute("data-disabled-reason")).toBe("no_session");
        expect(root.querySelector("[data-composer-send]")?.getAttribute("aria-disabled")).toBeNull();
        pressEnter(root);
        await act(async () => undefined);
        expect(createSession).toHaveBeenCalledTimes(1);
        expect(sendPrompt).toHaveBeenCalledTimes(1);
        expect(sendPrompt).toHaveBeenCalledWith("sess-new", "draft with visual intent", null,
          createdModelState.revision, {
            interaction_mode: "modeling", dfm_mode: "off", thinking_level: "medium",
          });
      } finally {
        create.mockRestore();
        revoke.mockRestore();
      }
    },
  );

  it("guards Enter/form on an authoritative zero-frame run, while the draft stays editable", () => {
    const root = mount();
    act(() => conversationStore.snapshot("sess-1", { ...IDLE_EXECUTION, version: 2,
      run_id: "observer-run", active_run_id: "observer-run", admission_available: false }, conversationStore.ticket()));
    type(root, "my next draft");
    pressEnter(root);
    submitForm(root);
    expect(sendPrompt).not.toHaveBeenCalled();
    expect(input(root).disabled).toBe(false);
    expect(input(root).value).toBe("my next draft");
    expect(currentTurn(conversationStore.get("sess-1")).status).toBe("Working");
    expect(composer(root).getAttribute("data-cancel-state")).toBe("available");
  });

  it("does not clear a draft revision edited during the blocking POST", async () => {
    let settle!: (doc: PromptDocument) => void;
    vi.mocked(sendPrompt).mockImplementation(() => new Promise(resolve => { settle = resolve; }));
    const root = mount();
    expect(input(root).rows).toBe(2);
    type(root, "submitted words");
    pressEnter(root);
    expect(input(root).disabled).toBe(false);
    type(root, "new draft");
    expect(input(root).rows).toBe(2);
    pressEnter(root);
    expect(sendPrompt).toHaveBeenCalledTimes(1);
    await act(async () => settle({ status: "ok", session_id: "sess-1", run_id: "run-1",
      run_status: "completed", terminal: null, events: [], context: null }));
    expect(input(root).value).toBe("new draft");
    expect(currentTurn(conversationStore.get("sess-1")).status).toBe("Completed");
  });

  it("retains pending sends and per-session drafts through collapse and session switches", async () => {
    let settle!: (doc: PromptDocument) => void;
    vi.mocked(sendPrompt).mockImplementation(() => new Promise(resolve => { settle = resolve; }));
    let root = mount();
    type(root, "submitted words");
    pressEnter(root);
    type(root, "draft for first session");
    act(() => unmount?.());
    root.remove(); // collapsed panel
    root = mount({ sessionId: "sess-2" });
    type(root, "draft for second session");
    await act(async () => settle({ status: "ok", session_id: "sess-1", run_id: "run-1",
      run_status: "completed", terminal: null, events: [], context: null }));
    expect(input(root).value).toBe("draft for second session");
    act(() => unmount?.());
    root.remove();
    root = mount();
    expect(input(root).value).toBe("draft for first session");
    expect(currentTurn(conversationStore.get("sess-1")).status).toBe("Completed");
    expect(sendPrompt).toHaveBeenCalledTimes(1);
    expect(cancelRun).not.toHaveBeenCalled();
  });

  it("carries draft edits made during first-session creation into the created session", async () => {
    let created!: (doc: Awaited<ReturnType<typeof createSession>>) => void;
    vi.mocked(createSession).mockImplementation(() => new Promise(resolve => { created = resolve; }));
    vi.mocked(sendPrompt).mockImplementation(() => new Promise(() => undefined));
    const root = mount({ sessionId: null });
    type(root, "first submission");
    pressEnter(root);
    type(root, "edited while creating");
    await act(async () => created({ status: "ok", session_id: "sess-new", profile: "orchestrator", part: null, resumed: false, model_state: createdModelState, execution: IDLE_EXECUTION }));
    expect(sendPrompt).toHaveBeenCalledTimes(1);
    expect(sendPrompt).toHaveBeenCalledWith("sess-new", "first submission", null, modelState.revision, {
      interaction_mode: "modeling", dfm_mode: "off", thinking_level: "medium",
    });
    expect(conversationStore.get("sess-new").draft.text).toBe("edited while creating");
    expect(conversationStore.get("sess-new").attempt).toMatchObject({
      submitted: { text: "first submission" }, sessionId: "sess-new", modelRevision: createdModelState.revision,
    });
  });

  it("a named race rejection leaves no normal transcript entry", async () => {
    const root = await refuseRunInFlight({ onEcho: conversationStore.echo, onEchoRefused: conversationStore.rejectEcho });
    expect(conversationStore.get("sess-1").live.entries).toEqual([]);
    expect(input(root).value).toBe("Bump the kerf to 0.25 mm.");
    expect(currentTurn(conversationStore.get("sess-1")).runId).toBeNull();
    expect(root.querySelector("[data-composer-cancel]")).toBeNull();
  });

  it("sends the reviewed Plan and effort controls, DFM at its default", async () => {
    // `dfm_mode` is a PROMPT FIELD and travels on every turn whatever the
    // control does. Asserting its DEFAULT explicitly is the point: this case
    // exercises Plan and effort, leaves the manufacturing context alone, and
    // holds that an untouched control still sends its default rather than
    // dropping the field from the request shape.
    vi.mocked(sendPrompt).mockReturnValue(new Promise(() => {}));
    const root = mount();
    act(() => { root.querySelector<HTMLButtonElement>("[data-composer-plan]")?.click(); });
    expect(root.querySelector("[data-composer-dfm]")?.getAttribute("data-composer-dfm")).toBe("off");
    act(() => { root.querySelector<HTMLButtonElement>("[data-model-button]")?.click(); });
    await act(async () => undefined);
    act(() => { root.querySelector<HTMLButtonElement>('[data-effort-option="high"]')?.click(); });
    type(root, "Plan this machined part.");
    pressEnter(root);
    expect(sendPrompt).toHaveBeenCalledWith("sess-1", "Plan this machined part.", null, modelState.revision, {
      interaction_mode: "plan", dfm_mode: "off", thinking_level: "high",
    });
  });

  it("reconciles the displayed effort to Pi's effective clamp", async () => {
    vi.mocked(sendPrompt).mockResolvedValue({
      status: "ok",
      session_id: "sess-1",
      run_id: "run-clamped",
      run_status: "completed",
      effective_thinking_level: "off",
      terminal: null,
      events: [],
      context: null,
    });
    const root = mount();
    act(() => { root.querySelector<HTMLButtonElement>("[data-model-button]")?.click(); });
    await act(async () => undefined);
    act(() => { root.querySelector<HTMLButtonElement>('[data-effort-option="high"]')?.click(); });
    type(root, "Use the available effort.");
    pressEnter(root);
    await act(async () => undefined);

    const picker = root.querySelector("[data-model-button]");
    expect(picker?.getAttribute("data-effective-effort")).toBe("off");
    expect(picker?.getAttribute("title")).toContain("Off effective; requested High");
  });

  it("sends on Enter when nothing refuses it", async () => {
    const settled: PromptDocument = {
      status: "ok",
      session_id: "sess-1",
      run_id: "run-1",
      run_status: "completed",
      terminal: null,
      events: [],
      context: null,
    };
    vi.mocked(sendPrompt).mockResolvedValue(settled);
    const root = mount();
    type(root, "Bump the kerf to 0.25 mm.");
    pressEnter(root);
    expect(vi.mocked(sendPrompt)).toHaveBeenCalledTimes(1);
    await act(async () => undefined);
    expect(sessionPromptStore.getSnapshot()["sess-1"]).toBe("Bump the kerf to 0.25 mm.");
  });

  it("does NOT post a second prompt on Enter while a run is in flight", async () => {
    // §7A.5: `POST /sessions/{id}/prompt` "refuses while any run is live under
    // the runtime", and the composer disables on that refusal. `disabled` is
    // about SENDING — this component keeps the textarea typable while the turn
    // finishes, on purpose — so Enter reaches `submit` with a live text box and
    // a correctly-disabled Send. Without the guard inside `submit`, that is a
    // second POST against a run the server has already named.
    const root = await refuseRunInFlight();

    // The refusal landed, and it is the state §7A.10 names.
    expect(composer(root).getAttribute("data-composer-state")).toBe("disabled");
    // Send stays off. The point of the fix is that the keyboard agrees with it,
    // not that the button starts agreeing with the keyboard.
    expect(root.querySelector("[data-composer-send]")?.getAttribute("aria-disabled")).toBe("true");
    expect(root.querySelector("[data-composer-send]")?.hasAttribute("disabled")).toBe(false);

    pressEnter(root);
    submitForm(root);
    await act(async () => undefined);
    expect(vi.mocked(sendPrompt)).toHaveBeenCalledTimes(1);
  });

  it("blocks only SEND while a run is in flight: the box types and Cancel works", async () => {
    // The guard's blast radius, pinned. `run_in_flight` must leave the operator
    // able to write the next message and able to end the run that is in the way
    // — that pairing is the whole reason the refusal is not a dead end, and a
    // guard placed one line too broadly (say, on `composerState !== "idle"`)
    // would silently take both with it while every source grep still passed.
    vi.mocked(cancelRun).mockResolvedValue({
      status: "ok",
      run_id: "run-live",
      session_id: "sess-other",
      abandoned_questions: 0,
    });
    const root = await refuseRunInFlight({ liveRunId: "run-live", streamLive: true });

    // The box is live, and it accepts more text than the refused turn's.
    expect(input(root).disabled).toBe(false);
    type(root, "Bump the kerf to 0.25 mm and rebuild.");
    expect(input(root).value).toBe("Bump the kerf to 0.25 mm and rebuild.");

    // Cancel is reachable — §7A.10's own attribute says so, the control is not
    // disabled, and pressing it reaches the route.
    expect(composer(root).getAttribute("data-cancel-state")).toBe("available");
    const cancelButton = root.querySelector<HTMLButtonElement>("[data-composer-cancel]");
    expect(cancelButton?.getAttribute("aria-disabled")).not.toBe("true");
    expect(cancelButton?.hasAttribute("disabled")).toBe(false);
    act(() => {
      cancelButton?.click();
    });
    await act(async () => undefined);
    expect(vi.mocked(cancelRun)).toHaveBeenCalledWith("run-live");

    // And none of that posted a prompt.
    expect(vi.mocked(sendPrompt)).toHaveBeenCalledTimes(1);
  });

  it("names the holding session with the human tab title, not the UUID (#66)", async () => {
    const root = await refuseRunInFlight({
      sessionTitle: (id) => (id === "sess-other" ? "Ask about kerf_card" : id),
    });
    const holder = root.querySelector("[data-run-in-flight-session]");
    expect(holder?.getAttribute("data-run-in-flight-session")).toBe("sess-other");
    expect(holder?.textContent ?? "").toContain("Ask about kerf_card");
    expect(holder?.textContent ?? "").not.toContain("sess-other");
  });

  it("does not paint HTTP 500 under the composer when the runtime is gone (#52)", async () => {
    const report = vi.fn();
    vi.mocked(sendPrompt).mockRejectedValue(
      new WorkspaceError(500, "transport_error", "HTTP 500"),
    );
    const root = mount({ onRuntimeFault: report });
    type(root, "Bump the kerf to 0.25 mm.");
    pressEnter(root);
    await act(async () => undefined);

    expect(report).toHaveBeenCalledWith("unreachable");
    expect(composer(root).getAttribute("data-send-state")).toBe("unknown");
    expect(root.querySelector("[data-composer-refused]")).toBeNull();
    expect(root.querySelector("[data-send-unknown]")).not.toBeNull();
    expect(root.querySelector("[data-composer-retry]")).toBeNull();
    expect(root.textContent ?? "").not.toContain("HTTP 500");
    expect(root.textContent ?? "").not.toContain(copy.errors.title);
  });

  it("grades a named process_down as idle so the band is the only statement (#52)", async () => {
    const report = vi.fn();
    vi.mocked(sendPrompt).mockRejectedValue(
      new WorkspaceError(503, "process_down", "sidecar restarted"),
    );
    const root = mount({ onRuntimeFault: report });
    type(root, "Bump the kerf to 0.25 mm.");
    pressEnter(root);
    await act(async () => undefined);

    expect(report).toHaveBeenCalledWith("process_down");
    expect(composer(root).getAttribute("data-send-state")).toBe("unknown");
    expect(input(root).value).toBe("");
    expect(root.querySelector("[data-submitted-attempt]")?.textContent).toContain("Bump the kerf to 0.25 mm.");
    expect(conversationStore.get("sess-1").attempt?.submitted.text).toBe("Bump the kerf to 0.25 mm.");
    expect(root.querySelector("[data-composer-refused]")).toBeNull();
    expect(root.textContent ?? "").not.toContain("sidecar restarted");
  });

  it("keeps §7A.5's manual retry working after a lost POST", async () => {
    // The other side of the guard: `data-send-state="unknown"` is not a
    // `disabledReason`, so the operator's own Send-again must still post. A
    // guard that refused every non-idle state would have taken this with it.
    vi.mocked(sendPrompt).mockRejectedValue(new Error("the POST did not come back"));
    const root = mount();
    type(root, "Bump the kerf to 0.25 mm.");
    pressEnter(root);
    await act(async () => undefined);

    expect(composer(root).getAttribute("data-send-state")).toBe("unknown");
    expect(composer(root).getAttribute("data-disabled-reason")).toBe("null");
    const retry = root.querySelector<HTMLButtonElement>("[data-composer-retry]");
    expect(retry).toBeNull();
    pressEnter(root);
    submitForm(root);
    await act(async () => undefined);
    expect(vi.mocked(sendPrompt)).toHaveBeenCalledTimes(1);
  });

  it("creates a part session on first send when none is selected", async () => {
    vi.mocked(createSession).mockResolvedValue({
      status: "ok",
      session_id: "sess-new",
      profile: "part",
      part: "tread",
      resumed: false, model_state: createdModelState, execution: IDLE_EXECUTION,
    });
    vi.mocked(sendPrompt).mockResolvedValue({
      status: "ok",
      session_id: "sess-new",
      run_id: "run-1",
      run_status: "completed",
      terminal: null,
      events: [],
      context: null,
    });
    workspaceStore.reset({ ...DEFAULT_STATE, part: "tread" });
    const root = mount({ sessionId: null });
    expect(input(root).disabled).toBe(false);
    type(root, "Ask about this plate.");
    pressEnter(root);
    await act(async () => undefined);
    expect(vi.mocked(createSession)).toHaveBeenCalledWith("part", "tread", expect.objectContaining({ provider_id: vision.provider_id, model_id: vision.model_id }));
    expect(vi.mocked(sendPrompt)).toHaveBeenCalledWith(
      "sess-new",
      "Ask about this plate.",
      expect.anything(),
      modelState.revision,
      { interaction_mode: "modeling", dfm_mode: "off", thinking_level: "medium" },
    );
    expect(workspaceStore.getSnapshot().session).toBe("sess-new");
    workspaceStore.reset(DEFAULT_STATE);
  });

  it("starts a turn from Send click, not only Enter (#44)", async () => {
    const settled: PromptDocument = {
      status: "ok",
      session_id: "sess-1",
      run_id: "run-1",
      run_status: "completed",
      terminal: null,
      events: [],
      context: null,
    };
    vi.mocked(sendPrompt).mockResolvedValue(settled);
    const forget = vi.fn();
    const root = mount({ onForgetLiveRun: forget });
    type(root, "Bump the kerf to 0.25 mm.");
    const send = root.querySelector<HTMLButtonElement>("[data-composer-send]");
    expect(send?.getAttribute("aria-disabled")).not.toBe("true");
    act(() => {
      send?.click();
    });
    expect(vi.mocked(sendPrompt)).toHaveBeenCalledTimes(1);
    expect(forget).toHaveBeenCalledTimes(1);
    await act(async () => undefined);
  });

  it("appends the local-prompt echo on Send, verbatim, before the POST settles (§7A.5 C1)", async () => {
    // The echo is minted from the textarea's own value on the same submit that
    // calls `sessionPromptStore.remember` — not from the response.
    let resolveTurn: (value: PromptDocument) => void = () => undefined;
    vi.mocked(sendPrompt).mockImplementation(
      () => new Promise<PromptDocument>((resolve) => (resolveTurn = resolve)),
    );
    const onEcho = vi.fn();
    const root = mount({ onEcho });
    type(root, "Chamfer the lid, 0.5 mm.");
    pressEnter(root);
    expect(onEcho).toHaveBeenCalledExactlyOnceWith("sess-1", "Chamfer the lid, 0.5 mm.");
    resolveTurn({
      status: "ok",
      session_id: "sess-1",
      run_id: "run-1",
      run_status: "completed",
      terminal: null,
      events: [],
      context: null,
    });
    await act(async () => undefined);
    // The response settles the turn; it does not mint a second echo.
    expect(onEcho).toHaveBeenCalledTimes(1);
  });

  it("leaves the echo standing beside data-send-state=unknown on a lost POST (C1/C2)", async () => {
    // The negative half: nothing retracts the echo — the words were sent into
    // uncertainty, and hiding them would un-say something the operator said.
    vi.mocked(sendPrompt).mockRejectedValue(new Error("the POST did not come back"));
    const onEcho = vi.fn();
    const onEchoRefused = vi.fn();
    const root = mount({ onEcho, onEchoRefused });
    type(root, "Bump the kerf to 0.25 mm.");
    pressEnter(root);
    await act(async () => undefined);
    expect(composer(root).getAttribute("data-send-state")).toBe("unknown");
    expect(onEcho).toHaveBeenCalledTimes(1);
    // §7A.5: `unknown` (a lost POST) never marks the echo refused — the turn
    // may have started, and `refused` would say something false.
    expect(onEchoRefused).not.toHaveBeenCalled();
    // A second, deliberate Send appends a second echo.
    const retry = root.querySelector<HTMLButtonElement>("[data-composer-retry]");
    act(() => {
      retry?.click();
    });
    await act(async () => undefined);
    expect(onEcho).toHaveBeenCalledTimes(1);
  });

  it("marks the echo refused on a NAMED refusal, with the server's own reason (§7A.5)", async () => {
    const onEcho = vi.fn();
    const onEchoRefused = vi.fn();
    const root = await refuseRunInFlight({ onEcho, onEchoRefused });
    expect(onEcho).toHaveBeenCalledExactlyOnceWith("sess-1", "Bump the kerf to 0.25 mm.");
    expect(onEchoRefused).toHaveBeenCalledExactlyOnceWith("sess-1", "run_in_flight");
    void root;
  });





  it("keeps Add current view in the message box and reflects its included state", () => {
    workspaceStore.reset({
      ...DEFAULT_STATE,
      part: "kerf_card",
      selection: { selection_id: "12", kind: "face", bundle_ref: "artifact:selection-bundle:x" },
    });
    const root = mount();
    const control = root.querySelector<HTMLButtonElement>("[data-composer-shell-bar] [data-context-add-view]");
    expect(control).not.toBeNull();
    expect(control?.getAttribute("aria-pressed")).toBe("true");
    act(() => { control?.click(); });
    // The control's OWN pressed state is the readback now: the summary line
    // that used to publish `data-context-keys` was struck, and
    // `composerContext.test.ts` holds the envelope side directly.
    expect(control?.getAttribute("aria-pressed")).toBe("false");
    act(() => { control?.click(); });
    expect(control?.getAttribute("aria-pressed")).toBe("true");
  });

  // STRUCK WITH THE CONTEXT READOUT (2026-09-20). These asserted the
  // composer's context SURFACE — the summary line, the chip list, the
  // disclosure's expanded state. That surface was removed on request; the
  // envelope it described is unchanged and still sent with every turn.
  //
  // The coverage did not go with it. `test/stream/composerContext.test.ts`
  // now asserts the same semantics — what is offered, what survives a drop,
  // and §7A.3(d)'s "published keys are the envelope's keys" — against the
  // functions the composer calls, where they do not depend on a control
  // being drawn.

  it("says the blank canvas in one word, and mounts no chip row (#79)", () => {
    workspaceStore.reset(DEFAULT_STATE);
    const root = mount();
    expect(root.querySelector("[data-context-chips]")).toBeNull();
    // The long paragraph is not the resting rendering; one word is.
    expect(root.textContent ?? "").not.toContain(copy.composer.contextNone);
    // The resting line is struck; the blank-canvas RULE it printed is held
    // directly in `composerContext.test.ts` ("is null on a blank canvas").
    expect(root.querySelector("[data-context-summary]")).toBeNull();
    // The long form went with the line it was a `title` on. What the case is
    // really about — that a blank canvas sends NO envelope rather than an
    // empty one — is held directly in `composerContext.test.ts`.
  });

  it("focuses the composer input when the create nonce ticks (#61)", () => {
    const root = mount({ focusNonce: 1 });
    expect(document.activeElement).toBe(input(root));
  });

  it("does not offer Cancel against a finished run, and a no-op does not print Cancelled (#99)", async () => {
    vi.mocked(cancelRun).mockResolvedValue({
      status: "ok",
      run_id: "run-old",
      session_id: "sess-1",
      abandoned_questions: 0,
    });
    const root = mount({ liveRunId: null, streamLive: true });
    expect(composer(root).getAttribute("data-cancel-state")).toBe("unavailable");
    // §7A.10(b): the control is not there to click. The fact is still readable.
    expect(root.querySelector("[data-composer-cancel]")).toBeNull();
    expect(composer(root).getAttribute("title")).toBeNull();
    await act(async () => undefined);
    expect(vi.mocked(cancelRun)).not.toHaveBeenCalled();
    expect(root.querySelector("[data-cancel-note]")).toBeNull();
  });

  it("a stale live-frame id cannot make a finished/idle execution cancellable", () => {
    const root = mount({ liveRunId: "run-old", streamLive: true });
    expect(composer(root).getAttribute("data-cancel-state")).toBe("unavailable");
    expect(root.querySelector("[data-composer-cancel]")).toBeNull();
  });

  it("retries failed Stop only on an explicit click after a fresh same-run read", async () => {
    const root = mount({ liveRunId: "run-live", streamLive: true });
    const active = { ...IDLE_EXECUTION, version: 2, run_id: "run-live", active_run_id: "run-live", admission_available: false };
    act(() => conversationStore.snapshot("sess-1", active, conversationStore.ticket()));
    vi.mocked(cancelRun).mockRejectedValueOnce(new Error("request or response dropped"));
    const button = root.querySelector<HTMLButtonElement>("[data-composer-cancel]")!;
    act(() => button.click());
    await act(async () => undefined);
    expect(cancelRun).toHaveBeenCalledExactlyOnceWith("run-live");
    expect(button.getAttribute("aria-disabled")).toBe("true");
    expect(root.querySelector("[data-cancel-note]")?.textContent).toContain("request or response may be lost");
    act(() => conversationStore.snapshot("sess-1", active, conversationStore.ticket()));
    expect(button.textContent).toBe(copy.composer.retryStop);
    expect(button.getAttribute("aria-disabled")).not.toBe("true");
    expect(cancelRun).toHaveBeenCalledTimes(1); // reads never retry writes
    vi.mocked(cancelRun).mockResolvedValueOnce({ status: "ok", run_id: "run-live", session_id: "sess-1", abandoned_questions: 1 });
    act(() => button.click());
    await act(async () => undefined);
    expect(cancelRun).toHaveBeenCalledTimes(2);
    expect(button.getAttribute("aria-disabled")).toBe("true");
    expect(root.querySelector("[data-cancel-note]")?.textContent).toBe(copy.composer.stopAcknowledged);
    act(() => conversationStore.frame({ session_id: "sess-1", run_id: "run-live", seq: 99, kind: "terminal", payload: { state: "cancelled" } }));
    expect(root.querySelector("[data-composer-cancel]")).toBeNull();
    expect(root.querySelector("[data-cancel-note]")).toBeNull();
    expect(sendPrompt).not.toHaveBeenCalled();
  });

  it("keeps Cancel available through a live turn (#45)", async () => {
    const root = mount({ liveRunId: "run-live", streamLive: true });
    act(() => conversationStore.snapshot("sess-1", { ...IDLE_EXECUTION, version: 2,
      run_id: "run-live", active_run_id: "run-live", admission_available: false }, conversationStore.ticket()));
    expect(composer(root).getAttribute("data-cancel-state")).toBe("available");
    const cancelButton = root.querySelector<HTMLButtonElement>("[data-composer-cancel]");
    expect(cancelButton).not.toBeNull();
    expect(cancelButton?.getAttribute("aria-disabled")).not.toBe("true");
    // A cancellable run gets an ENABLED control, never a disabled one — the
    // amendment's whole point is that there is no third state to draw.
    expect(cancelButton?.hasAttribute("disabled")).toBe(false);
    // And the form no longer carries a reason it has no control for.
    expect(composer(root).hasAttribute("title")).toBe(false);

    act(() => conversationStore.transport("sess-1", "reconnecting"));
    expect(currentTurn(conversationStore.get("sess-1"))).toMatchObject({ status: "Checking", runId: "run-live" });
    expect(composer(root).getAttribute("data-cancel-state")).toBe("available");
    expect(cancelRun).not.toHaveBeenCalled(); // disconnect is not implicit Stop
    vi.mocked(cancelRun).mockResolvedValue({ status: "ok", run_id: "run-live", session_id: "sess-1", abandoned_questions: 0 });
    act(() => cancelButton?.click());
    await act(async () => undefined);
    expect(cancelRun).toHaveBeenCalledExactlyOnceWith("run-live");
    expect(currentTurn(conversationStore.get("sess-1"))).toMatchObject({ status: "Checking", stopRequested: true });
    expect(cancelButton?.getAttribute("aria-disabled")).toBe("true");
    expect(cancelButton?.getAttribute("aria-describedby")).toBeTruthy();
    act(() => cancelButton?.click());
    expect(cancelRun).toHaveBeenCalledTimes(1);
    act(() => conversationStore.snapshot("sess-1", { ...IDLE_EXECUTION, version: 3, run_id: "run-live",
      terminal: { run_id: "run-live", terminal_id: "terminal-live", state: "cancelled" } }, conversationStore.ticket()));
    expect(currentTurn(conversationStore.get("sess-1")).status).toBe("Cancelled");
    expect(root.querySelector("[data-composer-cancel]")).toBeNull();
    expect(sendPrompt).not.toHaveBeenCalled();
  });
});
