// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
// Synthetic read responses only; no real project or provider.
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChecksPanel } from "../src/components/inspector/ChecksPanel";
import { ArtifactPin } from "../src/components/ArtifactPin";
import { useVerifiedBuild, keys } from "../src/api/queries";
import { workspaceStore } from "../src/state/react";
import { TOKEN_STORAGE_KEY } from "../src/api/token";
import { DEFAULT_STATE } from "../src/state/workspace";
import type { BuildDocument, ChecksDocument } from "../src/api/types";

const old = "artifact:build:sha256:old";
const newer = "artifact:build:sha256:new";
const build = (ref = old, stale = false): BuildDocument => ({ status: "ok", current: true, stale, artifact_ref: ref, geometry_count: 1, geometries: [] });
const report: ChecksDocument = { status: "ok", part: "handle", report: { input_identity: "snapshot-a", part: "handle", check_set_generation: 1, check_bundle_ref: "fixture", project_snapshot_ref: null, motion_generations: null, file_hashes: {}, checks: {} }, badges: { fit: "pass" } };
const mounts: Array<() => void> = [];
afterEach(() => { for (const close of mounts.splice(0)) close(); workspaceStore.reset(DEFAULT_STATE); vi.restoreAllMocks(); vi.unstubAllGlobals(); window.sessionStorage.removeItem(TOKEN_STORAGE_KEY); });

function Screen() {
  const { query, verified } = useVerifiedBuild("handle");
  return <><ArtifactPin build={query.data} freshnessVerified={verified} /><ChecksPanel /></>;
}
async function tick() { await act(async () => { await new Promise(resolve => setTimeout(resolve, 25)); }); }
function mount(client: QueryClient) {
  const host = document.createElement("div"); document.body.append(host);
  const root = createRoot(host);
  act(() => root.render(<QueryClientProvider client={client}><Screen /></QueryClientProvider>));
  mounts.push(() => { act(() => root.unmount()); host.remove(); client.clear(); });
  return host;
}

describe("project-wide input authority", () => {
  for (const change of ["other-source-stale", "other-build-fresh", "check-declaration"]) {
    it(`invalidates retained green for ${change} while handle geometry stays fresh`, async () => {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, "disposable-test-token");
      workspaceStore.reset({ ...DEFAULT_STATE, part: "handle", artifact_ref: old, pin_mode: "pinned" });
      let identity = "snapshot-a"; let fresh = true;
      vi.stubGlobal("fetch", vi.fn(async (url: string) => {
        if (url.endsWith("/build")) return Response.json(build());
        if (url.endsWith("/checks/inputs")) return Response.json({ identity, fresh });
        if (url.includes("/checks")) return Response.json({ ...report, report: { ...report.report, input_identity: identity }, badges: { fit: identity === "snapshot-a" ? "pass" : "fail" } });
        throw Error(`unexpected read ${url}`);
      }));
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const host = mount(client); await tick(); await tick();
      expect(host.querySelector('[data-badge="pass"]')).not.toBeNull();
      identity = "snapshot-b"; fresh = change !== "other-source-stale";
      await act(async () => { await client.invalidateQueries({ queryKey: ["checks", "inputs"] }); });
      await tick(); await tick();
      expect(host.querySelector('[data-badge="pass"]')).toBeNull();
      if (fresh) expect(host.querySelector('[data-badge="fail"]')).not.toBeNull();
      expect(host.querySelector('[data-build-state="current"]')).not.toBeNull();
      expect(host.querySelector('[data-pin-state="held"]')).not.toBeNull();
    });
  }
});

