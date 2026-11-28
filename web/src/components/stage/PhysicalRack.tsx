// Physical rack mode in the existing stage. Only explicit clicks can capture/export.
import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { readGlbGeometry } from "../../viewport/glb";
import { NoWebglError, ViewportEngine } from "../../viewport/engine";
import { downloadExport } from "../../api/exports";
import { submissionKey } from "../../api/exports";
import { rackAction, verifiedRackCurrent, rackHistory, rackSnapshot, verifiedRackFile } from "../../api/physicalRack";
import type { RackSnapshot } from "../../api/physicalRack";
import type { ExportOutput } from "../../api/exports";
import styles from "./PhysicalRack.module.css";

const currentKey = ["physical-rack", "current"] as const;
const historyKey = ["physical-rack", "history"] as const;
const fresh = (updated: number) => updated !== 0 && Date.now() - updated < 5000;
const notice = (error: unknown) => error instanceof Error ? error.message : String(error);

function RackCanvas({ file, snapshot, onSelect }: {
  file: ExportOutput; snapshot: RackSnapshot; onSelect: (id: string) => void;
}): React.JSX.Element {
  // Parent keys this component by immutable snapshot + renderer identity.
  // Refetch object identity is not camera/explode/selection intent.
  const snapshotAtMount = useRef(snapshot).current;
  const canvas = useRef<HTMLCanvasElement>(null);
  const engine = useRef<ViewportEngine | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [explode, setExplode] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => {
    const element = canvas.current;
    if (element === null) return;
    let live = true;
    let observer: ResizeObserver | null = null;
    try {
      const scene = new ViewportEngine(element, { onCameraSettled: () => {} });
      engine.current = scene;
      observer = new ResizeObserver(() => {
        if (element.clientWidth && element.clientHeight) scene.resize(element.clientWidth, element.clientHeight);
      });
      observer.observe(element);
      void verifiedRackFile(file.blob).then(async bytes => {
        if (!live) return;
        const geometry = readGlbGeometry(bytes);
        const physical = new Set(snapshotAtMount.instances.filter(row => row.role === "physical").map(row => row.id));
        if (!geometry.mesh_count || geometry.solids.some(s => !s.label || !physical.has(s.label.split("/")[0] ?? ""))) {
          throw new Error("Renderer labels do not match this frozen physical census");
        }
        const index = await scene.load(bytes, geometry, () => live);
        if (!live || index === null) return;
        if (index.nodes.length !== geometry.mesh_count) throw new Error("Renderer mesh census incomplete");
        scene.resize(element.clientWidth, element.clientHeight);
        scene.frame("iso", false);
        setLoaded(true);
      }).catch(e => { if (live) setFailure(notice(e)); });
    } catch (e) { if (live) setFailure(e instanceof NoWebglError ? "WebGL unavailable" : notice(e)); }
    return () => { live = false; observer?.disconnect(); engine.current?.dispose(); engine.current = null; };
  }, [file.blob, snapshotAtMount]);
  return <div className={styles.canvasHost}>
    <canvas ref={canvas} className={styles.canvas} aria-label="Whole physical rack, millimetres Z-up"
      onClick={event => {
        const index = engine.current?.pickSolid(event.clientX, event.clientY);
        const solid = engine.current?.solidIndex()?.bySolid.get(index ?? -1)?.solid;
        if (!solid?.label) return;
        setSelected(solid.label);
        onSelect(solid.label.split("/")[0] ?? solid.label);
      }} />
    <div className={styles.canvasTools}>
      {failure ? <strong role="alert">Rack renderer refused: {failure}</strong> : !loaded ? "Loading verified renderer…" :
        <><span>Whole rack · mm / Z-up · {selected ?? "select a solid"}</span>
        <label>Explode <input type="range" min="0" max="1" step="0.01" value={explode}
          onChange={e => { const value = Number(e.target.value); setExplode(value); engine.current?.setExplode(value); }} /></label>
        <button type="button" onClick={() => engine.current?.frame("iso", explode > 0)}>Fit rack</button></>}
    </div>
  </div>;
}

