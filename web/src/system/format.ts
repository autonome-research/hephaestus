// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
//
// `format.ts` — the numeric render boundary (INTERFACE.md §4.7, §1).
//
// THE ONE PLACE A NUMBER BECOMES A STRING. §1 is untouched by this file and the
// reason is worth stating precisely: **formatting is presentation, not
// derivation.** `<Fact>`'s `data-value` still carries the server's value
// verbatim, so the e2e's DOM-vs-JSON comparison still reads an unrounded number;
// what changes is only the glyphs a human sees. Nothing here converts a unit,
// combines two metrics, or re-counts a server array — those are §1's closed
// list and they stay on the server.
//
// *Retires:* `74289.99999999999` shipped to an engineer as a measurement. That
// is a float artefact of an exact computation, and printing it whole tells the
// reader the engine measured to fourteen digits, which it did not.
//
// AND: "units welded into SCREAMING_SNAKE API keys (`AREA_MM2`, `BBOX_MM`) and
// shown raw". A metric key is an API name, not a label. `metricLabel` and
// `metricUnit` split it into the two columns §4.7's DataTable gives them —
// **by parsing the key's own suffix, never by inventing a unit for a key that
// does not declare one.** A key with no recognised suffix gets no unit, and the
// label is the key with its separators opened up. Guessing "mm" for an unsuffixed
// key would be the client asserting a dimension the server never sent.

/** The unit suffixes a metric key may declare, longest-first so `MM2` wins. */
const UNIT_SUFFIXES: readonly (readonly [string, string])[] = [
  ["_MM3", "mm³"],
  ["_MM2", "mm²"],
  ["_MM", "mm"],
  ["_DEG", "°"],
  ["_G", "g"],
  ["_KG", "kg"],
  ["_S", "s"],
];

/**
 * How many length dimensions a metric key declares: 1, 2, 3 — or `null` when
 * it is not a length at all.
 *
 * Only lengths are convertible. An angle, a mass and a time each declare a unit
 * that a LENGTH unit has nothing to say about, and a converter that touched
 * every number because most of them were millimetres would be the
 * fabricated-unit failure in a different column (see `state/displayUnit.ts`).
 */
export function metricDimension(key: string): 1 | 2 | 3 | null {
  const upper = key.toUpperCase();
  if (upper.endsWith("_MM3")) return 3;
  if (upper.endsWith("_MM2")) return 2;
  if (upper.endsWith("_MM")) return 1;
  return null;
}

/**
 * The unit a metric key declares, or `null`.
 *
 * `null` is a real answer and is rendered as an empty unit cell, not as a
 * guess. §1's boundary is about numbers, but a fabricated unit is the same
 * failure in a different column.
 */
export function metricUnit(key: string): string | null {
  const upper = key.toUpperCase();
  for (const [suffix, unit] of UNIT_SUFFIXES) {
    if (upper.endsWith(suffix)) return unit;
  }
  return null;
}

/** A metric key as words: `AREA_MM2` → `area`, `bbox_mm` → `bbox`. */
export function metricLabel(key: string): string {
  const upper = key.toUpperCase();
  let stem = key;
  for (const [suffix] of UNIT_SUFFIXES) {
    if (upper.endsWith(suffix)) {
      stem = key.slice(0, key.length - suffix.length);
      break;
    }
  }
  return stem.replace(/[_-]+/g, " ").trim().toLowerCase();
}

/**
 * A solids count with its unit word inflected (§6.1, C17): `1 solid`,
 * `N solids` for N≠1. "`1 solids` does not ship." The count itself is always
 * the served number — only the unit word inflects, and it inflects HERE,
 * because this file is already the one place a number becomes a string.
 */
export function formatSolids(count: number): string {
  return count === 1 ? "1 solid" : `${String(count)} solids`;
}

/** "1 geometry" / "3 geometries" — the count the tree and Results header show. */
export function formatGeometries(count: number): string {
  return count === 1 ? "1 geometry" : `${String(count)} geometries`;
}

/**
 * Significant digits for display. Six is enough to distinguish any measurement
 * this workspace reports and short enough to scan in a column.
 */
const SIGNIFICANT = 6;

/**
 * A number as a reader should see it.
 *
 * Integers print whole. Everything else is rounded to `SIGNIFICANT` significant
 * digits and stripped of trailing zeros, which turns `74289.99999999999` into
 * `74290` without pretending the underlying value changed — `data-value` still
 * carries every digit the server sent.
 */
