// Scripted model chooses the generated check_program tool. The Python peer is
// the actual ToolDispatcher/CadOps; native numbers are computed in containment.
// This proves routing, not autonomous real-model design competence.
import { it, expect } from "vitest";
import { mkdtempSync, mkdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { FakeModel, createModelRuntime } from "../src/session/runtime.js";
import { SessionService } from "../src/session/manager.js";
import { ToolProxy, type ProxyContext } from "../src/tools/proxy.js";
import { buildAllTools } from "../src/tools/registry.js";
import { makeInvocation } from "../src/tools/invocation.js";
import { normalizeLiveEvent } from "../src/session/live.js";
import type { JsonValue } from "../src/framing.js";

const root = process.env.HEPH_NATIVE_TEST_PROJECT;

it.skipIf(!root)("ordinary Pi tool selection -> proxy/schema -> Python dispatch -> native projection", async () => {
  const dir = mkdtempSync(path.join(tmpdir(), "heph-native-agent-"));
  const agentDir = path.join(dir, "agent");
  mkdirSync(agentDir);
  const fake = await FakeModel.start([
    { kind: "tool_calls", calls: [{ name: "check_program", arguments: {}, id: "native-call" }] },
    { kind: "text", chunks: ["checked"] },
  ]);
  const { runtime } = await createModelRuntime({ providers: [fake.providerSpec()] }, { agentDir });
  const model = runtime.getModel(fake.providerId, fake.modelId);
  if (!model || !root) throw new Error("missing test model/project");
  let dispatched = 0;
  const proxy = new ToolProxy((method, params, timeoutMs) => new Promise<JsonValue>((resolve, reject) => {
    if (method !== "py.tool_dispatch" || params.tool !== "check_program" || timeoutMs !== 135_000) {
      reject(new Error("wrong native tool dispatch/deadline")); return;
    }
    dispatched++;
    const script = fileURLToPath(new URL("./native_dispatch.py", import.meta.url));
    const child = spawn(process.env.HEPH_NATIVE_TEST_PYTHON ?? "/usr/bin/false", ["-B", script, root], {
      stdio: ["pipe", "pipe", "pipe"], env: process.env,
    });
    const out: Buffer[] = []; let bytes = 0;
    child.stdout.on("data", (chunk: Buffer) => {
      bytes += chunk.length;
      if (bytes > 65536) child.kill(); else out.push(chunk);
    });
    child.stderr.resume(); // no parser/native diagnostics in a result
    child.on("error", reject);
    child.on("close", (code) => {
      if (code !== 0 || bytes > 65536) { reject(new Error("Python tool dispatch unavailable")); return; }
      try { resolve(JSON.parse(Buffer.concat(out).toString("utf8")) as JsonValue); }
      catch { reject(new Error("invalid Python tool result")); }
    });
    child.stdin.end(JSON.stringify(params));
  }));
  const ctx = (id: string): ProxyContext => ({
    sessionId: "native-session", runId: "native-run",
    invocation: makeInvocation({ sessionId: "native-session", entryId: "native-entry", ordinal: 0, providerCallId: id }),
  });
  const service = new SessionService({ runtime, agentDir, model,
    customTools: buildAllTools({ proxy, resolveContext: ctx }) });
  try {
    const managed = await service.create({ profile: "orchestrator", projectRoot: root,
      sessionId: "native-session" });
    let seq = 0;
    const events: ReturnType<typeof normalizeLiveEvent> = [];
    managed.session.subscribe((event) => events.push(...normalizeLiveEvent(event, "native-run", () => seq++)));
    await managed.session.prompt("Check the synthetic CAM program.");
    expect(dispatched).toBe(1);
    const results = events.filter((event) => event.kind === "tool_result");
    expect(results).toHaveLength(1);
    expect(results[0]?.payload).toMatchObject({ toolName: "check_program", isError: false });
    const text = String((results[0]?.payload as { text?: string })?.text ?? "");
    expect(text).toContain("3521.460183660255");
    expect(text).toContain("474726d945972bc3844055f6bee1af41b59aa343337346396ca75f5460feb760");
    expect(text).not.toContain("native_check_unavailable");
  } finally {
    await service.disposeAll(); await fake.close();
    rmSync(dir, { recursive: true, force: true });
  }
}, 170_000);
