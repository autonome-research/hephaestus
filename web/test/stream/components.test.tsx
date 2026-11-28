// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
//
// The DOM contract, over recorded normalized events (INTERFACE.md §7.2, §7.3,
// §8; mission_plan.md G4.D).
//
// The gate reads the DOM, so these tests read the DOM. `renderToStaticMarkup`
// plus the environment's own parser is the whole apparatus: no testing library,
// no component harness, no new dependency — the components under test are pure
// functions of their props by construction, and the one piece of state in them
// (an image that failed to decode) has a rendered initial value.
//
// What is asserted here is exactly what a Playwright assertion would read:
// `data-tool-name`, `data-status`, the `data-field` set, `data-event-id` in the
// right namespace, `data-widget-source`, `data-thread-depth`,
// `data-thread-state`, the seam, the absences and the labelled break.

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readToolResult } from "../../src/api/events";
import { WorkspaceError } from "../../src/api/client";
import type { SessionsDocument } from "../../src/api/sessions";
import { SessionTabs } from "../../src/components/stream/SessionTabs";
import { StreamPanel } from "../../src/components/stream/StreamPanel";
import { Transcript } from "../../src/components/stream/Transcript";
import { copy } from "../../src/copy";
import { conversationStore } from "../../src/stream/conversation";
import { emptyHistory } from "../../src/stream/history";
import { emptyLive } from "../../src/stream/live";
import { parseToolResult } from "../../src/stream/toolResult";
import {
  groupRows,
  historicalItem,
  liveItem,
  panelRows,
  type LiveEntry,
  type PanelRow,
} from "../../src/stream/transcript";
import type { ThreadTab } from "../../src/stream/thread";
import { useStream, type StreamView } from "../../src/stream/useStream";
import { DEFAULT_STATE } from "../../src/state/workspace";
import { workspaceStore } from "../../src/state/react";
import { idleExecution, modelState } from "../fixtures/models";
import { allHistoryFrames, fixture } from "./fixture";

// The panel's own session-thread wiring is mocked here (`useStream` opens a
// live socket and pages history, neither of which this suite needs): only the
// MEMBERSHIP/SHAPE composition (`sessionForest`, tested directly in
// `thread.test.ts`) is under test, wired through the real `StreamPanel`.
vi.mock("../../src/stream/useStream", () => ({ useStream: vi.fn() }));

function parse(markup: string): Document {
  return new DOMParser().parseFromString(`<body>${markup}</body>`, "text/html");
}

function renderRows(rows: readonly PanelRow[]): Document {
  return parse(renderToStaticMarkup(<Transcript rows={rows} />));
}

const historyItems = allHistoryFrames().map((frame) => historicalItem(frame, fixture.session_id));
const liveItems = fixture.live_frames.map((frame) => liveItem(frame));
const liveEntries: LiveEntry[] = liveItems.map((item) => ({ entry: "event", item }));

describe("the tool chip's attribute contract (G4.D, §7.2)", () => {
  const document_ = renderRows(groupRows(historyItems));
  const chips = [...document_.querySelectorAll("[data-tool-name]")];

  it("gives every chip a stable tool name and a status from the closed set", () => {
    expect(chips.length).toBeGreaterThan(3);
    for (const chip of chips) {
      expect(chip.getAttribute("data-tool-name")).toBeTruthy();
      expect(["running", "ok", "error", "unknown"]).toContain(chip.getAttribute("data-status"));
    }
  });

  it("names the tools it rendered", () => {
    const names = chips.map((chip) => chip.getAttribute("data-tool-name"));
    expect(names).toContain("build_part");
    expect(names).toContain("edit_part");
    expect(names).toContain("run_checks");
    expect(names).toContain("ask_user");
  });

  it("renders a failed call as error and never as ok", () => {
    const edit = chips.find((chip) => chip.getAttribute("data-tool-name") === "edit_part");
    expect(edit?.getAttribute("data-status")).toBe("error");
    const checks = chips.find((chip) => chip.getAttribute("data-tool-name") === "run_checks");
    expect(checks?.getAttribute("data-status")).toBe("error");
  });

  it("renders an unrecoverable outcome as unknown, with its reason in the chip", () => {
    const measure = chips.find((chip) => chip.getAttribute("data-tool-name") === "measure");
    expect(measure?.getAttribute("data-status")).toBe("unknown");
    expect(measure?.textContent ?? "").toContain("does not record whether the call failed");
  });

  it("carries a historical identity in the historical namespace", () => {
    for (const chip of chips) {
      expect(chip.getAttribute("data-event-id")).toContain("@");
      expect(chip.getAttribute("data-event-id")).not.toContain("#");
    }
  });

  it("carries the tool call id", () => {
    const build = chips.find((chip) => chip.getAttribute("data-tool-name") === "build_part");
    expect(build?.getAttribute("data-tool-call-id")).toBe("call-build-1");
  });
});