export function formatNumber(value: number): string {
  if (!Number.isFinite(value)) return String(value);
  const shown = Number.isInteger(value) ? value : Number(value.toPrecision(SIGNIFICANT));
  return grouped(shown);
}

/**
 * Thousands separators from five digits up (`410,803`), where an ungrouped run
 * is hard to read at a glance; four-digit values stay as written (`1024`).
 */
function grouped(value: number): string {
  if (Math.abs(value) < 10_000) return String(value);
  return value.toLocaleString("en-US", { maximumFractionDigits: 20 });
}

/**
 * Any JSON value a metric or a measurement may carry, as display text — or
 * `null` where there is no honest scalar rendering of it.
 *
 * **`null` IS THE FIX** (J-web-stream-8). This function used to be total over
 * `unknown` and ended in `JSON.stringify`, so the Checks panel printed
 * `measured: {"error":{"type":"AddressingError","code":"addressing_error",…}}`
 * at the same weight and colour as `measured: 250 × 156 × 5.5` beside it, with
 * the one thing the operator needs — *you referenced a part that does not
 * exist* — about 120 characters in, inside JSON punctuation. §4.7 already
 * forbade that by name and prescribed the shape: the message is the row value,
 * the code is a `Chip`, the raw object goes behind a disclosure. The clause was
 * written and never implemented, and a fall-through is why: it made the wrong
 * rendering the *default* for every structure anyone ever passed.
 *
 * Returning `null` makes the compiler the enforcement. Every call site must now
 * say what it does with a structure, and the next one cannot silently
 * stringify. `data-value` is unaffected — the machine-readable attribute
 * legitimately serializes, and does so through `measuredText` at the call sites,
 * which is why selectors, the archive matcher and the audit harness see no
 * change from this.
 *
 * An array of numbers — a `bbox_mm` triple — still becomes `12 × 34 × 5.5`,
 * because `[12,34,5.5]` printed as JSON is punctuation a reader has to parse.
 */
export function formatValue(value: unknown): string | null {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") return formatNumber(value);
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (Array.isArray(value) && value.every((item) => typeof item === "number")) {
    return (value as readonly number[]).map(formatNumber).join(" × ");
  }
  return null;
}

/**
 * The engine's error envelope, as the two fields §4.7 asks a panel to render.
 *
 * The engine treats a check whose *measurement* raised as a distinct verdict and
 * puts the typed exception in `measured` as `{error: {type, code, message}}`.
 * The client had the structure and the vocabulary and rendered neither; this is
 * the reader that makes the structure reachable.
 *
 * `code` and `message` are required because a chip with no code and a sentence
 * with no words are not the §4.7 recipe; a partial envelope is not one.
 */
export interface ErrorEnvelope {
  readonly code: string;
  readonly message: string;
  /** The exception class the engine named, where it named one. */
  readonly type: string | null;
}

export function readErrorEnvelope(value: unknown): ErrorEnvelope | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  const error = (value as Record<string, unknown>)["error"];
  if (typeof error !== "object" || error === null || Array.isArray(error)) return null;
  const fields = error as Record<string, unknown>;
  const code = fields["code"];
  const message = fields["message"];
  if (typeof code !== "string" || typeof message !== "string") return null;
  const type = fields["type"];
  return { code, message, type: typeof type === "string" ? type : null };
}

/**
 * A flat fact map — `{kerf_mm: 0.2, minimum_feature_mm: 0.8}` — as label/value
 * pairs a table primitive can render.
 *
 * "Flat" is load-bearing: every value must itself be renderable as a scalar by
 * `formatValue`, so a nested object cannot sneak a `JSON.stringify` back in one
 * level down. A map with even one unrenderable member is `null` here and its
 * caller falls back to the disclosure, which is the honest place for a shape
 * this file does not know.
 *
 * Insertion order is the server's order and is preserved: a fact map's order is
 * the engine's, and re-sorting it would be the client asserting a ranking.
 */
export interface FactPair {
  readonly key: string;
  readonly value: string;
}

export function readFactMap(value: unknown): readonly FactPair[] | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  const entries = Object.entries(value as Record<string, unknown>);
  if (entries.length === 0) return null;
  const pairs: FactPair[] = [];
  for (const [key, member] of entries) {
    const text = formatValue(member);
    if (text === null) return null;
    pairs.push({ key, value: text });
  }
  return pairs;
}

/**
 * Visible width for the header pin and composer artifact chips. The full ref
 * stays on `title` / `data-value` / `data-context-value`. 34 glyphs still ate
 * the build-state chip at 1280px.
 */
