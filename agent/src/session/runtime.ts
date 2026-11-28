// App-owned Pi ModelRuntime + the scripted FakeModel provider used by tests.
//
// The supervisor sends `runtime.configure {providers, credentials}` exactly once
// at start-up. This module turns that payload into a Pi `ModelRuntime` whose
// providers are: anthropic (anthropic-messages), openai-compatible (an arbitrary
// baseURL over openai-completions), and local endpoints (also openai-completions
// against a loopback baseURL). Credentials are injected ONLY from the explicit
// allowlist carried in the payload — this module never scans `process.env`, so a
// hostile ambient provider key cannot reach a session (arch §4.1, §7.2; the
// isolation test proves it).
//
// A fourth kind, `pi_native`, names a provider from Pi's *built-in* catalog
// (e.g. `openai-codex`) and is NOT registered here at all: its credential is
// whatever the app-owned `auth.json` holds, which the supervisor populates only
// when the provider config explicitly declares an `auth_source`. With no
// auth_source there is no auth.json content, so a pi_native provider simply
// fails configuration — it can never fall back to an ambient login.
//
// FakeModel is an in-process OpenAI-compatible server driven by a scripted turn
// list. It exercises the exact public provider surface (`registerProvider` with
// `api:"openai-completions"` + baseURL), the same path proven in
// spikes/agent_runtime/pi_session_proof.mjs, so lifecycle tests never touch the
// network or a real model.

import http from "node:http";
import path from "node:path";
import { createHash } from "node:crypto";
import { lstatSync, readFileSync } from "node:fs";
import { registerBunOAuthFlows } from "@earendil-works/pi-ai/bun-oauth";
import type { ApiKeyAuth, AuthPrompt } from "@earendil-works/pi-ai";
import { ModelRuntime } from "@earendil-works/pi-coding-agent";

// pi-ai loads OAuth flow modules (openai-codex, anthropic, ...) through a
// *variable-specifier* dynamic import that bundlers cannot follow — inside the
// esbuild-bundled sidecar that import cannot resolve at runtime, so every
// pi_native OAuth turn died in ~2 ms with "OAuth auth derivation failed"
// (2026-08-02: 15 zero-event live runs; tsc output was unaffected, and
// FakeModel providers need no OAuth flow, which is why every test stayed
// green). Pi's own standalone binary solves this with static registration;
// the sidecar is exactly that case. Idempotent, and a no-op for keyed
// providers.
registerBunOAuthFlows();

// ── configure payload ────────────────────────────────────────────────────────

export type ProviderKind = "anthropic" | "openai_compatible" | "local" | "pi_native";

export interface ProviderModelSpec {
  readonly id: string;
  readonly name: string;
  readonly contextWindow: number;
  readonly maxTokens: number;
  readonly input?: readonly ("text" | "image")[];
  readonly reasoning?: boolean;
}

/** For pi_native only the id is meaningful — the rest comes from Pi's catalog. */
export interface PiNativeModelSpec {
  readonly id: string;
}

/** A provider the app defines end-to-end: endpoint + api + explicit key. */
export interface KeyedProviderSpec {
  readonly id: string;
  readonly kind: "anthropic" | "openai_compatible" | "local";
  readonly name?: string;
  /** Required for openai_compatible/local; ignored for anthropic. */
  readonly baseUrl?: string;
  /** Key into the credential allowlist; omitted providers get no key. */
  readonly credential?: string;
  readonly models: readonly ProviderModelSpec[];
}

/**
 * A provider taken *as-is* from Pi's built-in catalog, authenticated by the
 * credential stored in the app-owned `auth.json` (typically an OAuth record the
 * supervisor exposed by symlinking a Pi auth file into the agent dir).
 *
 * Deliberately has no `credential`/`baseUrl`/`api`: nothing about the endpoint
 * or the key is app-supplied, so there is no explicit-key path to confuse with
 * it and no way for it to smuggle an ambient env var in. If `auth.json` carries
 * no record for the provider, configuration fails loudly (see
 * `RuntimeConfigError` code `provider_not_authenticated`).
 */
export interface PiNativeProviderSpec {
  readonly id: string;
  readonly kind: "pi_native";
  readonly models: readonly PiNativeModelSpec[];
  /** Opt-in nonsecret Pi models.json overlay; never a credential or endpoint. */
  readonly model_metadata?: { readonly path: string; readonly sha256: string; readonly provenance: string };
}

