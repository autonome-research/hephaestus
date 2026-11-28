import { describe, expect, it, vi } from "vitest";
import type { RackCurrent, RackSnapshot } from "../src/api/physicalRack";

const api = vi.hoisted(() => ({ json: vi.fn() }));
vi.mock("../src/api/client", () => ({ apiJson: api.json }));
import { verifiedRackCurrent } from "../src/api/physicalRack";

const old: RackCurrent = { status: "ok", state: "current", current: {
  artifact_ref: "artifact:physical-assembly:sha256:old",
  stale: [], snapshot: { inputs: { spec: "old" } } as RackSnapshot,
} };

describe("rack foreground reply eligibility", () => {
  it("does not promote a delayed old reply after a newer stale read", async () => {
    const stale = { ...old, state: "stale" as const, current: { ...old.current!, stale: ["source changed"] } };
    api.json.mockResolvedValueOnce(old).mockResolvedValueOnce(stale);
    expect((await verifiedRackCurrent()).state).toBe("stale");
    expect(api.json).toHaveBeenCalledTimes(2);
  });
  it("fails closed on a changed source revision even if geometry ref is equal", async () => {
    const moved = { ...old, current: { ...old.current!, snapshot: { ...old.current!.snapshot, inputs: {
      ...old.current!.snapshot.inputs, spec: "new"
    } } } };
    api.json.mockResolvedValueOnce(old).mockResolvedValueOnce(moved);
    expect((await verifiedRackCurrent()).state).toBe("stale");
  });
  it("does not repeat a verified non-current read or retry errors", async () => {
    api.json.mockResolvedValueOnce({ status: "ok", state: "not_evaluated", current: null });
    expect((await verifiedRackCurrent()).state).toBe("not_evaluated");
    api.json.mockRejectedValueOnce(new Error("read failed"));
    await expect(verifiedRackCurrent()).rejects.toThrow("read failed");
  });
});
