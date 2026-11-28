// Opt-in task-scoped dispatch authority. This is not a high-level turn counter.
// Pi 0.80.10 sdk.js sends all ordinary and compaction calls via the session's
// modelRuntime.streamSimple; a private per-session facade wraps that boundary.
import type { ModelRuntime } from "@earendil-works/pi-coding-agent";

export class BoundedTaskGate {
  private sent = 0;
  private terminal = false;
  private readonly started: number;
  constructor(readonly max = 8, readonly dispatchMs = 540_000, private readonly now = () => performance.now()) {
    if (!Number.isSafeInteger(max) || max < 1 || !Number.isFinite(dispatchMs) || dispatchMs <= 0) throw new Error("invalid bounded task policy");
    this.started = now();
  }
  get attempts(): number { return this.sent; }
  get remainingMs(): number { return Math.max(0, this.dispatchMs - (this.now() - this.started)); }
  get stopped(): boolean { return this.terminal; }
  stop(): void { this.terminal = true; }
  admit(): void {
    if (this.terminal || this.remainingMs <= 0 || this.sent >= this.max) {
      this.terminal = true;
      throw new Error("bounded_task_dispatch_denied");
    }
    // Synchronous increment: no await between check and reservation, even if
    // Pi starts parallel continuations/compaction in the same event loop.
    this.sent += 1;
  }
}

/** Isolate a Pi runtime to one bounded session; never mutate a shared runtime. */
export function boundedRuntime(runtime: ModelRuntime, gate: BoundedTaskGate): ModelRuntime {
  const send: ModelRuntime["streamSimple"] = (model, context, options) => {
    // Only two audited implementations: Codex SSE fetch and OpenAI SDK
    // Chat Completions (the latter drives the private loopback tests).
    // Unknown API/transport is refused BEFORE a network request.
    if (model.api !== "openai-codex-responses" && model.api !== "openai-completions") {
      gate.stop();
      throw new Error("bounded_task_unsupported_transport");
    }
    gate.admit();
    return runtime.streamSimple(model, context, { ...options, transport: "sse", maxRetries: 0 });
  };
  return new Proxy(runtime, {
    get(target, key) {
      if (key === "streamSimple") return send;
      // Refuse all other model-send entry points on this facade, including
      // completeSimple/stream/complete. Credential and catalog operations stay
      // delegated normally to the *same* configured ModelRuntime.
      if (key === "stream" || key === "complete" || key === "completeSimple")
        return () => { gate.stop(); throw new Error("bounded_task_unsupported_dispatch"); };
      const value: unknown = Reflect.get(target, key, target);
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
}