export type ProviderSpec = KeyedProviderSpec | PiNativeProviderSpec;

/** Why a `runtime.configure` payload could not be turned into a ModelRuntime. */
export type RuntimeConfigErrorCode =
  | "credential_not_allowlisted"
  | "provider_unknown"
  | "provider_not_authenticated"
  | "model_unknown"
  | "model_metadata_invalid";

export class RuntimeConfigError extends Error {
  readonly code: RuntimeConfigErrorCode;
  readonly providerId: string;

  constructor(code: RuntimeConfigErrorCode, providerId: string, message: string) {
    super(message);
    this.name = "RuntimeConfigError";
    this.code = code;
    this.providerId = providerId;
  }
}

export interface RuntimeConfig {
  readonly providers: readonly ProviderSpec[];
  /** The ONLY credential source. Supervisor pre-filters to approved vars. */
  readonly credentials?: Readonly<Record<string, string>>;
  /**
   * INTERFACE.md §23.2's `serve` scope: keys pasted into a running serve and
   * held only in the serving process's heap, replayed onto every child so a
   * respawn does not silently forget a credential the operator set. Keyed by
   * provider id — NOT by a variable name, because a pasted key has none and
   * inventing one would put it on the same footing as an allowlisted ambient
   * variable, which is exactly the confusion mission rule 7 forbids.
   */
  readonly runtimeKeys?: Readonly<Record<string, string>>;
}

/**
 * Per-provider verification outcome (§23.7). `available: false` means the
 * provider is declared but cannot serve a turn; it is **never** substituted,
 * never falls back to an ambient login, and never silently replaced.
 */
export interface UnavailableProviderModel {
  readonly id: string;
  readonly unavailable_reason: "model_unknown";
}

export interface ProviderAvailability {
  readonly id: string;
  readonly available: boolean;
  readonly unavailable_reason?: RuntimeConfigErrorCode;
  readonly message?: string;
  /**
   * Declared models this packaged Pi catalog cannot resolve. They remain in the
   * operator's config, but are ineligible for selection. Reporting them keeps
   * partial usability from becoming a silent fallback.
   */
  readonly unavailable_models?: readonly UnavailableProviderModel[];
  readonly model_metadata?: { readonly sha256: string; readonly provenance: string };
}

/** What `createModelRuntime` now returns: the runtime and what verified. */
export interface ConfiguredRuntime {
  readonly runtime: ModelRuntime;
  readonly providers: readonly ProviderAvailability[];
}

export interface RuntimePaths {
  /** App-owned agent dir; auth.json / models-store.json live beneath it. */
  readonly agentDir: string;
}

export type NativeAuthMethod = "subscription" | "api_key";
export interface NativeProviderCatalogEntry {
  readonly id: string;
  readonly name: string;
  readonly auth_methods: readonly {
    readonly type: NativeAuthMethod;
    readonly label: string;
  }[];
  readonly models: readonly {
    readonly id: string;
    readonly name: string;
    readonly input: readonly ("text" | "image")[];
    readonly reasoning: boolean;
  }[];
}

const API_KEY_PROBE = "hephaestus-api-key-shape-probe";

/**
 * Whether Pi's API-key login is exactly the interaction this UI can represent:
 * one secret prompt producing one plain key, with no provider environment.
 *
 * Pi 0.80.10 deliberately exposes login as an interaction rather than static
 * prompt metadata. Drive that interaction with a non-credential sentinel so
 * the catalog is still runtime-authoritative. The result is never persisted or
 * resolved, and any selector/additional field (Bedrock, Vertex, Cloudflare) is
 * excluded instead of receiving the pasted key as an answer to every prompt.
 */
export async function supportsPastedApiKey(auth: ApiKeyAuth | undefined): Promise<boolean> {
  if (auth?.login === undefined) return false;
  let prompts = 0;
  try {
    const credential = await auth.login({
      notify: () => {},
      prompt: (prompt: AuthPrompt): Promise<string> => {
        prompts += 1;
        return prompts === 1 && prompt.type === "secret"
          ? Promise.resolve(API_KEY_PROBE)
          : Promise.reject(new Error("api_key_interaction_not_single_secret"));
      },
    });
    return prompts === 1
      && credential.type === "api_key"
      && credential.key === API_KEY_PROBE
      && (credential.env === undefined || Object.keys(credential.env).length === 0);
  } catch {
    return false;
  }
}

