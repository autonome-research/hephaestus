// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
// An explicit, read-only comparison. Core supplies all numbers and provenance;
// this panel neither aligns nor samples meshes nor triggers a build or a prompt.
import { useEffect, useRef, useState } from "react";
import { apiJson } from "../../api/client";
import { useVerifiedBuild } from "../../api/queries";
import { useWorkspace } from "../../state/react";
import { Fact } from "../Fact";

type ScanReading = {
  readonly status: "ok";
  readonly build_input_identity: string;
  readonly comparison_input_identity: string;
  readonly part: { readonly name: string; readonly artifact_ref: string };
  readonly scan: { readonly path: string; readonly sha256: string; readonly canonical_hash: string; readonly units: string };
  readonly distance: Readonly<Record<string, number | string | null>>;
  readonly align: string;
  readonly orientation_declaration: string;
  readonly build_inputs: { readonly script: string; readonly imports: Readonly<Record<string, string>> };
  readonly scope: string;
};

export function ScanComparisonPanel(): React.JSX.Element {
  const part = useWorkspace((state) => state.part);
  const { query: build, verified } = useVerifiedBuild(part);
  const [scan, setScan] = useState("");
  const [units, setUnits] = useState("");
  const [orientation, setOrientation] = useState(false);
  const [reading, setReading] = useState<ScanReading | null>(null);
  const [failure, setFailure] = useState("");
  const [pending, setPending] = useState(false);
  const request = useRef(0);
  const identity = build.data?.build_input_identity;
  // A fresh poll can skip every intermediate stale state. The complete server
  // lease (including source) invalidates receipts AND outstanding responses.
  useEffect(() => { request.current += 1; setReading(null); setFailure(""); setPending(false); }, [part, identity]);
  // Once an external edit/read failure has been observed, even a later revert
  // to the very same content-addressed artifact must not resurrect its old
  // reading. A slow prior response belongs to the invalidated request lease.
  useEffect(() => {
    if (build.data?.stale === true || build.isError) {
      request.current += 1;
      setReading(null);
      setPending(false);
    }
  }, [build.data?.stale, build.isError]);
  const fresh = verified && !!identity && reading?.build_input_identity === identity &&
    !!reading.comparison_input_identity && build.data?.artifact_ref !== null &&
    reading?.part.name === part && reading.part.artifact_ref === build.data?.artifact_ref &&
    reading.scan.path === scan && reading.scan.units === units && orientation &&
    reading.orientation_declaration === "as_posed_declared" &&
    reading.build_inputs.imports[scan] === reading.scan.sha256 &&
    reading.distance.part_artifact_ref === reading.part.artifact_ref;
  const run = async () => {
    if (!part || !verified || !identity || !orientation || !scan || !units || pending) return;
    const serial = ++request.current;
    setPending(true); setReading(null); setFailure("");
    const query = new URLSearchParams({ scan, units, orientation: "as_posed_declared", build_input_identity: identity });
    try {
      const result = await apiJson<ScanReading>(`/parts/${encodeURIComponent(part)}/scan-comparison?${query}`, {
        signal: AbortSignal.timeout(90_000), cache: "no-store",
      });
      if (serial === request.current) {
        if (result.build_input_identity !== identity || !result.comparison_input_identity) {
          setFailure("Comparison input lease changed; compare explicitly again");
        } else setReading(result);
      }
    } catch (error) {
      if (serial === request.current) setFailure(error instanceof Error ? error.message : "Comparison refused");
    } finally { if (serial === request.current) setPending(false); }
  };
  const numbers = ["scan_to_part_mean_mm", "scan_to_part_max_mm", "part_to_scan_mean_mm", "part_to_scan_max_mm",
    "part_to_scan_upper_bound_mm", "scan_samples", "part_samples", "part_to_scan_method", "part_to_scan_bias", "part_to_scan_refusal"] as const;
  return <section data-scan-comparison={pending ? "pending" : fresh ? "sampled" : "unverified"} aria-label="Synthetic scan comparison" style={{ padding: "var(--gap-inline)" }}>
    <h3>Scan comparison — sampled evidence</h3>
    <p>Private synthetic cosmetic/research shape only. Not a clinical fit, patient measurement, continuous-surface guarantee, load-bearing or manufacturing result. A mirror must be authored in the part script: it is not a rigid alignment.</p>
    <label>Imported STL filename <input aria-label="Imported scan filename" value={scan} onChange={event => { setScan(event.target.value); request.current += 1; setReading(null); setPending(false); }} placeholder="leg-left.stl" /></label>{" "}
    <label>Declared units <select aria-label="Comparison units" value={units} onChange={event => { setUnits(event.target.value); request.current += 1; setReading(null); setPending(false); }}><option value="">Choose units</option><option value="mm">mm</option><option value="cm">cm</option><option value="m">m</option><option value="in">in</option></select></label>
    <label><input type="checkbox" checked={orientation} onChange={event => { setOrientation(event.target.checked); request.current += 1; setReading(null); setPending(false); }} /> I declared the source orientation and as-posed coordinate alignment; no orientation is inferred.</label>
    <button type="button" disabled={!part || !verified || !identity || pending || !scan || !units || !orientation} onClick={() => { void run(); }}>Compare explicitly (may take up to 90 s)</button>
    {pending && <p role="status">Measuring two directions in core; no build or resend.</p>}
    {failure && <p role="alert">Comparison refused/unverified: {failure}</p>}
    {reading && !fresh && <p role="status">Historical comparison only — selection, source/build, scan declaration or freshness changed. Explicitly rebuild and compare again.</p>}
    {reading && fresh && <div data-scan-numbers="core" role="status">
      <p>Core comparison; {reading.scope}</p>
      <p>File <Fact source="scan.scan.path" value={reading.scan.path} />; units <Fact source="scan.scan.units" value={reading.scan.units} />; file SHA-256 <Fact source="scan.scan.sha256" value={reading.scan.sha256} mono />; canonical mesh <Fact source="scan.scan.canonical_hash" value={reading.scan.canonical_hash} mono /></p>
      <p>Authored source hash <Fact source="scan.build_inputs.script" value={reading.build_inputs.script} mono />; built mesh <Fact source="scan.part.artifact_ref" value={reading.part.artifact_ref} mono />; orientation declared; alignment <Fact source="scan.align" value={reading.align} />.</p>
      {numbers.map(field => <p key={field} data-scan-field={field}>{field}: <Fact source="scan.distance" value={reading.distance[field] === null || reading.distance[field] === undefined ? "unverified / unavailable" : String(reading.distance[field])} /></p>)}
      <p>Separate directed samples; an upper bound/refusal is not an exact measurement. No automatic comparison or fit verdict.</p>
    </div>}
    {!fresh && !pending && !failure && <p role="status">No current verified comparison. Explicit declaration, fresh build and measurement required.</p>}
  </section>;
}
