// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
//
// Component tests for the recorded-CAM inspector subsection
// (`src/components/inspector/CamStatusPanel.tsx`, backend `API-CONTRACT.md`).
//
// THE FIXTURE IS FABRICATED, AND SAYS SO. `fixtures/cam_status_synthetic.json`
// is the backend's deliberately fabricated component-test specimen
// (`backend/SYNTHETIC-STATUS.json`): an `unknown` status with NO real
// projection behind it and no measured numbers that ever touched a native
// run. It is used here ONLY as fake props for the panel; it is never served
// as data and never presented as real measured evidence. The other statuses
// are derived in-test by renaming fields of the same fake specimen.
//
// What is asserted:
// * each of the five server statuses renders its own distinct badge state and
//   NONE of them is `pass` — this endpoint can never report a current
//   verified clean result, so green must be unrepresentable;
// * exact server facts (epoch, setup declaration, scene, coverage, sampled
//   metrics, reasons) render with `data-source` naming the wire path and
//   `data-value` equal to the server's own value — nothing recomputed;
// * stale/refused/partial/unknown stay distinct, a missing setup renders
//   `not_checked`/`not_in_projection` by name, and `not_checked` with an
//   empty setup list is a named absence, not an empty success;
// * loading and error states of the query wrapper render as loading and as a
//   named refusal — never as a fabricated status;
// * no manufacturing-safe language: the only "certification" on the page is
//   the scope disclaimer saying this is NOT one.

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import type { ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import camSyntheticJson from "./fixtures/cam_status_synthetic.json";

import { CamStatusPanel, CamStatusView } from "../src/components/inspector/CamStatusPanel";
import { keys } from "../src/api/queries";
import { refreshAfterTurn } from "../src/api/refresh";
import { TOKEN_STORAGE_KEY } from "../src/api/token";
import type { CamSetupRow, CamStatusDocument } from "../src/api/types";

// The fake specimen, asserted against the wire type it is read through.
const synthetic = camSyntheticJson as CamStatusDocument;

const SCOPE = "sampled_native_cam_not_manufacturing_certification";

/** Fabricated per-status variants of the same fake specimen (test props only). */
function variant(overrides: Partial<CamStatusDocument>, row?: Partial<CamSetupRow>): CamStatusDocument {
  const baseRow = synthetic.setups[0] as CamSetupRow;
  return {
    ...synthetic,
    ...overrides,
    setups: [{ ...baseRow, ...row }],
  };
}

const NOT_CHECKED: CamStatusDocument = {
  status: "not_checked",
  reason: "no_full_program_projection",
  partial: false,
  scope: SCOPE,
  setups: [],
};

const UNKNOWN = variant({ status: "unknown", reason: "native_identity_not_verified_on_get" });

const STALE = variant(
  { status: "stale", reason: "input_epoch_changed" },
  { status: "stale", reason: "input_epoch_changed", stale_inputs: ["declarations:setup"] },
);

const REFUSED = variant(
  { status: "refused", reason: "recorded_refusal" },
  {
    status: "refused",
    reason: "recorded_refusal",
    measurement_state: "unresolvable",
    refusal_reasons: ["native_capability_unavailable"],
  },
);

const PARTIAL_ROW: CamSetupRow = {
  ...(synthetic.setups[0] as CamSetupRow),
  status: "partial",
  reason: "incomplete_measurement",
  program_sha256: null,
};
const PARTIAL: CamStatusDocument = {
  ...synthetic,
  status: "partial",
  reason: "incomplete_measurement",
  partial: true,
  setups: [
    PARTIAL_ROW,
    {
      setup: "missing-setup",
      status: "not_checked",
      reason: "not_in_projection",
      measurement_state: null,
      stale_inputs: [],
      scope: SCOPE,
    },
  ],
};

/** Render one panel to a detached document fragment and query it. */
function render(element: ReactElement): HTMLElement {
  const host = document.createElement("div");
  host.innerHTML = renderToStaticMarkup(element);
  return host;
}

/** No manufacturing-safe reading: the only certification named is the disclaimer. */
function expectNoFalseGreen(host: HTMLElement): void {
  expect(host.querySelector('[data-badge="pass"]')).toBeNull();
  const text = (host.textContent ?? "").toLowerCase();
  expect(text).not.toMatch(/safe to (machine|manufacture|cut)|manufacturing safe|certified/);
  const certification = text.match(/certification/g) ?? [];
  expect(certification.length).toBe(1); // the scope disclaimer alone
}

describe("CamStatusView statuses", () => {
  it("renders each server status as its own distinct badge, none green", () => {
    const seen = new Map<string, string | null>();
    for (const doc of [NOT_CHECKED, UNKNOWN, STALE, REFUSED, PARTIAL]) {
      const host = render(<CamStatusView status={doc} />);
      const badge = host.querySelector("[data-cam-overall-status]");
      expect(badge?.getAttribute("data-cam-overall-status")).toBe(doc.status);
      seen.set(doc.status, badge?.getAttribute("data-badge") ?? null);
      expectNoFalseGreen(host);
    }
    // Five statuses, five distinct badge states: no two CAM statuses share a
    // colour or an icon, and the closed mapping leaves no room for `pass`.
    expect(new Set(seen.values()).size).toBe(5);
    expect([...seen.values()]).not.toContain("pass");
  });

  it("not_checked with an empty setup list is a named absence, not an empty success", () => {
    const host = render(<CamStatusView status={NOT_CHECKED} />);
    expect(host.querySelector("[data-cam-setups]")).toBeNull();
    expect(host.querySelector('[data-source="cam.status.status"]')?.getAttribute("data-value")).toBe(
      "not_checked",
    );
    expect(host.querySelector('[data-source="cam.status.reason"]')?.getAttribute("data-value")).toBe(
      "no_full_program_projection",
    );
    expect(host.textContent).toContain("Not checked");
  });

  it("unknown stays unknown even when historical verdicts read clean", () => {
    const host = render(<CamStatusView status={UNKNOWN} />);
    expect(host.querySelector("[data-cam-overall-status]")?.getAttribute("data-badge")).toBe("info");
    // The historical coverage/collision verdicts render as recorded facts…
    expect(
      host.querySelector('[data-source="cam.status.setups[].coverage.verdict"]')?.getAttribute("data-value"),
    ).toBe("covered");
    expect(
      host.querySelector('[data-source="cam.status.setups[].collision.verdict"]')?.getAttribute("data-value"),
    ).toBe("no_collision_at_samples_in_declared_scene");
    // …and they still do not lift the row or the document to green.
    expect(host.querySelector("[data-cam-status]")?.getAttribute("data-badge")).toBe("info");
    expect(
      host.querySelector('[data-source="cam.status.setups[].measurement_state"]')?.getAttribute("data-value"),
    ).toBe("checked");
  });

  it("stale renders the changed inputs by name and labels evidence historical", () => {
    const host = render(<CamStatusView status={STALE} />);
    expect(host.querySelector("[data-cam-overall-status]")?.getAttribute("data-badge")).toBe("dirty");
    expect(
      host.querySelector('[data-source="cam.status.setups[].stale_inputs[]"]')?.getAttribute("data-value"),
    ).toBe("declarations:setup");
    expect(host.textContent).toContain("historical");
  });

  it("refused renders the recorded refusal reason", () => {
    const host = render(<CamStatusView status={REFUSED} />);
    expect(host.querySelector("[data-cam-overall-status]")?.getAttribute("data-badge")).toBe("error");
    expect(
      host.querySelector('[data-source="cam.status.setups[].refusal_reasons[]"]')?.getAttribute("data-value"),
    ).toBe("native_capability_unavailable");
  });

  it("partial renders partial and names the setup missing from the projection", () => {
    const host = render(<CamStatusView status={PARTIAL} />);
    expect(host.querySelector("[data-cam-overall-status]")?.getAttribute("data-badge")).toBe("fail");
    expect(host.querySelector('[data-source="cam.status.partial"]')?.getAttribute("data-value")).toBe("true");
    const missing = host.querySelector('[data-cam-setup="missing-setup"]');
    expect(missing?.querySelector("[data-cam-status]")?.getAttribute("data-cam-status")).toBe("not_checked");
    expect(
      missing?.querySelector('[data-source="cam.status.setups[].reason"]')?.getAttribute("data-value"),
    ).toBe("not_in_projection");
  });
});

describe("CamStatusView provenance and sampled facts", () => {
  it("renders exact server values at their wire paths", () => {
    const host = render(<CamStatusView status={UNKNOWN} />);
    const at = "cam.status.setups[]";
    const expectations: ReadonlyArray<readonly [string, string]> = [
      [`${at}.setup`, "fixture-only"],
      [`${at}.setup_declaration.stock_id`, "stock"],
      [`${at}.setup_declaration.fixture_id`, "fixture"],
      [`${at}.setup_declaration.wcs_id`, "wcs"],
      [`${at}.setup_declaration.spindle_axis`, "+Z"],
      [`${at}.setup_declaration.wcs.code`, "G54"],
      [`${at}.epoch.generations[]`, "1"],
      [`${at}.operations[].op`, "drill"],
      [`${at}.operations[].samples`, "10"],
      [`${at}.coverage.items[].tag`, "fixture:hole"],
      [`${at}.round_trip.moves`, "3"],
      [`${at}.round_trip.parsed_moves`, "3"],
      [`${at}.simulation.iou`, "0.998"],
      [`${at}.simulation.samples_evaluated`, "10"],
      [`${at}.simulation.min_resolvable_mm3`, "0.2"],
      [`${at}.simulation_budgets.gouge_budget_mm3`, "1.5"],
      [`${at}.collision.samples_evaluated`, "10"],
      [`${at}.collision.scene[]`, "fixture:clamp"],
      [`${at}.collision.checked_bodies[]`, "shank"],
    ];
    for (const [source, value] of expectations) {
      const fact = host.querySelector(`[data-source="${source}"]`);
      expect(fact, source).not.toBeNull();
      expect(fact?.getAttribute("data-value"), source).toBe(value);
    }
    // Both explicitly-not-checked bodies render, by name.
    const notChecked = [...host.querySelectorAll('[data-source="cam.status.setups[].collision.not_checked[]"]')].map(
      (node) => node.getAttribute("data-value"),
    );
    expect(notChecked).toEqual(["spindle_nose", "machine_column"]);
    // The scope line is the server's own scope value, rendered as the
    // required disclaimer copy.
    expect(host.querySelector('[data-source="cam.status.scope"]')?.getAttribute("data-value")).toBe(SCOPE);
    expect(host.textContent).toContain("not manufacturing certification");
  });

  it("spells out both assumption booleans and separates unavailable lists from recorded empty lists", () => {
    const base = synthetic.setups[0] as CamSetupRow;
    for (const assumed of [true, false]) {
      const row: CamSetupRow = {
        ...base,
        setup_declaration: { ...base.setup_declaration!, assumed },
        operations: null,
        coverage: { ...base.coverage!, uncovered: null, occlusions: [] },
        collision: { ...base.collision!, not_checked: null, checked_bodies: [] },
        collision_events: null,
        refusal_reasons: null,
        finding_reasons: [],
      };
      const host = render(<CamStatusView status={variant({ status: "partial", partial: true }, row)} />);
      const fact = host.querySelector('[data-source="cam.status.setups[].setup_declaration.assumed"]');
      expect(fact?.textContent).toBe(String(assumed));
      expect(fact?.getAttribute("data-value")).toBe(String(assumed));
      expect(host.querySelector('[data-cam-provenance]')?.textContent).toMatch(/Operations: unavailable/);
      expect(host.querySelector('[data-cam-provenance]')?.textContent).toMatch(/Uncovered: unavailable/);
      expect(host.querySelector('[data-cam-provenance]')?.textContent).toMatch(/Explicitly not checked: unavailable/);
      expect(host.querySelector('[data-cam-provenance]')?.textContent).toMatch(/Collision events at samples.*unavailable/s);
      expect(host.querySelector('[data-cam-provenance]')?.textContent).toMatch(/Recorded finding reasons.*none recorded/s);
      expectNoFalseGreen(host);
    }
  });

  it("renders null optional facts as unavailable, never as an empty pass", () => {
    const host = render(<CamStatusView status={UNKNOWN} />);
    // The fake specimen carries null program_sha256 / native_toolchain /
    // source_artifact_ref: each renders with an empty data-value and a visible
    // "unavailable", not a silent gap.
    for (const source of [
      "cam.status.setups[].program_sha256",
      "cam.status.setups[].native_toolchain",
      "cam.status.setups[].source_artifact_ref",
    ]) {
      const fact = host.querySelector(`[data-source="${source}"]`);
      expect(fact, source).not.toBeNull();
      expect(fact?.getAttribute("data-value")).toBe("");
      expect(fact?.textContent).toBe("unavailable");
    }
  });
});

describe("CamStatusPanel query states", () => {
  let root: Root | null = null;
  let host: HTMLElement | null = null;

  function mount(client: QueryClient): void {
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    act(() => {
      root?.render(
        <QueryClientProvider client={client}>
          <CamStatusPanel />
        </QueryClientProvider>,
      );
    });
  }

  afterEach(() => {
    act(() => root?.unmount());
    host?.remove();
    root = null;
    host = null;
    window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
  });

  it("loading renders as loading and never fabricates an empty success", async () => {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, "disposable-test-token");
    // A fetch that never settles: the panel must stay in its loading state.
    vi.stubGlobal("fetch", () => new Promise<Response>(() => {}));
    mount(new QueryClient({ defaultOptions: { queries: { retry: false } } }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(host?.querySelector("[data-cam-overall-status]")).toBeNull();
    expect(host?.querySelector("[data-cam-setups]")).toBeNull();
    expect(host?.textContent).not.toContain("Not checked");
    expect(host?.textContent?.toLowerCase()).toContain("loading");
  });

  it("a refused read renders the named refusal, not a status", async () => {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, "disposable-test-token");
    vi.stubGlobal(
      "fetch",
      async () =>
        new Response(
          JSON.stringify({ status: "error", reason: "unauthorized", message: "bad token" }),
          { status: 401, headers: { "content-type": "application/json" } },
        ),
    );
    mount(new QueryClient({ defaultOptions: { queries: { retry: false } } }));
    for (let i = 0; i < 50 && !(host?.textContent ?? "").includes("unauthorized"); i += 1) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
    }
    expect(host?.textContent).toContain("unauthorized");
    expect(host?.querySelector("[data-cam-overall-status]")).toBeNull();
    expect(host?.querySelector('[data-badge="pass"]')).toBeNull();
  });

  it("an agent-turn refresh replaces the mounted CAM document from the server without remounting", async () => {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, "disposable-test-token");
    let changed = false;
    let camReads = 0;
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path.endsWith("/api/v1/cam/status")) {
        camReads += 1;
        return new Response(JSON.stringify(changed ? STALE : UNKNOWN), {
          headers: { "content-type": "application/json" },
        });
      }
      if (path.endsWith("/api/v1/parts")) {
        return new Response(JSON.stringify({ parts: [] }), {
          headers: { "content-type": "application/json" },
        });
      }
      throw new Error(`unexpected query: ${path}`);
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    mount(client);
    for (let i = 0; i < 50 && host?.querySelector("[data-cam-overall-status]") === null; i += 1) {
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
    }
    expect(camReads).toBe(1);
    expect(host?.querySelector("[data-cam-overall-status]")?.getAttribute("data-cam-overall-status")).toBe("unknown");
    changed = true;
    act(() => refreshAfterTurn(client, null));
    for (let i = 0; i < 50 && host?.querySelector("[data-cam-overall-status]")?.getAttribute("data-cam-overall-status") !== "stale"; i += 1) {
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
    }
    expect(camReads).toBeGreaterThanOrEqual(2);
    expect(host?.querySelector("[data-cam-overall-status]")?.getAttribute("data-cam-overall-status")).toBe("stale");
    expect(client.getQueryData(keys.camStatus())).toEqual(STALE);
    client.clear();
  });

  it("the hook reads GET /api/v1/cam/status and renders the document it is given", async () => {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, "disposable-test-token");
    const calls: string[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      calls.push(String(input));
      return new Response(JSON.stringify(synthetic), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    mount(client);
    for (let i = 0; i < 50 && host?.querySelector("[data-cam-overall-status]") === null; i += 1) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
    }
    expect(calls.some((url) => url.endsWith("/api/v1/cam/status"))).toBe(true);
    expect(host?.querySelector("[data-cam-overall-status]")?.getAttribute("data-cam-overall-status")).toBe(
      "unknown",
    );
    // The rendered document is exactly what was cached under the one key.
    expect(client.getQueryData(keys.camStatus())).toEqual(synthetic);
  });
});