/**
 * Project Pi's live provider objects without resolving real credentials or
 * inventing auth support. API-key methods are additionally constrained to the
 * single-secret interaction the approved dialog can faithfully render.
 */
export async function nativeProviderCatalog(runtime: ModelRuntime): Promise<NativeProviderCatalogEntry[]> {
  return Promise.all(runtime.getProviders().map(async (provider) => ({
    id: provider.id,
    name: provider.name ?? provider.id,
    auth_methods: [
      ...(provider.auth.oauth === undefined ? [] : [{
        type: "subscription" as const,
        label: provider.auth.oauth.loginLabel ?? provider.auth.oauth.name,
      }]),
      ...(await supportsPastedApiKey(provider.auth.apiKey) ? [{
        type: "api_key" as const,
        label: provider.auth.apiKey?.name ?? "API key",
      }] : []),
    ],
    models: runtime.getModels(provider.id).map((model) => ({
      id: model.id,
      name: model.name,
      input: [...model.input],
      reasoning: model.reasoning,
    })),
  })));
}

/** A resolved, non-undefined Pi model (no transitive pi-ai import needed). */
export type PiModel = NonNullable<ReturnType<ModelRuntime["getModel"]>>;

const ZERO_COST = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 } as const;

function apiForKind(kind: KeyedProviderSpec["kind"]): string {
  return kind === "anthropic" ? "anthropic-messages" : "openai-completions";
}

function validatedModelMetadata(providers: readonly ProviderSpec[]): PiNativeProviderSpec["model_metadata"] | undefined {
  const declared = providers.filter((p): p is PiNativeProviderSpec => p.kind === "pi_native" && p.model_metadata !== undefined);
  if (declared.length === 0) return undefined;
  const provider = declared[0]!;
  const meta = provider.model_metadata!;
  const refuse = (): never => { throw new RuntimeConfigError("model_metadata_invalid", "openai-codex", "operator model metadata must be a pinned nonsecret openai-codex/gpt-6-sol Pi models.json declaration"); };
  if (declared.length !== 1 || provider.id !== "openai-codex" || !provider.models.some(m => m.id === "gpt-6-sol")
      || !path.isAbsolute(meta.path) || !/^[0-9a-f]{64}$/.test(meta.sha256)
      || !/^[A-Za-z0-9._/-]{1,128}$/.test(meta.provenance)) refuse();
  const stat = lstatSync(meta.path);
  if (!stat.isFile() || (stat.mode & 0o077) !== 0 || stat.size > 16_384) refuse();
  const bytes = readFileSync(meta.path);
  if (createHash("sha256").update(bytes).digest("hex") !== meta.sha256) refuse();
  let doc: unknown;
  try { doc = JSON.parse(bytes.toString("utf8")); } catch { refuse(); }
  const fields = (value: unknown, keys: readonly string[]): value is Record<string, unknown> =>
    !!value && typeof value === "object" && !Array.isArray(value)
    && Object.keys(value).every(key => keys.includes(key));
  if (!fields(doc, ["providers"])) refuse();
  const providersDoc = doc as Record<string, unknown>;
  if (!fields(providersDoc.providers, ["openai-codex"])) refuse();
  const def = (providersDoc.providers as Record<string, unknown>)["openai-codex"]; 
  if (!fields(def, ["models"])) refuse();
  const entry = def as Record<string, unknown>;
  if (!Array.isArray(entry.models) || entry.models.length !== 1) refuse();
  const model: unknown = (entry.models as unknown[])[0];
  if (!fields(model, ["id", "name", "api", "reasoning", "input", "cost", "contextWindow", "maxTokens"])
      || model.id !== "gpt-6-sol" || model.api !== "openai-codex-responses" || model.reasoning !== true
      || typeof model.name !== "string" || !model.name || !Array.isArray(model.input)
      || !model.input.includes("text") || !model.input.every((x: unknown) => x === "text" || x === "image")
      || !Number.isSafeInteger(model.contextWindow) || (model.contextWindow as number) <= 0
      || !Number.isSafeInteger(model.maxTokens) || (model.maxTokens as number) <= 0
      || !fields(model.cost, ["input", "output", "cacheRead", "cacheWrite"])) refuse();
  const cost = (model as Record<string, unknown>).cost as Record<string, unknown>;
  if (!["input", "output", "cacheRead", "cacheWrite"].every(k => typeof cost[k] === "number" && Number.isFinite(cost[k]) && (cost[k] as number) >= 0)) refuse();
  return meta;
}

