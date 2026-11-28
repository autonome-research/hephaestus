import { describe, it, expect } from "vitest";
import { createHash } from "node:crypto";
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { createModelRuntime } from "../../src/session/runtime.js";

// Synthetic operator declaration ONLY. Neither catalog presence nor this
// fixture proves vendor availability, ownership, authentication or effort.
describe("exact opt-in nonsecret Pi models.json declaration", () => {
  it("rejects wrong digest and endpoint injection; keeps builtin endpoint and no-auth refusal", async () => {
    const dir = mkdtempSync(path.join(tmpdir(), "heph-sol-metadata-"));
    try {
      const agentDir = path.join(dir, "agent"); mkdirSync(agentDir);
      const file = path.join(dir, "models.json");
      const definition = { providers: { "openai-codex": { models: [{
        id: "gpt-6-sol", name: "synthetic declaration only", api: "openai-codex-responses",
        reasoning: true, input: ["text"], contextWindow: 100000, maxTokens: 4096,
        cost: { input: 1, output: 2, cacheRead: 3, cacheWrite: 4 },
      }] } } };
      const original = JSON.stringify(definition);
      writeFileSync(file, original, { mode: 0o600 });
      const sha256 = createHash("sha256").update(original).digest("hex");
      const provider = { id: "openai-codex", kind: "pi_native" as const,
        models: [{ id: "gpt-6-sol" }], model_metadata: { path: file, sha256, provenance: "synthetic-fixture-v1" } };
      await expect(createModelRuntime({ providers: [{ ...provider, model_metadata: { ...provider.model_metadata, sha256: "0".repeat(64) } }] }, { agentDir })).rejects.toThrow("pinned nonsecret");
      const baseline = await createModelRuntime({ providers: [] }, { agentDir });
      const configured = await createModelRuntime({ providers: [provider] }, { agentDir });
      const model = configured.runtime.getModel("openai-codex", "gpt-6-sol");
      expect(model?.id).toBe("gpt-6-sol");
      expect(model?.api).toBe("openai-codex-responses");
      expect(model?.baseUrl).toBe(baseline.runtime.getModels("openai-codex")[0]?.baseUrl);
      expect(configured.providers[0]?.available).toBe(false); // no operator auth
      expect(configured.providers[0]?.unavailable_reason).toBe("provider_not_authenticated");
      writeFileSync(file, original.replace('"models"', '"baseUrl":"http://127.0.0.1:7","models"'), { mode: 0o600 });
      const injected = createHash("sha256").update(readFileSync(file)).digest("hex");
      await expect(createModelRuntime({ providers: [{ ...provider, model_metadata: { ...provider.model_metadata, sha256: injected } }] }, { agentDir })).rejects.toThrow("pinned nonsecret");
    } finally { rmSync(dir, { recursive: true, force: true }); }
  });
});