describe("the data-field predicate on the rendered DOM (G4.D)", () => {
  const document_ = renderRows(groupRows(historyItems));

  function fieldsOf(toolName: string): string[] {
    const chip = [...document_.querySelectorAll("[data-tool-name]")].find(
      (node) => node.getAttribute("data-tool-name") === toolName,
    );
    return [...(chip?.querySelectorAll("[data-field]") ?? [])].map(
      (node) => node.getAttribute("data-field") ?? "",
    );
  }

  function documentKeys(toolName: string): string[] {
    const row = groupRows(historyItems).find(
      (candidate) =>
        (candidate.row === "chip" && candidate.toolName === toolName) ||
        (candidate.row === "ask" && toolName === "ask_user"),
    );
    const result = row?.row === "chip" || row?.row === "ask" ? row.result : null;
    if (result === null || result === undefined) return [];
    const payload = readToolResult(result.payload);
    if (payload === null) return [];
    const parsed = parseToolResult(payload.text);
    return parsed.state === "parsed" ? [...parsed.fields] : [];
  }

  it("renders one node per key of the parsed result document", () => {
    for (const tool of ["build_part", "inspect_part", "edit_part", "run_checks", "ask_user"]) {
      expect(fieldsOf(tool), tool).toEqual(documentKeys(tool));
    }
  });

  it("renders §7.2's own example fields for build_part", () => {
    expect(fieldsOf("build_part")).toEqual(
      expect.arrayContaining(["status", "artifact_ref", "project_snapshot_ref"]),
    );
  });

  it("degrades visibly, with zero fields and a stated reason", () => {
    const chip = [...document_.querySelectorAll("[data-tool-name]")].find(
      (node) => node.getAttribute("data-tool-name") === "measure",
    );
    expect(chip?.getAttribute("data-field-state")).toBe("unparsed");
    expect(chip?.querySelectorAll("[data-field]")).toHaveLength(0);
    expect(chip?.textContent ?? "").toContain("not a JSON document");
    // The empty field set is a visible refusal carrying its cause, not a pass:
    // the recorded text is still shown, unread rather than discarded.
    expect(chip?.textContent ?? "").toContain("distance: 12.5 mm");
  });

  it("never mints a data-field on a node that is not inside a chip", () => {
    const fields = [...document_.querySelectorAll("[data-field]")];
    for (const field of fields) {
      expect(field.closest("[data-tool-name]")).not.toBeNull();
    }
  });
});

describe("thought sections and images (§7.3)", () => {
  it("renders a thought as an expandable section carrying its event id", () => {
    const document_ = renderRows(groupRows(historyItems));
    const thought = document_.querySelector("[data-thought]");
    expect(thought?.tagName.toLowerCase()).toBe("details");
    expect(thought?.getAttribute("data-event-id")).toBe(`${fixture.session_id}@1`);
  });

  it("keeps every event id when live deltas group into one section", () => {
    const document_ = renderRows(liveRowsOf(liveEntries));
    const thought = document_.querySelector("[data-thought]");
    const inner = [...(thought?.querySelectorAll("[data-event-id]") ?? [])];
    expect(inner).toHaveLength(2);
    expect(thought?.hasAttribute("data-event-id")).toBe(false);
  });

  it("renders a reopened image as a labelled metadata placeholder, not as nothing", () => {
    const document_ = renderRows(groupRows(historyItems));
    const image = document_.querySelector("[data-image-state]");
    expect(image?.getAttribute("data-image-state")).toBe("metadata_only");
    expect(image?.getAttribute("data-mime-type")).toBe("image/png");
    expect(image?.querySelector("img")).toBeNull();
    expect(image?.textContent ?? "").toContain("bytes are not retained");
  });

  it("renders a live image inline from its own bytes", () => {
    const document_ = renderRows(liveRowsOf(liveEntries));
    const image = document_.querySelector("[data-image-state]");
    expect(image?.getAttribute("data-image-state")).toBe("shown");
    expect(image?.querySelector("img")?.getAttribute("src")).toContain("data:image/png;base64,");
  });
});

describe("the ask_user widget (§7.3)", () => {
  it("is rebuilt from the call and result in a reopened transcript", () => {
    const document_ = renderRows(groupRows(historyItems));
    const ask = document_.querySelector("[data-widget-source]");
    expect(ask?.getAttribute("data-widget-source")).toBe("tool_result");
    expect(ask?.getAttribute("data-tool-name")).toBe("ask_user");
    expect(ask?.textContent ?? "").toContain("Rebuilt from the recorded ask_user call");
  });

  it("renders label and consequence, and says when a consequence is absent", () => {
    const document_ = renderRows(groupRows(historyItems));
    const options = [...document_.querySelectorAll("[data-ask-option]")];
    expect(options.map((node) => node.getAttribute("data-ask-option"))).toEqual([
      "Top outer edge",
      "Inner bore edge",
      "Neither",
    ]);
    const consequences = [...document_.querySelectorAll("[data-ask-consequence]")];
    expect(consequences.map((node) => node.getAttribute("data-ask-consequence"))).toEqual([
      "present",
      "present",
      "absent",
    ]);
  });

  // REPOINTED, and the amendment is §7A.7. This assertion used to read "not
  // part of this build", which was true of the hardcoded `disabled` §7A.7 calls
  // a **deviation** and closes. What survives unweakened — and is what the
  // assertion was actually for — is that a disabled control still states its
  // reason: a recorded call without a live address cannot post an answer.
  // That absence does not prove the run ended; accepted evidence remains
  // readable, and the disabled controls say the question was answered.
  it("disables every control in a reopened transcript and says which kind of disabled it is", () => {
    const document_ = renderRows(groupRows(historyItems));
    const options = [...document_.querySelectorAll("[data-ask-option]")];
    expect(options.every((node) => node.getAttribute("aria-disabled") === "true")).toBe(true);
    expect(options.every((node) => !node.hasAttribute("disabled"))).toBe(true);
    // The archived question was answered, so the widget's *state* is `answered`
    // — but `data-ask-unavailable` is a property of answerability, not of the
    // lifecycle, so the reason the controls are dead survives the answer.
    const ask = document_.querySelector("[data-ask-state]");
    expect(ask?.getAttribute("data-ask-state")).toBe("answered");
    expect(ask?.getAttribute("data-ask-unavailable")).toBe("reopened");
    expect(ask?.textContent ?? "").toContain("Rebuilt from the recorded ask_user call");
  });

  it("is built from the live question, with neutral unknown attribution", () => {
    const document_ = renderRows(liveRowsOf(liveEntries));
    const ask = document_.querySelector("[data-widget-source]");
    expect(ask?.getAttribute("data-widget-source")).toBe("question");
    expect(ask?.getAttribute("data-question-id")).toBe(`q-${fixture.run_id}-0`);
    expect(ask?.getAttribute("data-answered-by")).toBeNull();
    expect(ask?.textContent).not.toContain("another client");
    expect(document_.querySelector("[data-ask-answer]")?.textContent ?? "").toContain("Keep 2 mm");
  });
});