/**
 * Build the app-owned ModelRuntime from a configure payload. Network model
 * discovery is disabled; only the providers explicitly listed are registered.
 *
 * TIGHTENING (INTERFACE.md §23.7): verification is **fail-closed per provider,
 * not per runtime**. This function used to throw on the first provider that
 * failed, so one declared-but-unauthenticated provider took down the entire
 * runtime — no sidecar, therefore no bridge, therefore no way to perform the
 * login that would fix it. The operator could only reach a working state by
 * hand-editing a file, which is the state the product review's complaint 4 is
 * about.
 *
 * **The property this preserves is substitution, and it is preserved exactly.**
 * The old behaviour's value is that a `pi_native` provider *"simply fails
 * configuration — it can never fall back to an ambient login"*. An unavailable
 * provider is still never substituted, never falls back, and cannot serve a
 * turn: it is recorded as `available: false` with its own code, and
 * `firstAvailableModel` will not select from it. Failing closed per provider is
 * strictly stronger than per runtime, because the per-runtime version's
 * practical effect is that operators delete providers from a config file to get
 * unstuck.
 */
export async function createModelRuntime(
  config: RuntimeConfig,
  paths: RuntimePaths,
): Promise<ConfiguredRuntime> {
  const overlay = validatedModelMetadata(config.providers);
  const runtime = await ModelRuntime.create({
    authPath: path.join(paths.agentDir, "auth.json"),
    // Bundled definitions by default. The only external overlay is an opt-in,
    // hash-pinned, schema-restricted operator declaration for exact Codex Sol;
    // ambient/global Pi model caches and unrelated endpoints are never read.
    modelsPath: overlay?.path ?? null,
    allowModelNetwork: false,
  });
  if (overlay && createHash("sha256").update(readFileSync(overlay.path)).digest("hex") !== overlay.sha256)
    throw new RuntimeConfigError("model_metadata_invalid", "openai-codex", "metadata changed while configuring");
  const credentials = config.credentials ?? {};
  const runtimeKeys = config.runtimeKeys ?? {};
  const availability: ProviderAvailability[] = [];
  for (const provider of config.providers) {
    try {
      if (provider.kind === "pi_native") {
        // No registerProvider: the provider *is* Pi's built-in one, and its
        // credential comes from authPath (auth.json under the agent dir).
        const unavailableModels = verifyPiNativeProvider(runtime, provider);
        availability.push({
          id: provider.id,
          available: true,
          ...(unavailableModels.length > 0 ? { unavailable_models: unavailableModels } : {}),
          ...(provider.model_metadata ? { model_metadata: { sha256: provider.model_metadata.sha256, provenance: provider.model_metadata.provenance } } : {}),
        });
        continue;
      }
      let apiKey = runtimeKeys[provider.id] ?? "app-managed-no-network";
      if (provider.credential !== undefined && runtimeKeys[provider.id] === undefined) {
        const secret = credentials[provider.credential];
        if (secret === undefined) {
          throw new RuntimeConfigError(
            "credential_not_allowlisted",
            provider.id,
            `provider '${provider.id}' references credential '${provider.credential}' ` +
              `which is not in the allowlist`,
          );
        }
        apiKey = secret;
      }
      registerProvider(runtime, provider, apiKey);
      availability.push({ id: provider.id, available: true });
    } catch (err) {
      if (!(err instanceof RuntimeConfigError)) throw err;
      availability.push({
        id: provider.id,
        available: false,
        unavailable_reason: err.code,
        message: err.message,
      });
    }
  }
  // Apply serve-scoped keys Pi should hold for the life of this process. These
  // never touch auth.json: `setRuntimeApiKey` is the in-memory path, which is
  // what `scope: "serve"` means (§23.2).
  for (const [providerId, key] of Object.entries(runtimeKeys)) {
    if (runtime.getProvider(providerId) !== undefined) {
      await runtime.setRuntimeApiKey(providerId, key);
    }
  }
  return { runtime, providers: availability };
}

