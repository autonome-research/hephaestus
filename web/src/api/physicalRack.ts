// Operator-only, project-scoped physical rack HTTP surface. No model/tool routing.
import { apiJson, apiBytes } from "./client";
import type { ExportsDocument } from "./exports";

export interface RackSnapshot {
  readonly rack_id: string;
  readonly units: string;
  readonly provenance: unknown;
  readonly inputs: {
    readonly spec: string;
    readonly references: Readonly<Record<string, { sha256: string; units?: string }>>;
    readonly parts: Readonly<Record<string, { artifact_ref: string; input_hashes: { script: string } }>>;
  };
  readonly instances: readonly { id: string; definition: string; role: string; component_class: string; transform: unknown }[];
  readonly checks: {
    readonly constraints: readonly { id: string; kind: string; state: string; residual: unknown; reason: string | null; detail: string | null }[];
    readonly counts: Readonly<Record<string, number>>;
    readonly blocking: readonly string[];
  };
  readonly bom: readonly { definition: string; quantity: number; instance_ids: readonly string[]; [field: string]: unknown }[];
  readonly class_totals: Readonly<Record<string, number>>;
}
export interface RackCurrent {
  readonly status: "ok";
  readonly state: "not_evaluated" | "stale" | "current";
  readonly current: { artifact_ref: string; snapshot: RackSnapshot; stale: readonly string[] } | null;
}
export interface RackHistory extends ExportsDocument {
  readonly exports: readonly (ExportsDocument["exports"][number] & { historical: boolean; snapshot_ref: string })[];
}
export const rackCurrent = (signal?: AbortSignal) =>
  apiJson<RackCurrent>("/assembly/physical", { signal: signal ?? null });

/** A delayed current reply is not authority: verify it with a second independent read.
 * No capture/check/build is triggered, and either read/transport failure revokes green.
 * Changes after both responses remain bounded by the foreground poll interval.
 */
export async function verifiedRackCurrent(signal?: AbortSignal): Promise<RackCurrent> {
  const first = await rackCurrent(signal);
  if (first.state !== "current" || first.current === null) return first;
  const second = await rackCurrent(signal);
  if (first.current.artifact_ref !== second.current?.artifact_ref ||
      JSON.stringify(first.current.snapshot.inputs) !== JSON.stringify(second.current?.snapshot.inputs)) {
    return { ...second, state: "stale" };
  }
  return second;
}
export const rackHistory = (signal?: AbortSignal) =>
  apiJson<RackHistory>("/assembly/physical/exports", { signal: signal ?? null });
export const rackSnapshot = (ref: string, signal?: AbortSignal) =>
  apiJson<{ snapshot: RackSnapshot; artifact_ref: string; historical: boolean }>(
    `/assembly/physical/snapshots/${encodeURIComponent(ref)}`, { signal: signal ?? null });
export const rackFile = (blob: string, signal?: AbortSignal) =>
  apiBytes(`/exports/${encodeURIComponent(blob)}/bytes`, { signal: signal ?? null });
export function rackAction(kind: "check" | "export", body: object, key: string) {
  return apiJson<Record<string, unknown>>(`/assembly/physical/${kind}`, {
    method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": key },
    body: JSON.stringify(body),
  });
}
export async function verifiedRackFile(blob: string, signal?: AbortSignal): Promise<ArrayBuffer> {
  const { bytes } = await rackFile(blob, signal);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  const actual = `sha256:${Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("")}`;
  if (actual !== blob) throw new Error("Downloaded package member hash mismatch; do not use these bytes");
  return bytes;
}