export const CHIP_REF_WIDTH = 22;

/**
 * `artifact:<kind>:<algo>:<digest>` — the only ref grammar the pin and the
 * composer chips spend their width on. Spending it on `artifact:build:` is what
 * printed `artifact:buil…` in a 22-glyph chip (#57).
 */
const ARTIFACT_REF = /^artifact:([^:]+):([^:]+):(.+)$/;

/**
 * A content-addressed ref, shortened for a chip while staying identifiable.
 *
 * Artifact refs print `kind · <digest prefix>` so the operator sees the hash,
 * not the scheme. Other strings keep head and tail, never a bare `.slice(-10)`:
 * `ScriptEditor`'s status bar shipped two different refs both rendered
 * `.slice(-10)`, which collided on the fixture and printed the same hash twice
 * with no labels (§4.7).
 */
export function formatRef(ref: string, width = 34): string {
  const artifact = ARTIFACT_REF.exec(ref);
  if (artifact !== null) {
    const kind = artifact[1] ?? "";
    const digest = artifact[3] ?? "";
    const prefix = digest.slice(0, 8);
    // A COLON, not a middle dot (2026-09-20). `build · d266f257` reads as two
    // peers; `build: d266f257` reads as a labelled value, which is what it is.
    const compact = `${kind}: ${prefix}`;
    if (compact.length <= width) return compact;
    // A long kind (build-checkpoint) still yields the digest, not the scheme.
    if (prefix.length > 0 && prefix.length <= width) return prefix;
    return digest.slice(0, Math.max(0, width));
  }
  if (ref.length <= width) return ref;
  const tail = 8;
  // Below `tail + 2` there is no room for a head, an ellipsis and a tail, and
  // `slice(0, negative)` counts from the END — which is how `formatRef(head, 8)`
  // printed a 40-glyph sha plus an ellipsis plus its own last eight bytes into
  // the 44px header bar. A width that small can only be a prefix.
  if (width < tail + 2) return ref.slice(0, width);
  return `${ref.slice(0, width - tail - 1)}…${ref.slice(-tail)}`;
}

/**
 * A git object id, abbreviated the way git abbreviates one: a prefix.
 *
 * An oid is not a content-addressed ref with a scheme in front of it, so the
 * head-and-tail treatment `formatRef` gives a ref says nothing extra here — the
 * first bytes are what `git show` takes and what a reader recognises.
 */
export function formatOid(oid: string, width = 8): string {
  return oid.length <= width ? oid : oid.slice(0, width);
}

/**
 * A last-observed timestamp as a reader should see it (§23.8, #94).
 *
 * Today prints a clock. Any other day prints a date or a relative age — a bare
 * `toLocaleTimeString()` on a three-day-old observation reads as this afternoon.
 * `data-value` still carries the raw epoch; this is presentation only.
 */
export function formatObservedAt(epochSeconds: number, now: Date = new Date()): string {
  const at = new Date(epochSeconds * 1000);
  if (Number.isNaN(at.getTime())) return String(epochSeconds);
  const sameDay =
    at.getFullYear() === now.getFullYear() &&
    at.getMonth() === now.getMonth() &&
    at.getDate() === now.getDate();
  if (sameDay) return at.toLocaleTimeString();
  const deltaDays = Math.round((at.getTime() - now.getTime()) / 86_400_000);
  if (deltaDays !== 0 && Math.abs(deltaDays) < 7) {
    return new Intl.RelativeTimeFormat(undefined, { numeric: "auto" }).format(deltaDays, "day");
  }
  return at.toLocaleDateString();
}

/**
 * A created time as `hh:mm`, for the §7.1 C6 no-remembered-prompt tab title
 * (`orchestrator · 14:32`). Deliberately not `formatObservedAt`: a tab title is
 * a stable name, and a name that mutates from a clock into "yesterday" as the
 * page sits open renames the tab under the reader. Presentation only — the
 * epoch stays on the projection.
 */
export function formatClock(epochSeconds: number): string {
  const at = new Date(epochSeconds * 1000);
  if (Number.isNaN(at.getTime())) return String(epochSeconds);
  return `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
}

/** A byte count, for the §8 pager. Decimal units, because the server counts bytes. */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes)) return String(bytes);
  if (bytes < 1000) return `${String(bytes)} B`;
  if (bytes < 1000 * 1000) return `${formatNumber(bytes / 1000)} kB`;
  return `${formatNumber(bytes / (1000 * 1000))} MB`;
}