/**
 * Check that a pi_native provider is real and authenticated, then classify its
 * declared models against this packaged Pi catalog.
 *
 * Discovery deliberately reads the operator Pi's non-secret models-store, which
 * can be newer than this integrity-checked sidecar. Unknown ids are returned as
 * model-level failures when at least one declaration resolves; only a provider
 * with no usable declared model fails as a whole. The config is never mutated.
 */
function verifyPiNativeProvider(
  runtime: ModelRuntime,
  provider: PiNativeProviderSpec,
): UnavailableProviderModel[] {
  if (runtime.getProvider(provider.id) === undefined) {
    const known = runtime
      .getProviders()
      .map((p) => p.id)
      .join(", ");
    throw new RuntimeConfigError(
      "provider_unknown",
      provider.id,
      `pi_native provider '${provider.id}' is not in Pi's built-in catalog ` +
        `(known providers: ${known})`,
    );
  }
  if (!runtime.hasConfiguredAuth(provider.id)) {
    const status = runtime.getProviderAuthStatus(provider.id);
    throw new RuntimeConfigError(
      "provider_not_authenticated",
      provider.id,
      `pi_native provider '${provider.id}' has no stored credential in the ` +
        `app-owned auth.json (auth status: ${JSON.stringify(status)}). Declare an ` +
        `'auth_source' in the provider config so the supervisor links an existing ` +
        `Pi auth.json into the agent dir, or log in for this provider.`,
    );
  }
  const unavailableModels = provider.models
    .filter((model) => runtime.getModel(provider.id, model.id) === undefined)
    .map((model) => ({
      id: model.id,
      unavailable_reason: "model_unknown" as const,
    }));
  const hasUsableDeclaredModel = provider.models.some(
    (model) => runtime.getModel(provider.id, model.id) !== undefined,
  );
  if (!hasUsableDeclaredModel) {
    const declared = provider.models.map((model) => model.id).join(", ") || "(none)";
    const available = runtime
      .getModels(provider.id)
      .map((m) => m.id)
      .join(", ");
    throw new RuntimeConfigError(
      "model_unknown",
      provider.id,
      `pi_native provider '${provider.id}' offers none of its declared models ` +
        `(${declared}; available: ${available})`,
    );
  }
  return unavailableModels;
}

export function nativeProviderStatus(
  runtime: ModelRuntime,
  provider: PiNativeProviderSpec,
): ProviderAvailability {
  try {
    const unavailableModels = verifyPiNativeProvider(runtime, provider);
    return {
      id: provider.id,
      available: true,
      ...(unavailableModels.length > 0 ? { unavailable_models: unavailableModels } : {}),
    };
  } catch (error) {
    if (!(error instanceof RuntimeConfigError)) throw error;
    return {
      id: provider.id,
      available: false,
      unavailable_reason: error.code,
      message: error.message,
    };
  }
}

function registerProvider(runtime: ModelRuntime, provider: KeyedProviderSpec, apiKey: string): void {
  const models = provider.models.map((m) => ({
    id: m.id,
    name: m.name,
    reasoning: m.reasoning ?? false,
    input: [...(m.input ?? ["text"])],
    cost: { ...ZERO_COST },
    contextWindow: m.contextWindow,
    maxTokens: m.maxTokens,
  }));
  const base = { name: provider.name ?? provider.id, apiKey, api: apiForKind(provider.kind), models };
  const providerConfig =
    provider.baseUrl !== undefined ? { ...base, baseUrl: provider.baseUrl } : base;
  runtime.registerProvider(provider.id, providerConfig);
}

// ── scripted fake model (tests only) ─────────────────────────────────────────

export interface FakeTextTurn {
  readonly kind: "text";
  readonly chunks: readonly string[];
}
export interface FakeToolCallSpec {
  readonly name: string;
  readonly arguments: Record<string, unknown>;
  readonly id?: string;
}
export interface FakeToolCallsTurn {
  readonly kind: "tool_calls";
  readonly calls: readonly FakeToolCallSpec[];
}
/** Emit one chunk then hold the connection open forever (drives abort tests). */
export interface FakeStallTurn {
  readonly kind: "stall";
}
/**
 * Fail the request with an HTTP 500 whose body carries `message` — Pi records
 * the turn with stopReason "error" and resolves (the errored-turn shape the
 * transient-fault retry in session/retry.ts is tested against).
 */
