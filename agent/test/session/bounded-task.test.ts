import { describe, it, expect, afterEach } from "vitest";
import { mkdtempSync, mkdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { defineTool } from "@earendil-works/pi-coding-agent";
import { Type } from "@sinclair/typebox";
import { BoundedTaskGate, boundedRuntime } from "../../src/session/bounded-task.js";
import { FakeModel, createModelRuntime } from "../../src/session/runtime.js";
import { SessionService } from "../../src/session/manager.js";

let cleanup: (() => Promise<void>) | undefined;
afterEach(async () => { await cleanup?.(); cleanup = undefined; });

async function fixture(script: Parameters<typeof FakeModel.start>[0]) {
  const dir = mkdtempSync(path.join(tmpdir(), "heph-bounded-"));
  const agentDir = path.join(dir, "agent"), projectRoot = path.join(dir, "project");
  mkdirSync(agentDir); mkdirSync(projectRoot);
  const fake = await FakeModel.start(script);
  const { runtime } = await createModelRuntime({ providers: [fake.providerSpec()] }, { agentDir });
  const model = runtime.getModel(fake.providerId, fake.modelId);
  if (!model) throw new Error("model missing");
  const inspect = defineTool({ name: "inspect_part", label: "Inspect", description: "test inspection", parameters: Type.Object({}),
    async execute() { return { content: [{ type: "text" as const, text: "inspected" }], details: {} }; } });
  const service = new SessionService({ runtime, model, agentDir, customTools: [inspect] });
  cleanup = async () => { await service.disposeAll(); await fake.close(); rmSync(dir, { recursive: true, force: true }); };
  return { service, fake, projectRoot };
}

describe("ordinary Pi session bounded task over loopback wire", () => {
  it("counts eight continuation dispatches, refuses request nine on the wire, cannot resume, isolates next session", async () => {
    const fx = await fixture(Array.from({ length: 9 }, () => ({ kind: "tool_calls" as const, calls: [{ name: "inspect_part", arguments: {} }] })));
    const a = await fx.service.create({ profile: "part", part: "widget", sessionId: "task-a", projectRoot: fx.projectRoot, boundedTask: true, boundedThinkingLevel: "medium" });
    expect(a.boundedGate?.attempts).toBe(0);
    await a.session.prompt("inspect repeatedly");
    expect(a.boundedGate?.attempts).toBe(8);
    expect(a.boundedGate?.stopped).toBe(true);
    expect(fx.fake.requests).toHaveLength(8); // actual HTTP server received no ninth POST
    await a.session.prompt("another prompt");
    expect(fx.fake.requests).toHaveLength(8);
    await fx.service.dispose("task-a");
    await expect(fx.service.resume({ profile: "part", part: "widget", sessionId: "task-a", projectRoot: fx.projectRoot })).rejects.toThrow("bounded");
    const b = await fx.service.create({ profile: "part", part: "widget", sessionId: "task-b", projectRoot: fx.projectRoot, boundedTask: true, boundedThinkingLevel: "medium" });
    await b.session.prompt("new task");
    expect(b.boundedGate?.attempts).toBeGreaterThan(0);
    expect(fx.fake.requests.length).toBeGreaterThan(8);
  });

  it("no transport retries for a 500; terminal stop and compaction cannot dispatch", async () => {
    const fx = await fixture([{ kind: "error", status: 500, message: "synthetic 500" }]);
    const a = await fx.service.create({ profile: "part", part: "widget", sessionId: "fault", projectRoot: fx.projectRoot, boundedTask: true, boundedThinkingLevel: "medium" });
    await a.session.prompt("a single failing request");
    expect(fx.fake.requests).toHaveLength(1);
    a.boundedGate?.stop();
    await a.session.compact("summarize").catch(() => undefined);
    expect(fx.fake.requests).toHaveLength(1);
  });

  it("missing bounded effort and unsupported API fail closed with no wire send", async () => {
    const fx = await fixture([]);
    await expect(fx.service.create({ profile: "part", part: "widget", sessionId: "missing-level", projectRoot: fx.projectRoot, boundedTask: true })).rejects.toThrow("bounded thinking level required");
    const configured = await createModelRuntime({ providers: [fx.fake.providerSpec()] }, { agentDir: path.join(fx.projectRoot, "empty-auth") });
    const model = configured.runtime.getModel(fx.fake.providerId, fx.fake.modelId);
    if (!model) throw new Error("missing fixture model");
    const gate = new BoundedTaskGate();
    const wrapped = boundedRuntime(configured.runtime, gate);
    expect(() => wrapped.streamSimple({ ...model, api: "unsupported-wire" }, { messages: [] })).toThrow("bounded_task_unsupported_transport");
    expect(fx.fake.requests).toHaveLength(0);
    expect(gate.stopped).toBe(true);
  });

  it("atomic 7-to-8 concurrent admission; monotonic cutoff cannot reset", async () => {
    let clock = 10;
    const g = new BoundedTaskGate(8, 540_000, () => clock);
    for (let i = 0; i < 7; i++) g.admit();
    const outcomes = await Promise.allSettled([Promise.resolve().then(() => g.admit()), Promise.resolve().then(() => g.admit())]);
    expect(outcomes.map(o => o.status).sort()).toEqual(["fulfilled", "rejected"]);
    expect(g.attempts).toBe(8);
    expect(() => g.admit()).toThrow("bounded_task_dispatch_denied");
    const h = new BoundedTaskGate(8, 540_000, () => clock);
    clock += 540_000;
    expect(() => h.admit()).toThrow("bounded_task_dispatch_denied");
    clock = 10;
    expect(() => h.admit()).toThrow("bounded_task_dispatch_denied");
    expect(h.attempts).toBe(0);
  });
});
