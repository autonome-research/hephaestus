import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ dispose: vi.fn(), frame: vi.fn(), explode: vi.fn(), current: vi.fn(), snapshot: vi.fn(), history: vi.fn() }));
vi.mock("../src/api/physicalRack", () => ({
  verifiedRackCurrent: mocks.current, rackSnapshot: mocks.snapshot, rackHistory: mocks.history,
  verifiedRackFile: async () => new ArrayBuffer(1), rackAction: vi.fn(),
}));
vi.mock("../src/viewport/glb", () => ({ readGlbGeometry: () => ({ mesh_count: 1, solids: [{ label: "node/solid" }] }) }));
vi.mock("../src/viewport/engine", () => ({ NoWebglError: class extends Error {}, ViewportEngine: class {
  resize() {} load = async () => ({ nodes: [1] }); frame = mocks.frame; dispose = mocks.dispose; setExplode = mocks.explode;
} }));
import { PhysicalRack } from "../src/components/stage/PhysicalRack";
const ref = "artifact:physical-assembly:sha256:old";
const snapshot = { rack_id: "synthetic", units: "mm", inputs: { spec: "source-old", references: {}, parts: {} }, instances: [{ id: "node", role: "physical", definition: "node" }], checks: { constraints: [], counts: {}, blocking: [] }, bom: [{ definition: "node", quantity: 1, instance_ids: ["node"] }], class_totals: { node: 1 } };
const history = { total_bytes: 1, exports: [{ op_id: "old", snapshot_ref: ref, historical: false, outputs: [{ path: "rack.renderer.glb", blob: "sha256:old", bytes: 1 }] }] };
const mounts: Array<() => void> = [];
afterEach(() => { for (const close of mounts.splice(0)) close(); vi.useRealTimers(); vi.clearAllMocks(); vi.unstubAllGlobals(); });
const canvas = () => document.querySelector('canvas[aria-label="Whole physical rack, millimetres Z-up"]');
const slider = () => document.querySelector('input[type="range"]') as HTMLInputElement;
async function tick() { await act(async () => { await new Promise(resolve => setTimeout(resolve, 30)); }); }
async function setup() {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  mocks.current.mockResolvedValue({ state: "current", current: { artifact_ref: ref, snapshot, stale: [] } });
  mocks.snapshot.mockImplementation(async () => ({ artifact_ref: ref, snapshot: structuredClone(snapshot), historical: false }));
  mocks.history.mockResolvedValue(history);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, structuralSharing: false } } });
  const host = document.createElement("div"); document.body.append(host);
  const root = createRoot(host);
  act(() => root.render(<QueryClientProvider client={client}><PhysicalRack /></QueryClientProvider>));
  mounts.push(() => { act(() => root.unmount()); host.remove(); client.clear(); });
  await tick(); await tick();
  return { client, host };
}
it("unchanged poll retains the same engine, canvas, explode and fit intent", async () => {
  const { client } = await setup();
  const originalCanvas = canvas(); expect(originalCanvas).not.toBeNull();
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(slider(), "1");
    slider().dispatchEvent(new Event("change", { bubbles: true }));
  });
  const frames = mocks.frame.mock.calls.length;
  for (let i = 0; i < 3; i++) { await act(async () => { await client.refetchQueries(); }); await tick(); }
  expect(canvas()).toBe(originalCanvas);
  expect(slider().value).toBe("1");
  expect(mocks.dispose).not.toHaveBeenCalled();
  expect(mocks.frame).toHaveBeenCalledTimes(frames);
});
it("pinned historical immutable scene and BOM survive TTL and read errors without green", async () => {
  const { client, host } = await setup();
  act(() => Array.from(host.querySelectorAll('button')).find(b => b.textContent === 'Pin package')!.click());
  const originalCanvas = canvas(); expect(originalCanvas).not.toBeNull();
  vi.useFakeTimers();
  mocks.current.mockRejectedValue(new Error("current unavailable"));
  mocks.snapshot.mockRejectedValue(new Error("snapshot unavailable"));
  mocks.history.mockRejectedValue(new Error("history unavailable"));
  await act(async () => { await vi.advanceTimersByTimeAsync(9000); await client.refetchQueries(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(50); });
  await act(async () => { await vi.advanceTimersByTimeAsync(50); });
  expect(host.textContent).toContain("Physical rack · PINNED HISTORICAL");
  expect(host.textContent).toContain("BOM rows");
  expect(canvas()).toBe(originalCanvas);
  expect(host.querySelector('[data-rack-state="current"]')).toBeNull();
  expect(mocks.dispose).not.toHaveBeenCalled();
});