export interface FakeErrorTurn {
  readonly kind: "error";
  readonly message?: string;
  /** HTTP status of the fault (default 500; e.g. 400 for a non-transient one). */
  readonly status?: number;
}
export type FakeTurn = FakeTextTurn | FakeToolCallsTurn | FakeStallTurn | FakeErrorTurn;

export interface FakeRequestInfo {
  readonly index: number;
  readonly roles: readonly string[];
  readonly toolNames: readonly string[];
  readonly hasToolResult: boolean;
  readonly bodyText: string;
}

export type FakeTurnResolver = FakeTurn | ((req: FakeRequestInfo) => FakeTurn);

export interface FakeModelOptions {
  readonly providerId?: string;
  readonly modelId?: string;
  readonly contextWindow?: number;
  readonly maxTokens?: number;
  readonly reasoning?: boolean;
  /** Response for tool-less requests (compaction/summarization). */
  readonly summarize?: (req: FakeRequestInfo) => string;
}

function sseChunk(model: string, delta: unknown, finish: string | null): string {
  const payload = {
    id: "chatcmpl-heph-fake",
    object: "chat.completion.chunk",
    created: Math.floor(Date.now() / 1000),
    model,
    choices: [{ index: 0, delta, finish_reason: finish }],
    ...(finish ? { usage: { prompt_tokens: 8, completion_tokens: 4, total_tokens: 12 } } : {}),
  };
  return `data: ${JSON.stringify(payload)}\n\n`;
}

/**
 * In-process OpenAI-compatible model server. Each tool-enabled request consumes
 * the next scripted turn; tool-less requests (compaction) are answered by
 * `summarize` and never advance the script. When the script is exhausted the
 * server returns a terminal text turn so the agent loop always settles.
 */
export class FakeModel {
  readonly providerId: string;
  readonly modelId: string;
  readonly port: number;
  readonly baseUrl: string;
  private readonly server: http.Server;
  private readonly requestLog: FakeRequestInfo[] = [];
  private script: FakeTurnResolver[];
  private cursor = 0;
  private readonly contextWindow: number;
  private readonly maxTokens: number;
  private readonly reasoning: boolean;
  private readonly summarize: (req: FakeRequestInfo) => string;

  private constructor(server: http.Server, port: number, script: FakeTurnResolver[], opts: FakeModelOptions) {
    this.server = server;
    this.port = port;
    this.providerId = opts.providerId ?? "heph-fake";
    this.modelId = opts.modelId ?? "heph-fake-model";
    this.baseUrl = `http://127.0.0.1:${port}/v1`;
    this.contextWindow = opts.contextWindow ?? 128000;
    this.maxTokens = opts.maxTokens ?? 4096;
    this.reasoning = opts.reasoning ?? false;
    this.summarize = opts.summarize ?? ((req) => summarizeDefault(req));
    this.script = script;
  }

  static async start(script: readonly FakeTurnResolver[], opts: FakeModelOptions = {}): Promise<FakeModel> {
    const holder: { model?: FakeModel } = {};
    const server = http.createServer((req, res) => {
      holder.model?.handle(req, res);
    });
    const port = await new Promise<number>((resolve) => {
      server.listen(0, "127.0.0.1", () => {
        const addr = server.address();
        resolve(typeof addr === "object" && addr ? addr.port : 0);
      });
    });
    const model = new FakeModel(server, port, [...script], opts);
    holder.model = model;
    return model;
  }

  get requests(): readonly FakeRequestInfo[] {
    return this.requestLog;
  }

  /** Replace the remaining script (resets the cursor). */
  setScript(script: readonly FakeTurnResolver[]): void {
    this.script = [...script];
    this.cursor = 0;
  }

  /** ProviderSpec for createModelRuntime; the fake needs no real credential. */
  providerSpec(): ProviderSpec {
    return {
      id: this.providerId,
      kind: "openai_compatible",
      name: "Hephaestus Fake Provider",
      baseUrl: this.baseUrl,
      models: [
        { id: this.modelId, name: "Heph Fake Model", contextWindow: this.contextWindow,
          maxTokens: this.maxTokens, reasoning: this.reasoning },
      ],
    };
  }