describe("project report races", () => {
  it("does not restart slow geometry on identity polls; a late old report cannot repaint or cross a part switch", async () => {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, "disposable-test-token");
    workspaceStore.reset({ ...DEFAULT_STATE, part: "handle", artifact_ref: old, pin_mode: "pinned" });
    let identity = "snapshot-a"; let reads = 0; let release!: () => void;
    let offline = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.endsWith("/build")) return Response.json(build());
      if (url.endsWith("/checks/inputs")) {
        if (offline) throw Error("input read failed");
        return Response.json({ identity, fresh: true });
      }
      if (url.endsWith("/checks")) {
        reads++;
        if (reads === 1) { await new Promise<void>(resolve => { release = resolve; }); return Response.json(report); }
        return Response.json({ ...report, report: { ...report.report, input_identity: identity }, badges: { fit: "fail" } });
      }
      throw Error(`unexpected read ${url}`);
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const host = mount(client); await tick(); await tick();
    expect(reads).toBe(1);
    for (let i = 0; i < 3; i++) {
      await act(async () => { await client.invalidateQueries({ queryKey: ["checks", "inputs"] }); }); await tick();
    }
    expect(reads).toBe(1);
    identity = "snapshot-b";
    await act(async () => { await client.invalidateQueries({ queryKey: ["checks", "inputs"] }); }); await tick(); await tick();
    expect(host.querySelector('[data-badge="fail"]')).not.toBeNull();
    release(); await tick();
    expect(host.querySelector('[data-badge="pass"]')).toBeNull();
    offline = true;
    await act(async () => { await client.invalidateQueries({ queryKey: ["checks", "inputs"] }); }); await tick();
    expect(host.querySelector('[data-badge]')).toBeNull();
    act(() => workspaceStore.reset({ ...DEFAULT_STATE, part: "socket", artifact_ref: old, pin_mode: "pinned" })); await tick();
    expect(host.querySelector('[data-badge="pass"]')).toBeNull();
    expect(host.querySelector('[data-pin-state="held"]')).not.toBeNull();
  });

  it("rejects a report measured for a different snapshot than the requested identity", async () => {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, "disposable-test-token");
    workspaceStore.reset({ ...DEFAULT_STATE, part: "handle" });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.endsWith("/build")) return Response.json(build());
      if (url.endsWith("/checks/inputs")) return Response.json({ identity: "snapshot-b", fresh: true });
      return Response.json(report);
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const host = mount(client); await tick(); await tick();
    expect(host.querySelector('[data-badge="pass"]')).toBeNull();
    expect(host.textContent).toContain("inputs changed");
  });
});

describe("current read freshness", () => {
  it("keeps history held but suppresses old green checks on edit and error; new build reruns checks", async () => {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, "disposable-test-token");
    workspaceStore.reset({ ...DEFAULT_STATE, part: "handle", artifact_ref: old, pin_mode: "pinned" });
    let live = build(); let offline = false; let checkReads = 0;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.endsWith("/build")) {
        if (offline) throw Error("offline");
        return new Response(JSON.stringify(live), { status: 200 });
      }
      if (url.endsWith("/checks/inputs")) return Response.json({ identity: "snapshot-a", fresh: true });
      if (url.endsWith("/checks")) { checkReads++; return new Response(JSON.stringify(report), { status: 200 }); }
      throw Error(`unexpected read ${url}`);
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const host = mount(client); await tick(); await tick();
    expect(host.querySelector('[data-badge="pass"]')).not.toBeNull();
    expect(host.querySelector('[data-build-state="current"]')).not.toBeNull();
    live = build(old, true);
    await act(async () => { await client.invalidateQueries({ queryKey: keys.build("handle") }); }); await tick();
    expect(host.querySelector('[data-badge="pass"]')).toBeNull();
    expect(host.querySelector('[data-build-state="current"]')).toBeNull();
    expect(host.querySelector('[data-pin-state="held"]')).not.toBeNull();
    live = build(newer);
    await act(async () => { await client.invalidateQueries({ queryKey: keys.build("handle") }); }); await tick(); await tick();
    expect(host.querySelector('[data-badge="pass"]')).not.toBeNull();
    expect(checkReads).toBeGreaterThanOrEqual(2);
    offline = true;
    await act(async () => { await client.invalidateQueries({ queryKey: keys.build("handle") }); }); await tick();
    expect(host.querySelector('[data-badge="pass"]')).toBeNull();
    expect(host.querySelector('[data-build-state="current"]')).toBeNull();
    expect(host.querySelector('[data-pin-state="held"]')).not.toBeNull();
  });

  it("never paints a previous green result during a late read; later stale result cannot restore it", async () => {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, "disposable-test-token");
    workspaceStore.reset({ ...DEFAULT_STATE, part: "handle", artifact_ref: old, pin_mode: "pinned" });
    let live = build(); let release: (() => void) | null = null; let delay = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.endsWith("/build")) {
        if (delay) await new Promise<void>(resolve => { release = resolve; });
        return new Response(JSON.stringify(live), { status: 200 });
      }
      if (url.endsWith("/checks/inputs")) return Response.json({ identity: "snapshot-a", fresh: true });
      if (url.endsWith("/checks")) return new Response(JSON.stringify(report), { status: 200 });
      throw Error(`unexpected read ${url}`);
    }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const host = mount(client); await tick(); await tick();
    expect(host.querySelector('[data-badge="pass"]')).not.toBeNull();
    delay = true; live = build(old, true);
    const pending = client.invalidateQueries({ queryKey: keys.build("handle") }); await tick();
    expect(release).not.toBeNull();
    expect(host.querySelector('[data-badge="pass"]')).toBeNull();
    expect(host.querySelector('[data-build-state="current"]')).toBeNull();
    (release as unknown as () => void)(); await act(async () => { await pending; }); await tick();
    expect(host.querySelector('[data-badge="pass"]')).toBeNull();
    expect(host.querySelector('[data-pin-state="held"]')).not.toBeNull();
  });
});
