import { describe, it, expect } from "vitest";
import http from "node:http";
import { ModelRuntime } from "@earendil-works/pi-coding-agent";
import { BoundedTaskGate, boundedRuntime } from "../../src/session/bounded-task.js";

// Scripted private wire server only: not a provider probe or a model response.
describe("pinned Pi Codex SSE adapter with a synthetic, local provider declaration", () => {
  it("forces SSE, suppresses transport retries, and never sends POST nine", async () => {
    let posts = 0;
    const server = http.createServer((_req, res) => {
      posts++;
      res.writeHead(500, { "content-type": "application/json" });
      res.end(JSON.stringify({ error: { message: "fixture unavailable" } }));
    });
    await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
    const addr = server.address();
    if (!addr || typeof addr === "string") throw new Error("no loopback listener");
    try {
      const runtime = await ModelRuntime.create({ modelsPath: null, allowModelNetwork: false });
      const account = Buffer.from(JSON.stringify({ "https://api.openai.com/auth": { chatgpt_account_id: "synthetic-account" } })).toString("base64url");
      runtime.registerProvider("synthetic-codex-loopback", {
        name: "Synthetic Codex wire only", api: "openai-codex-responses", baseUrl: `http://127.0.0.1:${addr.port}`,
        apiKey: `synthetic.${account}.fixture`,
        models: [{ id: "synthetic-wire", name: "synthetic", reasoning: true, input: ["text"],
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 128000, maxTokens: 4096 }],
      });
      const model = runtime.getModel("synthetic-codex-loopback", "synthetic-wire");
      if (!model) throw new Error("synthetic model missing");
      const gate = new BoundedTaskGate();
      const wrapped = boundedRuntime(runtime, gate);
      const context = { messages: [{ role: "user" as const, content: [{ type: "text" as const, text: "fixture" }], timestamp: Date.now() }] };
      for (let i = 0; i < 7; i++) {
        await wrapped.streamSimple(model, context, { transport: "auto", maxRetries: 4 }).result();
        expect(posts).toBe(i + 1);
      }
      const parallel = await Promise.allSettled([
        Promise.resolve().then(() => wrapped.streamSimple(model, context, { transport: "auto", maxRetries: 4 }).result()),
        Promise.resolve().then(() => wrapped.streamSimple(model, context, { transport: "auto", maxRetries: 4 }).result()),
      ]);
      expect(parallel.map(item => item.status).sort()).toEqual(["fulfilled", "rejected"]);
      expect(posts).toBe(8);
      expect(() => wrapped.streamSimple(model, context, { transport: "auto" })).toThrow("bounded_task_dispatch_denied");
      expect(posts).toBe(8);
      expect(gate.attempts).toBe(8);
      expect(gate.stopped).toBe(true);
    } finally {
      server.closeAllConnections();
      await new Promise<void>(resolve => server.close(() => resolve()));
    }
  });
});