  async close(): Promise<void> {
    this.server.closeAllConnections();
    await new Promise<void>((resolve) => this.server.close(() => resolve()));
  }

  private handle(req: http.IncomingMessage, res: http.ServerResponse): void {
    let body = "";
    req.on("data", (d: Buffer) => (body += d.toString("utf8")));
    req.on("end", () => {
      const parsed = parseBody(body);
      const info: FakeRequestInfo = {
        index: this.requestLog.length,
        roles: parsed.messages.map((m) => m.role),
        toolNames: parsed.tools.map((t) => t.name),
        hasToolResult: parsed.messages.some((m) => m.role === "tool"),
        bodyText: body,
      };
      this.requestLog.push(info);

      // Tool-less request => compaction/summarization: answer, do not advance.
      if (info.toolNames.length === 0) {
        res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
        this.writeText(res, this.summarize(info));
        return;
      }
      const turn = this.nextTurn(info);
      if (turn.kind === "error") {
        // The scripted provider fault: an HTTP 500 whose body message is what
        // Pi surfaces as the errored turn's errorMessage.
        res.writeHead(turn.status ?? 500, { "content-type": "application/json" });
        res.end(
          JSON.stringify({
            error: { message: turn.message ?? "fake provider fault", type: "server_error" },
          }),
        );
        return;
      }
      res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
      if (turn.kind === "stall") {
        res.write(sseChunk(this.modelId, { role: "assistant", content: "thinking..." }, null));
        // Intentionally never end: the caller aborts.
        return;
      }
      if (turn.kind === "tool_calls") {
        this.writeToolCalls(res, turn.calls);
        return;
      }
      this.writeText(res, turn.chunks);
    });
  }

  private nextTurn(info: FakeRequestInfo): FakeTurn {
    const resolver = this.script[this.cursor];
    if (resolver === undefined) {
      return { kind: "text", chunks: ["HEPH_DONE"] };
    }
    this.cursor += 1;
    return typeof resolver === "function" ? resolver(info) : resolver;
  }

  private writeText(res: http.ServerResponse, chunks: string | readonly string[]): void {
    const parts = typeof chunks === "string" ? [chunks] : chunks;
    res.write(sseChunk(this.modelId, { role: "assistant", content: "" }, null));
    for (const part of parts) res.write(sseChunk(this.modelId, { content: part }, null));
    res.write(sseChunk(this.modelId, {}, "stop"));
    res.write("data: [DONE]\n\n");
    res.end();
  }

  private writeToolCalls(res: http.ServerResponse, calls: readonly FakeToolCallSpec[]): void {
    res.write(sseChunk(this.modelId, { role: "assistant", content: "" }, null));
    const tool_calls = calls.map((call, index) => ({
      index,
      id: call.id ?? `call_${index}`,
      type: "function",
      function: { name: call.name, arguments: JSON.stringify(call.arguments) },
    }));
    res.write(sseChunk(this.modelId, { tool_calls }, null));
    res.write(sseChunk(this.modelId, {}, "tool_calls"));
    res.write("data: [DONE]\n\n");
    res.end();
  }
}

interface ParsedBody {
  messages: { role: string }[];
  tools: { name: string }[];
}

function parseBody(body: string): ParsedBody {
  let raw: unknown;
  try {
    raw = JSON.parse(body || "{}");
  } catch {
    raw = {};
  }
  const obj = (raw ?? {}) as { messages?: unknown; tools?: unknown };
  const messages = Array.isArray(obj.messages)
    ? obj.messages.map((m) => ({ role: String((m as { role?: unknown }).role ?? "") }))
    : [];
  const tools = Array.isArray(obj.tools)
    ? obj.tools.map((t) => ({
        name: String((t as { function?: { name?: unknown } }).function?.name ?? ""),
      }))
    : [];
  return { messages, tools };
}

const PINNED_MARKER_OPEN = "<<HEPHAESTUS_PINNED_SUMMARY>>";

function summarizeDefault(req: FakeRequestInfo): string {
  // If a pinned CAD summary was handed to compaction, echo it verbatim so the
  // post-compaction transcript still carries it.
  const start = req.bodyText.indexOf(PINNED_MARKER_OPEN);
  if (start >= 0) {
    return req.bodyText.slice(start, start + 4096);
  }
  return "COMPACTED: session summarized.";
}