/** Read failure and in-flight poll REMOVE current eligibility; previous data is historical only. */
export function PhysicalRack(): React.JSX.Element {
  const client = useQueryClient();
  const current = useQuery({ queryKey: currentKey, queryFn: ({ signal }) => verifiedRackCurrent(signal),
    refetchInterval: 3000, retry: false, refetchOnWindowFocus: true });
  const history = useQuery({ queryKey: historyKey, queryFn: ({ signal }) => rackHistory(signal),
    refetchInterval: 3000, retry: false });
  const [held, setHeld] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [action, setAction] = useState<"check" | "export" | null>(null);
  const [uncertain, setUncertain] = useState<{ kind: "check" | "export"; key: string; body: object } | null>(null);
  const [message, setMessage] = useState("");
  const currentReady = !current.isError && !current.isFetching && fresh(current.dataUpdatedAt) &&
    current.data?.state === "current" && current.data.current !== null;
  const activeRef = held ?? current.data?.current?.artifact_ref ?? null;
  const frozen = useQuery({ queryKey: ["physical-rack", "snapshot", activeRef],
    queryFn: ({ signal }) => rackSnapshot(activeRef!, signal), enabled: activeRef !== null, retry: false });
  // A successful immutable read remains inspection content even when its
  // current-authority lease expires or a later read fails. Never grant green
  // from retained bytes; freshness continues to gate eligibility separately.
  const snapshot = frozen.data?.artifact_ref === activeRef ? frozen.data.snapshot : null;
  const eligible = currentReady && held === null && activeRef === current.data?.current?.artifact_ref &&
    snapshot !== null && !frozen.isError && !frozen.isFetching && fresh(frozen.dataUpdatedAt) &&
    !history.isError && !history.isFetching && fresh(history.dataUpdatedAt);
  const historical = !eligible || held !== null;
  const packages = history.data?.exports.filter(row => row.snapshot_ref === activeRef) ?? [];
  const pack = packages.at(-1);
  const renderer = pack?.outputs.find(file => file.path.endsWith(".renderer.glb"));
  // A late response to a former ref cannot restore a current badge: both query key
  // and current pointer must match, and all three reads must have completed afresh.
  useEffect(() => { if (!currentReady) return; void client.invalidateQueries({ queryKey: ["physical-rack", "snapshot", current.data?.current?.artifact_ref] });
  }, [current.dataUpdatedAt]);
  const act = async (kind: "check" | "export", replay = false) => {
    if (action !== null) return;
    if (!replay && uncertain !== null) { setMessage("Resolve the uncertain operation first; explicit same-key replay only."); return; }
    if (!replay && kind === "export" && !eligible) { setMessage("No verified current rack. Select a historical package for read-only download, or explicitly reconcile and capture."); return; }
    const intent = replay && uncertain?.kind === kind ? uncertain : { kind, key: submissionKey(), body: {} };
    setAction(kind); setMessage("");
    try {
      await rackAction(kind, intent.body, intent.key);
      setUncertain(null);
      await Promise.all([client.invalidateQueries({ queryKey: currentKey }), client.invalidateQueries({ queryKey: historyKey })]);
      setMessage(`${kind === "check" ? "Capture" : "Export"} completed; verifying current inputs.`);
    } catch (e) {
      // An unknown post-effect cannot be called rejected or silently resent.
      setUncertain(intent);
      setMessage(`${kind} uncertain/refused: ${notice(e)}. Check current/history; replay SAME key manually if needed.`);
      void client.invalidateQueries({ queryKey: currentKey });
      void client.invalidateQueries({ queryKey: historyKey });
    } finally { setAction(null); }
  };
  const [preview, setPreview] = useState<string | null>(null);
  const [previewName, setPreviewName] = useState("");
  const openBom = async (output: ExportOutput) => {
    try {
      if (output.bytes > 2_000_000) throw new Error("BOM too large for inline preview; download it");
      const bytes = await verifiedRackFile(output.blob);
      const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
      setPreview(output.path.endsWith(".json") ? JSON.stringify(JSON.parse(text), null, 2) : text);
      setPreviewName(output.filename);
    } catch (e) { setMessage(notice(e)); }
  };
  return <section className={styles.root} aria-label="Physical rack" data-rack-state={eligible ? "current" : "historical-or-unverified"}>
    <header className={styles.head}>
      <strong>Physical rack · {eligible ? "CURRENT — verified inputs" : held ? "PINNED HISTORICAL" : current.isError ? "UNVERIFIED — read failed" : current.data?.state === "stale" ? "STALE — inputs changed" : "NOT VERIFIED"}</strong>
      <span>Bounded foreground poll 3 s; reads in flight/errors revoke current eligibility. No auto-check/build/export.</span>
      <button type="button" disabled={action !== null || uncertain !== null} onClick={() => void act("check")}>Capture (explicit)</button>
      <button type="button" disabled={action !== null || uncertain !== null || !eligible || packages.length > 0} onClick={() => void act("export")}>Export whole package</button>
      {packages.length > 0 && eligible && <span>Package already committed for this snapshot; download its immutable members.</span>}
      {uncertain && <button type="button" disabled={action !== null} onClick={() => void act(uncertain.kind, true)}>Replay {uncertain.kind} · same key</button>}
      <button type="button" disabled={action !== null} onClick={() => { setHeld(null); setSelected(null); }}>Follow current</button>
    </header>
    {message && <p role="status">{message}</p>}
    {current.data?.current?.stale.length ? <p role="alert">Current pointer stale: {current.data.current.stale.join("; ")}</p> : null}
    <div className={styles.body}>
      <div className={styles.scene}>
        {renderer && snapshot && activeRef ? <RackCanvas key={`${activeRef}:${renderer.blob}`} file={renderer} snapshot={snapshot} onSelect={setSelected} /> :
          <p role="status">No committed renderer for this snapshot. Capture and export explicitly; GET never tessellates or publishes.</p>}
        <p>Snapshot: {activeRef ?? "none"} · source spec revision: {snapshot?.inputs.spec ?? "unverified"} · {snapshot?.units ?? "mm"} / Z-up. {historical ? "Historical or unverified; no current checks." : "Current."}</p>
      </div>
      <div className={styles.details}>
        <h3>Physical census / BOM {historical ? "(historical or unverified)" : "(current)"}</h3>
        {snapshot ? <>
          <p>{snapshot.rack_id} · Synthetic envelope only; NOT vendor/DGX, thermal, structural, airflow, load or cable-bend certification. Material, mass and vendor unknown.</p>
          <p>Class totals: {JSON.stringify(snapshot.class_totals)}</p>
          <ul>{snapshot.instances.map(row => <li key={row.id}>
            <button type="button" onClick={() => setSelected(row.id)} aria-pressed={selected === row.id}>{row.id}</button>
            {" "}{row.definition} · {row.component_class} · {row.role === "physical" ? "PHYSICAL" : "REFERENCE ONLY — excluded from physical/purchase totals"}
            {selected === row.id && <pre>Placement: {JSON.stringify(row.transform)}</pre>}
          </li>)}</ul>
          <h4>BOM rows</h4><ul>{snapshot.bom.map(row => <li key={row.definition}>{row.definition}: {row.quantity} · {row.instance_ids.join(", ")} · material/mass/vendor unknown</li>)}</ul>
          <h4>Shared assembly checks · {snapshot.checks.constraints.length} recorded {historical ? "historical, not current" : "current"}</h4>
          <p>States: {JSON.stringify(snapshot.checks.counts)} · blocking: {snapshot.checks.blocking.join(", ") || "none at capture"}</p>
          <ol>{snapshot.checks.constraints.map(row => <li key={row.id}>{row.id} · {row.kind} · {row.state} · residual {JSON.stringify(row.residual)} {row.reason ?? ""} {row.detail ?? ""}</li>)}</ol>
          <h4>Registered reference identity (not purchase parts)</h4>
          <pre>{JSON.stringify(snapshot.inputs.references, null, 2)}</pre>
          <h4>Frozen definition source/build identities</h4><pre>{JSON.stringify(snapshot.inputs.parts, null, 2)}</pre>
          <h4>Provenance</h4><pre>{JSON.stringify(snapshot.provenance, null, 2)}</pre>
        </> : <p>Snapshot read pending/refused; no green checks or BOM.</p>}
        <h3>Committed whole-rack packages · {history.data?.total_bytes ?? "unknown"} bytes retained</h3>
        <p>Only committed package members can be downloaded. No unpin/delete here. Separate project checks, CAM and scans are not rack checks.</p>
        {history.data?.exports.map(row => <div key={row.op_id} className={styles.package}>
          <button type="button" onClick={() => { setHeld(row.snapshot_ref); setSelected(null); }}>Pin package</button>
          <span> {row.historical || row.snapshot_ref !== current.data?.current?.artifact_ref || !currentReady ? "HISTORICAL / UNVERIFIED" : "current"} · {row.snapshot_ref} · source input {JSON.stringify(row.source_input_hashes)}</span>
          <ul>{row.outputs.map(output => <li key={output.blob}>{output.path} · {output.bytes} bytes · {output.blob}{" "}
            <button type="button" onClick={() => void downloadExport(output).catch(e => setMessage(notice(e)))}>Download</button>
            {output.path.endsWith(".bom.json") || output.path.endsWith(".bom.md") ?
              <button type="button" onClick={() => void openBom(output)}>Preview text</button> : null}</li>)}</ul>
        </div>)}
        {preview !== null && <section aria-label="BOM text preview"><h4>{previewName} · verified bytes, escaped text</h4><button onClick={() => setPreview(null)}>Close preview</button><pre>{preview}</pre></section>}
      </div>
    </div>
  </section>;
}
