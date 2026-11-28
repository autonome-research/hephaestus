// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
// Project evidence is an operator action, separate from held composer images.
import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { WorkspaceError } from "../../api/client";
import { fileAdmissionError, registerFile, type FileCategory, type FileSubmission, type ScanUnits } from "../../api/files";
import { uuid7 } from "../../api/idempotency";
import { keys } from "../../api/queries";
import type { FileAdmissionResult } from "../../api/types";
import { formatBytes } from "../../system";
import { Fact } from "../Fact";

export function FileAdmissionPanel(): React.JSX.Element {
  const client = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [category, setCategory] = useState<FileCategory>("reference");
  const [units, setUnits] = useState<ScanUnits | "">("");
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<FileAdmissionResult | null>(null);
  const [failure, setFailure] = useState("");
  const [lost, setLost] = useState<FileSubmission | null>(null);
  const [status, setStatus] = useState<"idle" | "uploading" | "admitted" | "rejected" | "unknown">("idle");
  const error = fileAdmissionError(file, category, units);
  const clear = () => {
    if (pending) return;
    if (input.current) input.current.value = "";
    setFile(null);
    setResult(null);
    setFailure("");
    setLost(null);
    setStatus("idle");
  };
  const change = () => {
    setResult(null);
    setFailure("");
    setLost(null);
    setStatus("idle");
  };
  const submit = async (submission: FileSubmission) => {
    setPending(true);
    setStatus("uploading");
    setFailure("");
    setLost(null);
    try {
      const receipt = await registerFile(submission);
      setResult(receipt);
      setStatus("admitted");
      // Refetch shared project/part authority, never merge the receipt into a
      // fabricated reference/import list. Backend v1 has no HTTP list route.
      void client.invalidateQueries({ queryKey: keys.project() });
      void client.invalidateQueries({ queryKey: keys.parts() });
    } catch (cause) {
      // A 5xx can follow actual registry admission but precede REST receipt
      // commit. A structured error body does not prove that nothing happened.
      // Neither network failures nor server faults may mint a fresh key here.
      if (cause instanceof WorkspaceError && cause.status >= 400 && cause.status < 500 && cause.status !== 408) {
        setStatus("rejected");
        setFailure(`${cause.reason}: ${cause.message}`);
      } else {
        setStatus("unknown");
        setLost(submission);
        setFailure("Response lost or server failure. Admission is unknown; no automatic retry. Explicit replay uses the same file and key.");
      }
    } finally {
      setPending(false);
    }
  };
  return (
    <section aria-label="Project file admission" data-file-admission={status} style={{ padding: "var(--gap-inline)" }}>
      <h3>Project reference / scan file</h3>
      <p>Operator-selected project evidence. Held chat images stay local here; this does not send a prompt or create a session.</p>
      <label>Kind <select aria-label="File kind" value={category} disabled={pending} onChange={(event) => {
        setCategory(event.target.value as FileCategory); setUnits(""); change();
      }}><option value="reference">Reference / blueprint</option><option value="import">Scan / CAD import</option></select></label>{" "}
      <label>Choose file <input ref={input} aria-label="Choose project file" type="file" disabled={pending} accept={category === "reference" ? ".txt,.md,.png,.jpg,.jpeg" : ".step,.stp,.stl,.ply,.obj,.off,.xyz"} onChange={(event) => { setFile(event.target.files?.[0] ?? null); change(); }} /></label>
      {category === "import" && file !== null && !/\.(step|stp)$/i.test(file.name) && <label>Scan / mesh units <select aria-label="Scan units" value={units} disabled={pending} onChange={(event) => { setUnits(event.target.value as ScanUnits | ""); change(); }}><option value="">Choose units (required for mesh / points)</option><option value="mm">mm</option><option value="cm">cm</option><option value="m">m</option><option value="in">in</option></select></label>}
      <p>{file === null ? "No file selected" : `${file.name} · ${formatBytes(file.size)} (${file.size} bytes)`}</p>
      {file !== null && error !== null && <p role="status">Not ready: {error}</p>}
      <button type="button" disabled={pending || error !== null || status === "admitted" || status === "unknown"} onClick={() => {
        if (file !== null) void submit({ file, category, units, key: uuid7() });
      }}>Register selected file</button>{" "}
      {status === "unknown" && lost !== null && <button type="button" disabled={pending} onClick={() => { void submit(lost); }}>Explicit replay (same bytes and key)</button>}{" "}
      <button type="button" disabled={pending} onClick={clear}>Clear selection / error</button>
      {status === "uploading" && <p role="status">Uploading actual bytes; awaiting registration response…</p>}
      {failure !== "" && <p role="alert">{failure}</p>}
      {result !== null && <div role="status" data-admitted-kind={result.kind}>
        <p>Registered <Fact source="files.name" value={result.name} /> as <Fact source="files.kind" value={result.kind} /> (<Fact source="files.bytes" value={result.bytes} /> bytes). {result.replayed ? "Ledger replay confirmed." : ""}</p>
        <p>SHA-256: <Fact source="files.sha256" value={result.sha256} mono /></p><p>Registry identity: <Fact source="files.identity" value={result.identity} mono /></p>
        <p>Registration only. Geometry build, render, alignment, scan checks and manufacturing fitness are not established. No editable part was created.</p>
      </div>}
      <p>HTTP limit: 8 MiB. PDF is not admitted in browser. Mesh/point units must be declared; STEP uses its own units. No automatic retries.</p>
    </section>
  );
}