describe("the transcript's honesty rows (§8, §7.4)", () => {
  it("keeps source provenance inspectable without an absence hedge", () => {
    const document_ = renderRows(panelRows(historyItems, liveEntries));
    expect(document_.querySelectorAll("[data-absence]")).toHaveLength(0);
    expect(document_.body.textContent ?? "").not.toContain(
      "This reopened transcript doesn't show how the run ended.",
    );
    expect(document_.querySelectorAll("[data-seam]")).toHaveLength(1);
  });

  it("renders a labelled break carrying its outcome and its cursor", () => {
    const rows = panelRows(historyItems, [
      ...liveEntries,
      {
        entry: "break",
        resync: { key: "resync:1", outcome: "gap", after: { run_id: fixture.run_id, seq: 6 } },
      },
    ]);
    const document_ = renderRows(rows);
    const marker = document_.querySelector("[data-resync]");
    expect(marker?.getAttribute("data-resync")).toBe("gap");
    expect(marker?.textContent ?? "").toContain(copy.stream.resync.gap);
    expect(marker?.textContent ?? "").toContain(`${fixture.run_id}#6`);
  });

  it("renders no terminal band and no reopen hedge in the historical prefix", () => {
    const document_ = renderRows(panelRows(historyItems, []));
    expect(document_.querySelectorAll("[data-terminal-state]")).toHaveLength(0);
    expect(document_.querySelector("[data-absence]")).toBeNull();
    expect(document_.body.textContent ?? "").not.toContain(
      "This reopened transcript doesn't show how the run ended.",
    );
  });

  it("keeps the run-ended hedge out of the document (§8 C24)", () => {
    const document_ = renderRows(panelRows(historyItems, []));
    expect(document_.querySelectorAll("[data-absence]")).toHaveLength(0);
    expect(document_.body.textContent ?? "").not.toContain("event vocabulary");
    expect(document_.body.textContent ?? "").not.toContain("run-end band");
    expect(document_.body.textContent ?? "").not.toContain(copy.stream.absence.terminal);
  });

  it("does not draw the user-prompt absence sentence", () => {
    const document_ = renderRows(panelRows(historyItems, []));
    expect(document_.querySelector("[data-absence]")).toBeNull();
    expect(document_.body.textContent ?? "").not.toContain(copy.stream.absence.user_prompt);
  });

  it("keeps the break's verdict drawn and its mechanism on title", () => {
    const rows = panelRows(historyItems, [
      ...liveEntries,
      { entry: "break", resync: { key: "resync:2", outcome: "gap", after: null } },
    ]);
    const marker = renderRows(rows).querySelector("[data-resync]");
    // §7.4(c): nothing here permits a silent gap. The drawn line still says
    // the events are not recovered; the two-namespace reason is the title.
    expect(marker?.textContent ?? "").toContain(copy.stream.resync.gap);
    expect(marker?.getAttribute("title")).toBe(copy.stream.resyncDetail.gap);
  });

  it("renders the live terminal band with its outcome", () => {
    const document_ = renderRows(liveRowsOf(liveEntries));
    const band = document_.querySelector("[data-terminal-state]");
    expect(band?.getAttribute("data-terminal-state")).toBe("completed");
    expect(band?.hasAttribute("data-terminal-backpressure")).toBe(false);
  });

  it("distinguishes a backpressure cancellation from a model stopping", () => {
    const backpressure = liveItem({
      run_id: fixture.run_id,
      seq: 2 ** 62,
      kind: "terminal",
      session_id: fixture.session_id,
      payload: { state: "failed", terminal_id: `backpressure:${fixture.run_id}` },
    });
    const document_ = renderRows(groupRows([backpressure]));
    const band = document_.querySelector("[data-terminal-state]");
    expect(band?.getAttribute("data-terminal-backpressure")).toBe("1");
    expect(band?.textContent ?? "").toContain("could not keep up with its events");
  });

  // J-web-stream-9: the terminal id used to render as its own visible line —
  // "Terminal: terminal:run-…" — at the same weight as the outcome, even though
  // the identical value was already on the band twice over (the data attribute,
  // and now the title). §7.1's house rule for a machine identity (applied here
  // to match session tabs): the id stays on `title` and the data attribute and
  // is never drawn.
  it("carries the terminal id on the attribute and the title, never as visible text (J-web-stream-9)", () => {
    const terminalId = `terminal:${fixture.run_id}`;
    const item = liveItem({
      run_id: fixture.run_id,
      seq: 2 ** 62,
      kind: "terminal",
      session_id: fixture.session_id,
      payload: { state: "completed", terminal_id: terminalId },
    });
    const document_ = renderRows(groupRows([item]));
    const band = document_.querySelector("[data-terminal-state]");
    expect(band).not.toBeNull();
    expect(band?.getAttribute("data-terminal-id")).toBe(terminalId);
    expect(band?.getAttribute("title") ?? "").toContain(terminalId);
    // The negative half: no visible text node the band renders looks like the
    // id — a `namespace:rest` machine-identifier shape.
    const face = band?.cloneNode(true) as Element;
    face.querySelectorAll("details").forEach((node) => node.remove());
    expect(face.textContent ?? "").not.toContain(terminalId);
    expect(face.textContent ?? "").not.toMatch(/\bterminal:[\w-]+/);
  });

  it("never renders a terminal/backpressure-prefixed machine identifier as visible text, across the whole recorded transcript", () => {
    // The class-closing guard: not only the one row constructed above, but
    // every terminal band the fixture and the live suffix produce.
    const document_ = renderRows(panelRows(historyItems, liveEntries));
    const bands = [...document_.querySelectorAll("[data-terminal-state]")];
    expect(bands.length).toBeGreaterThan(0);
    for (const band of bands) {
      const id = band.getAttribute("data-terminal-id");
      if (id === null) continue;
      const face = band.cloneNode(true) as Element;
      face.querySelectorAll("details").forEach((node) => node.remove());
      expect(face.textContent ?? "").not.toContain(id);
    }
  });

  it("gives every rendered event id exactly one element", () => {
    const document_ = renderRows(panelRows(historyItems, liveEntries));
    const ids = [...document_.querySelectorAll("[data-event-id]")].map((node) =>
      node.getAttribute("data-event-id"),
    );
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("puts every archived event id in the reopened DOM, exactly once", () => {
    // G4.11's assertion in miniature: the ids a reopened transcript emits are
    // the `(session_id, ordinal)` pairs, every one of them reaches the DOM, and
    // none reaches it twice. An id that grouping or pairing swallowed would be
    // an id the gate cannot find.
    const document_ = renderRows(panelRows(historyItems, []));
    const rendered = [...document_.querySelectorAll("[data-event-id]")].map(
      (node) => node.getAttribute("data-event-id") ?? "",
    );
    const expected = historyItems.map((item) => item.eventId);
    expect(expected.length).toBeGreaterThan(250);
    expect(new Set(rendered)).toEqual(new Set(expected));
    expect(rendered.length).toBe(expected.length);
    // Every one of them is in the historical namespace, and none is live.
    expect(rendered.every((id) => id.includes("@") && !id.includes("#"))).toBe(true);
  });
});

describe("the session tabs (§7.1, G4.10)", () => {
  const tabs: ThreadTab[] = [
    { session_id: "a", parent_session_id: null, kind: null, depth: 0, thread_state: "linked", origin: {} },
    { session_id: "b", parent_session_id: "a", kind: "delegation", depth: 1, thread_state: "linked", origin: {} },
    {
      session_id: "c",
      parent_session_id: "b",
      kind: "quick_edit",
      depth: 2,
      thread_state: "linked",
      origin: { part: "bracket" },
    },
    { session_id: "d", parent_session_id: null, kind: null, depth: 0, thread_state: "unlinked", origin: {} },
  ];

  let document_: Document;
  beforeEach(() => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    act(() => root.render(
      <SessionTabs
        tabs={tabs}
        sessions={[
          { session_id: "a", profile: "orchestrator", part: null, parent_session_id: null, thread_state: "linked" },
        ]}
        selected="a"
        onSelect={() => undefined}
        bounded={false}
      />,
    ));
    act(() => host.querySelector<HTMLButtonElement>("[data-session-switch]")?.click());
    document_ = parse(host.querySelector("[data-session-switch-open]")?.outerHTML ?? "");
    act(() => root.unmount());
    host.remove();
  });

  it("renders the three levels with the server's depths", () => {
    const rendered = [...document_.querySelectorAll("[data-session-option]")];
    expect(rendered.map((node) => node.getAttribute("data-thread-depth"))).toEqual([
      "0",
      "1",
      "2",
      "0",
    ]);
  });

  it("marks the quick-edit and delegation edges by kind", () => {
    const kinds = [...document_.querySelectorAll("[data-session-option]")].map((node) =>
      node.getAttribute("data-thread-kind"),
    );
    expect(kinds).toEqual([null, "delegation", "quick_edit", null]);
  });

  it("states an unrecoverable parent rather than implying a root", () => {
    const unlinked = [...document_.querySelectorAll('[data-thread-state="unlinked"]')];
    expect(unlinked).toHaveLength(1);
    expect(unlinked[0]?.getAttribute("data-session-option")).toBe("d");
    expect(unlinked[0]?.getAttribute("title") ?? "").toContain("cannot be recovered");
  });

  it("labels a quick-edit tab from its edge origin", () => {
    const quick = document_.querySelector('[data-session-option="c"]');
    expect(quick?.getAttribute("data-part")).toBe("bracket");
  });
});

function liveRowsOf(entries: readonly LiveEntry[]): readonly PanelRow[] {
  return panelRows([], entries);
}

describe("the presentation rows' DOM contract (§7.3 C2/C21, amended 2026-09-02)", () => {
  const withEcho: LiveEntry[] = [
    { entry: "echo", key: "echo:0", text: "chamfer the lid, 0.5 mm" },
    ...liveEntries,
  ];

  it("renders the echo with its contract: data-row, data-local-echo, verbatim text", () => {
    const document_ = renderRows(liveRowsOf(withEcho));
    const echo = document_.querySelector('[data-row="local-prompt"]');
    expect(echo).not.toBeNull();
    expect(echo?.getAttribute("data-local-echo")).toBe("1");
    expect(echo?.textContent ?? "").toContain("chamfer the lid, 0.5 mm");
  });

  it("uses the same human speaker marker for a local and restored message", () => {
    const echo = renderRows(liveRowsOf(withEcho)).querySelector('[data-row="local-prompt"]');
    expect(echo?.textContent).toContain(copy.stream.userPrompt.marker);
    expect(echo?.textContent).not.toMatch(/operator|unrecorded/);
  });

  it("keeps a completed run's boundary in the DOM but shows no execution details", () => {
    const document_ = renderRows(liveRowsOf(withEcho));
    const boundary = document_.querySelector('[data-row="run-start"]');
    expect(boundary).not.toBeNull();
    expect(boundary?.getAttribute("data-run-id")).toBe(fixture.run_id);
    expect(boundary?.hasAttribute("hidden")).toBe(true);
    expect(boundary?.textContent).toBe("");
  });

  it("keeps a failed run's execution identity behind a closed disclosure", () => {
    const failed: LiveEntry[] = withEcho.map((entry) =>
      entry.entry === "event" && entry.item.kind === "terminal"
        ? { ...entry, item: { ...entry.item, payload: { ...(entry.item.payload as object), state: "failed" } } }
        : entry);
    const document_ = renderRows(liveRowsOf(failed));
    const boundary = document_.querySelector('[data-row="run-start"]');
    expect(boundary?.hasAttribute("hidden")).toBe(false);
    expect(boundary).not.toBeNull();
    expect(boundary?.getAttribute("data-run-id")).toBe(fixture.run_id);
    expect(boundary?.textContent ?? "").toContain(fixture.run_id);
    expect(boundary?.querySelector("details")?.hasAttribute("open")).toBe(false);
    expect(boundary?.querySelector("summary")?.textContent).toBe(copy.stream.runDetails);
  });

  it("gives neither presentation row an event id, and loses no real id to them", () => {
    // C2/C21's shared testable: across any transcript, every local-prompt and
    // run-start element carries no data-event-id, and the §7.2 id-set equality
    // still holds on a transcript containing both.
    const document_ = renderRows(liveRowsOf(withEcho));
    for (const row of document_.querySelectorAll(
      '[data-row="local-prompt"], [data-row="run-start"]',
    )) {
      expect(row.hasAttribute("data-event-id")).toBe(false);
      expect(row.querySelector("[data-event-id]")).toBeNull();
    }
    const domIds = new Set<string>();
    for (const node of document_.querySelectorAll("[data-event-id], [data-event-ids]")) {
      const single = node.getAttribute("data-event-id");
      if (single !== null) domIds.add(single);
      for (const id of (node.getAttribute("data-event-ids") ?? "").split(" ")) {
        if (id !== "") domIds.add(id);
      }
    }
    for (const item of liveItems) {
      if (item.kind === "progress") continue; // droppable by §7.3, no row
      expect(domIds.has(item.eventId), item.eventId).toBe(true);
    }
  });

  it("names every id-less data-row: the matcher's by-name skip covers the DOM (G4.11)", () => {
    // The amendment's guard cuts both ways: any data-row other than the two
    // named presentation rows either carries an id itself or is pure layout
    // over id-carrying children. This walks the rendered transcript and
    // asserts the by-name skip list is exhaustive.
    const document_ = renderRows(panelRows(historyItems, withEcho));
    const skip = new Set(["local-prompt", "run-start", "absence", "seam", "resync", "turn-outcome"]);
    for (const row of document_.querySelectorAll("[data-row]")) {
      const name = row.getAttribute("data-row") ?? "";
      if (skip.has(name)) continue;
      const carries =
        row.querySelector("[data-event-id], [data-event-ids]") !== null ||
        row.hasAttribute("data-event-id");
      expect(carries, `id-less event row: ${name}`).toBe(true);
    }
  });

  it("renders no presentation row in the history prefix; the echo stays live-only (§8 C3)", () => {
    const rows = panelRows(historyItems, withEcho);
    const seamAt = rows.findIndex((row) => row.row === "seam");
    expect(seamAt).toBeGreaterThan(-1);
    const prefix = rows.slice(0, seamAt);
    expect(prefix.some((row) => row.row === "local-prompt" || row.row === "run-start")).toBe(false);
    const document_ = renderRows(rows);
    expect(document_.querySelector("[data-absence]")).toBeNull();
    expect(document_.querySelector('[data-row="local-prompt"]')).not.toBeNull();
  });

  it("renders the observer tab's reopen with no echo and no absence hedge (§8 C3)", () => {
    // Two-tab testable: the second tab has history only (no echo entry — the
    // echo is never minted by history, resync, or observer tabs).
    const observer = renderRows(panelRows(historyItems, []));
    expect(observer.querySelector('[data-row="local-prompt"]')).toBeNull();
    expect(observer.querySelector('[data-row="run-start"]')).toBeNull();
    expect(observer.querySelector("[data-absence]")).toBeNull();
    const originating = renderRows(panelRows(historyItems, withEcho));
    expect(originating.querySelector("[data-absence]")).toBeNull();
    expect(observer.body.textContent ?? "").not.toContain(copy.stream.absence.user_prompt);
    expect(originating.body.textContent ?? "").not.toContain(copy.stream.absence.user_prompt);
  });
});

// ---------------------------------------------------------------------------
// §7.3(a)(b)(c), amended 2026-09-03 — the restored operator turn's readable
// DOM. `stream/transcript.ts` already emits `user-prompt` and `turn-outcome`
// rows carrying `turn`, `text`, `textUnrecoverable`, `envelope`, `outcome`
// (W3's handoff); `Transcript.tsx` does not yet render the role marker, the
// envelope disclosure, or the outcome label — this section is red against
// that gap and green once §7.3(a)/(b)/(c) land.
// ---------------------------------------------------------------------------

function textFrame(seq: number, text: string) {
  return { run_id: fixture.session_id, seq, kind: "text_delta", payload: { text } };
}

function thoughtFrame(seq: number, text: string) {
  return { run_id: fixture.session_id, seq, kind: "thought", payload: { text } };
}

describe("the restored operator row's role affordance (§7.3(a))", () => {
  const promptRow: PanelRow = {
    row: "user-prompt",
    key: "user-prompt:0",
    turn: 0,
    text: "Reply with exactly the word PONG.",
    textUnrecoverable: false,
    envelope: null,
    eventId: `${fixture.session_id}@turn:0`,
  };
  const textRows = groupRows([historicalItem(textFrame(0, "PONG"), fixture.session_id)]);

  it("gives a user-prompt row a visible role marker a text row does not carry", () => {
    // §7.3(a): the marker names the SPEAKER and is a rendered text node, not
    // `data-row` alone and not colour alone. A visually-hidden span does not
    // satisfy this — it must be readable at rest, so this walk explicitly
    // excludes anything carrying a visually-hidden class.
    const document_ = renderRows([promptRow, ...textRows]);
    const promptLi = document_.querySelector('[data-row="user-prompt"]');
    const textLi = document_.querySelector('[data-row="text"]');
    expect(promptLi).not.toBeNull();
    expect(textLi).not.toBeNull();
    const leaves = [...(promptLi?.querySelectorAll("*") ?? [])].filter(
      (node) => node.children.length === 0 && !/visuallyHidden/i.test(node.getAttribute("class") ?? ""),
    );
    const marker = leaves.map((node) => node.textContent?.trim()).find((text) => text === copy.stream.userPrompt.marker);
    expect(marker, promptLi?.outerHTML ?? "(no user-prompt row rendered)").toBe(copy.stream.userPrompt.marker);
    // Control: the agent's own row carries no such word (§7.3(a): "a marker on
    // every row is a marker on none").
    expect(textLi?.textContent ?? "").not.toMatch(/\boperator\b/);
  });

  it("does not distinguish the two rows by colour or data-row alone", () => {
    // The DOM-level half of the same rule: an attribute is not an affordance,
    // so `data-row` differing is not sufficient — there must be a rendered
    // text-node or box difference beyond it. This restates the positive
    // assertion above as its own negative: strip `data-row` and the two rows'
    // outerHTML must still differ by more than that one attribute's value.
    const document_ = renderRows([promptRow, ...textRows]);
    const promptLi = document_.querySelector('[data-row="user-prompt"]');
    const textLi = document_.querySelector('[data-row="text"]');
    const stripRow = (html: string): string => html.replace(/data-row="[^"]*"/g, "");
    expect(stripRow(promptLi?.innerHTML ?? "a")).not.toBe(stripRow(textLi?.innerHTML ?? "b"));
  });
});

describe("the envelope disclosure on a context-carrying prompt (§7.3(b))", () => {
  const envelope = [
    "# Workspace context",
    "",
    "Current file: plate.step",
    "Selected edge: top outer.",
  ].join("\n");
  const row: PanelRow = {
    row: "user-prompt",
    key: "user-prompt:1",
    turn: 1,
    text: "Chamfer the top outer edge, 2 mm.",
    textUnrecoverable: false,
    envelope,
    eventId: `${fixture.session_id}@turn:1`,
  };

  it("renders the operator's sentence as the row's visible text", () => {
    const document_ = renderRows([row]);
    const promptLi = document_.querySelector('[data-row="user-prompt"]');
    expect(promptLi).not.toBeNull();
    expect(promptLi?.textContent ?? "").toContain("Chamfer the top outer edge, 2 mm.");
  });

  it("puts the envelope behind a closed-by-default [data-prompt-envelope] disclosure", () => {
    const document_ = renderRows([row]);
    const promptLi = document_.querySelector('[data-row="user-prompt"]');
    const disclosure = promptLi?.querySelector("[data-prompt-envelope]") ?? null;
    expect(disclosure).not.toBeNull();
    // §7.3(b): "a closed-by-default `[data-prompt-envelope]` disclosure with
    // `aria-expanded`". A native <details> is the natural vehicle — closed by
    // default means no `open` attribute in the static markup.
    expect(disclosure?.tagName.toLowerCase()).toBe("details");
    expect(disclosure?.hasAttribute("open")).toBe(false);
    const expandable = disclosure?.hasAttribute("aria-expanded")
      ? disclosure
      : disclosure?.querySelector("[aria-expanded]");
    expect(expandable?.getAttribute("aria-expanded")).toBe("false");
    expect(disclosure?.textContent ?? "").toContain("Current file: plate.step");
    // No id of its own — it is part of the user-prompt row, not a row.
    expect(disclosure?.hasAttribute("data-event-id")).toBe(false);
  });

  it("carries no heading inside the operator's row (envelope is preformatted, never markdown)", () => {
    // The envelope opens with a `#` heading. Passing it through the
    // transcript's markdown renderer would mint an <h1>/<h3> inside an
    // operator's row — §7.3(b) forbids exactly that.
    const document_ = renderRows([row]);
    const promptLi = document_.querySelector('[data-row="user-prompt"]');
    expect(promptLi?.querySelector("h1, h2, h3, h4, h5, h6")).toBeNull();
  });

  it("keeps the operator's own sentence outside the disclosure, not behind a click", () => {
    const document_ = renderRows([row]);
    const promptLi = document_.querySelector('[data-row="user-prompt"]');
    const disclosure = promptLi?.querySelector("[data-prompt-envelope]") ?? null;
    const outside = (promptLi?.textContent ?? "").replace(disclosure?.textContent ?? "", "");
    expect(outside).toContain("Chamfer the top outer edge, 2 mm.");
  });
});

describe("the turn-outcome label (§7.3(c))", () => {
  const cases: readonly { readonly state: "cancelled" | "error" | "interrupted"; readonly message: string }[] = [
    { state: "cancelled", message: "Stopped by the operator before the model answered." },
    { state: "error", message: "The model returned no content." },
    { state: "interrupted", message: "The connection dropped before the run finished." },
  ];

  for (const { state, message } of cases) {
    it(`labels a ${state} turn, carrying the state as a word and no event id`, () => {
      const row: PanelRow = {
        row: "turn-outcome",
        key: "turn-outcome:2",
        turn: 2,
        outcome: { state, message },
      };
      const document_ = renderRows([row]);
      const li = document_.querySelector('[data-row="turn-outcome"]');
      expect(li).not.toBeNull();
      expect(li?.getAttribute("data-outcome-state")).toBe(state);
      expect((li?.textContent ?? "").trim().length).toBeGreaterThan(0);
      // §7.3(c): the recorded message renders VERBATIM beside the house
      // sentence, never substituted for it.
      expect(li?.textContent ?? "").toContain(message);
      // No `data-event-id`: it is a projection of the turn record, not an
      // event (§7.3(c), §8(i)).
      expect(li?.hasAttribute("data-event-id")).toBe(false);
      expect(li?.querySelector("[data-event-id]")).toBeNull();
    });
  }

  it("renders no outcome row when the outcome carries a message but an empty one is still shown", () => {
    // The house sentence is what guarantees the row says something even when
    // `message` is absent or empty (§7.3(c)).
    const row: PanelRow = {
      row: "turn-outcome",
      key: "turn-outcome:3",
      turn: 3,
      outcome: { state: "cancelled" },
    };
    const document_ = renderRows([row]);
    const li = document_.querySelector('[data-row="turn-outcome"]');
    expect(li).not.toBeNull();
    expect(li?.getAttribute("data-outcome-state")).toBe("cancelled");
    expect((li?.textContent ?? "").trim().length).toBeGreaterThan(0);
  });
});

describe("an empty thought run renders a named absence, not an empty disclosure", () => {
  // W1 guards a genuinely empty `thinking` item at the source (no `thought`
  // event is emitted for one) — this is the client's remaining obligation for
  // whatever slips through: an old recording, a future emitter that regresses.
  // "No empty 'Reasoning' disclosures" (W4 goal): a `<details>` with nothing
  // readable inside is worse than nothing, because it invites a click that
  // reveals nothing.
  it("renders a non-empty thought normally, as the control", () => {
    const item = historicalItem(thoughtFrame(0, "Check the tolerance stack first."), fixture.session_id);
    const document_ = renderRows(groupRows([item]));
    const details = document_.querySelector("[data-thought]");
    expect(details).not.toBeNull();
    expect(details?.textContent ?? "").toContain("Check the tolerance stack first.");
  });

  it("labels a zero-content thought run as a named absence rather than an empty body", () => {
    const item = historicalItem(thoughtFrame(1, ""), fixture.session_id);
    const document_ = renderRows(groupRows([item]));
    const details = document_.querySelector("[data-thought]");
    // Identity is still preserved (G4.11): the event happened and its id
    // stays in the DOM even though there is nothing to disclose.
    expect(details).not.toBeNull();
    expect(details?.getAttribute("data-event-id")).toBe(item.eventId);
    const body = details?.querySelector("[data-thought-empty], .thoughtBody") ?? details;
    expect((body?.textContent ?? "").trim().length).toBeGreaterThan(0);
    // Not a bare "Reasoning" label with nothing under it — some absence
    // marker is present.
    expect(details?.querySelector("[data-thought-empty]")).not.toBeNull();
  });
});

// ---------------------------------------------------------------------------
// B-9 — StreamPanel renders one tab per LISTED session, never only the
// selected session's own thread (audit-2026-09-04-broken.md B-9).
//
// `useStream` is mocked (it owns the socket and the paged history, neither of
// which this suite exercises); `GET /sessions` is answered from the query
// cache, which is how the panel actually reads it. The regression this guards:
// before the fix, a session listed but outside the selected thread's subtree
// never got a tab at all.

describe("StreamPanel — the strip's membership is the listing, not one thread (B-9)", () => {
  afterEach(() => {
    workspaceStore.reset(DEFAULT_STATE);
    vi.mocked(useStream).mockReset();
  });

  function fakeStream(overrides: Partial<StreamView> = {}): StreamView {
    return {
      rows: [],
      status: "historical",
      currentTurn: { status: null, reason: null, runId: null, terminalRunId: null,
        canSend: true, canAnswer: false, stopRequested: false },
      history: emptyHistory(),
      tabs: [],
      threadState: null,
      threadBounded: false,
      resyncs: 0,
      runId: null,
      clearRunId: () => undefined,
      retryHistory: () => undefined,
      echo: () => undefined,
      refuseEcho: () => undefined,
      midRunAttach: false,
      terminals: emptyLive().terminals,
      error: null,
      ...overrides,
    };
  }

  function mount(sessionsDoc: SessionsDocument, selected: string): {
    host: HTMLElement;
    root: Root;
    rerender: () => void;
  } {
    workspaceStore.reset({ ...DEFAULT_STATE, session: selected });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["sessions"], sessionsDoc);
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    const rerender = () => {
      root.render(
        <QueryClientProvider client={client}>
          <StreamPanel />
        </QueryClientProvider>,
      );
    };
    act(rerender);
    return { host, root, rerender };
  }

  it("renders three tabs from a three-row listing when the selected session's own thread has only one node", () => {
    const selected = "sess-new-orchestrator";
    const rows: SessionsDocument["sessions"] = [
      { session_id: "sess-o", profile: "orchestrator", part: null, parent_session_id: null, thread_state: "linked" },
      { session_id: "sess-p", profile: "part", part: "bracket", parent_session_id: "sess-o", thread_state: "linked" },
      { session_id: selected, profile: "orchestrator", part: null, parent_session_id: null, thread_state: "unlinked" },
    ];
    // The freshly created session's OWN thread walk is a one-node tree — the
    // honest answer for a session with no recorded parent and no children yet.
    vi.mocked(useStream).mockReturnValue(
      fakeStream({
        tabs: [
          {
            session_id: selected,
            parent_session_id: null,
            kind: null,
            depth: 0,
            thread_state: "unlinked",
            origin: {},
            created_at: null,
          },
        ],
      }),
    );

    const { host, root } = mount({ status: "ok", sessions: rows, profiles: [] }, selected);
    try {
      expect(host.querySelectorAll("[data-session-tab]")).toHaveLength(1);
      act(() => host.querySelector<HTMLButtonElement>("[data-session-switch]")?.click());
      const tabs = [...host.querySelectorAll("[data-session-option]")];
      expect(tabs.map((t) => t.getAttribute("data-session-option")).sort()).toEqual(
        ["sess-o", "sess-p", selected].sort(),
      );
      expect(tabs.map((t) => t.getAttribute("data-session-id"))).toContain(selected);
    } finally {
      act(() => {
        root.unmount();
      });
      host.remove();
    }
  });

  // J-web-stream-2: a session that exists and has never been prompted used to
  // render nothing — no heading, no icon, no attribute — while `data-history-
  // state` reported the read as `complete`. §7.4(e)'s composed state renders
  // instead: an icon, a heading, one sentence, and no create affordance (the
  // composer below it is the action).
  it("renders the §7.4(e) empty-transcript state for a selected session with a complete, zero-row history (J-web-stream-2)", () => {
    const selected = "sess-empty";
    const rows: SessionsDocument["sessions"] = [
      { session_id: selected, profile: "part", part: "bracket", parent_session_id: null, thread_state: "linked" },
    ];
    vi.mocked(useStream).mockReturnValue(
      fakeStream({
        rows: [],
        history: { ...emptyHistory(), state: "complete" },
        tabs: [
          {
            session_id: selected,
            parent_session_id: null,
            kind: "part",
            depth: 0,
            thread_state: "linked",
            origin: {},
            created_at: null,
          },
        ],
      }),
    );

    const { host, root } = mount({ status: "ok", sessions: rows, profiles: [] }, selected);
    try {
      const empty = host.querySelector("[data-transcript-empty]");
      expect(empty).not.toBeNull();
      expect(empty?.textContent?.trim().length ?? 0).toBeGreaterThan(0);
      // Neither the no-sessions empty state's title nor a create-session
      // string leaks into this render — this is a DIFFERENT composed state,
      // never a fallback dressed up as one.
      expect(host.textContent).not.toContain(copy.stream.noSessionsTitle);
      // §7.1: no create affordance inside this state. The composer is the
      // action; a second one here would be the "wall of buttons" it forbids.
      expect(empty?.querySelector("button")).toBeNull();
    } finally {
      act(() => {
        root.unmount();
      });
      host.remove();
    }
  });

  it("gates the composer on failed history and exposes explicit read retry plus New conversation", () => {
    const selected = "sess-failed";
    const retryHistory = vi.fn();
    vi.mocked(useStream).mockReturnValue(fakeStream({
      history: { ...emptyHistory(), state: "failed", error: new Error("read failed") },
      retryHistory,
    }));
    const { host, root } = mount({ status: "ok", sessions: [
      { session_id: selected, profile: "orchestrator", part: null, parent_session_id: null, thread_state: "linked" },
    ], profiles: [] }, selected);
    try {
      expect(host.querySelector("[data-composer]")?.getAttribute("data-disabled-reason"))
        .toBe("history_unavailable");
      expect(host.querySelector("[data-composer-send]")?.getAttribute("aria-disabled")).toBe("true");
      expect(host.querySelector("[data-session-create]")).not.toBeNull();
      act(() => host.querySelector<HTMLButtonElement>("[data-history-retry]")?.click());
      expect(retryHistory).toHaveBeenCalledTimes(1);
    } finally {
      act(() => root.unmount());
      host.remove();
    }
  });

  it("keeps every send path blocked and focus owned through failed and successful retries", () => {
    const selected = "sess-retry";
    const retryHistory = vi.fn();
    const echo = vi.fn();
    let stream = fakeStream({
      history: { ...emptyHistory(), state: "failed", error: new Error("read failed") },
      retryHistory,
      echo,
    });
    vi.mocked(useStream).mockImplementation(() => stream);
    const sessionsDoc: SessionsDocument = { status: "ok", sessions: [
      { session_id: selected, profile: "orchestrator", part: null, parent_session_id: null, thread_state: "linked" },
    ], profiles: [] };
    const { host, root, rerender } = mount(sessionsDoc, selected);
    try {
      const input = host.querySelector<HTMLTextAreaElement>("[data-composer-input]")!;
      act(() => conversationStore.update(selected, conversation => ({
        ...conversation,
        model: modelState,
        modelChecking: false,
        checking: false,
        execution: idleExecution,
        draft: { text: "Draft survives history recovery", revision: 1 },
      })));
      const retry = host.querySelector<HTMLButtonElement>("[data-history-retry]")!;
      retry.focus();
      act(() => retry.click());
      expect(retryHistory).toHaveBeenCalledTimes(1);

      stream = { ...stream, history: { ...stream.history, state: "retrying", error: null } };
      act(rerender);
      expect(host.querySelector("[data-composer]")?.getAttribute("data-disabled-reason"))
        .toBe("history_unavailable");
      expect(host.querySelector("[data-composer-send]")?.getAttribute("aria-disabled")).toBe("true");
      expect(document.activeElement).toBe(host.querySelector("[data-history-retry]"));
      act(() => {
        input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
        host.querySelector("[data-composer]")?.dispatchEvent(
          new Event("submit", { bubbles: true, cancelable: true }),
        );
        host.querySelector<HTMLButtonElement>("[data-composer-send]")?.click();
      });
      expect(echo).not.toHaveBeenCalled();

      stream = {
        ...stream,
        history: { ...stream.history, state: "failed", error: new Error("still unavailable") },
      };
      act(rerender);
      expect(document.activeElement).toBe(host.querySelector("[data-history-retry]"));
      expect(input.value).toBe("Draft survives history recovery");

      act(() => host.querySelector<HTMLButtonElement>("[data-history-retry]")?.click());
      stream = { ...stream, history: { ...stream.history, state: "retrying", error: null } };
      act(rerender);
      stream = { ...stream, history: { ...stream.history, state: "complete", error: null } };
      act(rerender);
      expect(document.activeElement).toBe(input);
      expect(input.value).toBe("Draft survives history recovery");
      expect(host.querySelector("[data-composer]")?.getAttribute("data-disabled-reason"))
        .not.toBe("history_unavailable");
      expect(host.querySelector("[data-composer-send]")?.getAttribute("aria-disabled")).not.toBe("true");
    } finally {
      act(() => root.unmount());
      host.remove();
    }
  });

  it.each([
    ["runtime_unavailable", new WorkspaceError(503, "process_down", "gone")],
    ["unknown_session", new WorkspaceError(404, "unknown_session", "gone")],
  ] as const)("gates the composer on authoritative %s failures", (reason, error) => {
    const selected = `sess-${reason}`;
    vi.mocked(useStream).mockReturnValue(fakeStream({
      history: {
        ...emptyHistory(),
        state: reason === "unknown_session" ? "failed" : "complete",
        error: reason === "unknown_session" ? error : null,
      },
      error,
    }));
    const { host, root } = mount({ status: "ok", sessions: [
      { session_id: selected, profile: "orchestrator", part: null, parent_session_id: null, thread_state: "linked" },
    ], profiles: [] }, selected);
    try {
      expect(host.querySelector("[data-composer]")?.getAttribute("data-disabled-reason")).toBe(reason);
      expect(host.querySelector("[data-composer-send]")?.getAttribute("aria-disabled")).toBe("true");
    } finally {
      act(() => root.unmount());
      host.remove();
    }
  });

  it("does not render the empty-transcript state while the history is still loading", () => {
    const selected = "sess-loading";
    const rows: SessionsDocument["sessions"] = [
      { session_id: selected, profile: "part", part: "bracket", parent_session_id: null, thread_state: "linked" },
    ];
    vi.mocked(useStream).mockReturnValue(
      fakeStream({
        rows: [],
        history: { ...emptyHistory(), state: "loading" },
      }),
    );
    const { host, root } = mount({ status: "ok", sessions: rows, profiles: [] }, selected);
    try {
      expect(host.querySelector("[data-transcript-empty]")).toBeNull();
    } finally {
      act(() => {
        root.unmount();
      });
      host.remove();
    }
  });
});
