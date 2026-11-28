// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
// Explicit operator file admission, never a composer attachment or agent tool.
import { apiJson } from "./client";
import type { FileAdmissionResult } from "./types";

export type FileCategory = "reference" | "import";
export type ScanUnits = "mm" | "cm" | "m" | "in";
export const FILE_LIMIT = 8_388_608;
const references = new Set(["txt", "md", "png", "jpg", "jpeg"]);
const imports = new Set(["step", "stp", "stl", "ply", "obj", "off", "xyz"]);
const scaled = new Set(["stl", "ply", "obj", "off", "xyz"]);

/** Client-side readiness only. The server and core make the admission decision. */
export function fileAdmissionError(file: File | null, category: FileCategory, units: ScanUnits | ""): string | null {
  if (file === null) return "Choose a file explicitly; held chat images are not project evidence.";
  const name = file.name;
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(name) || name.includes("..")) {
    return "Use an ASCII filename (1–128 characters), without paths, colon or '..'.";
  }
  const ext = name.slice(name.lastIndexOf(".") + 1).toLowerCase();
  if (category === "reference" && !references.has(ext)) {
    return "References accept .txt, .md, .png, .jpg or .jpeg. PDF is not admitted via browser.";
  }
  if (category === "import" && !imports.has(ext)) {
    return "Imports accept .step, .stp, .stl, .ply, .obj, .off or .xyz.";
  }
  if (file.size < 1 || file.size > FILE_LIMIT) return "File must contain 1–8,388,608 bytes.";
  if (category === "import" && scaled.has(ext) && units === "") {
    return "Declare scan/mesh units explicitly; orientation and alignment are not inferred.";
  }
  return null;
}

export interface FileSubmission {
  readonly file: File;
  readonly category: FileCategory;
  readonly units: ScanUnits | "";
  readonly key: string;
}

/** One attempt only. Caller owns key lifetime and must never automatically retry. */
export function registerFile({ file, category, units, key }: FileSubmission): Promise<FileAdmissionResult> {
  const error = fileAdmissionError(file, category, units);
  if (error !== null) return Promise.reject(new Error(error));
  const headers: Record<string, string> = {
    "Content-Type": "application/octet-stream",
    "Idempotency-Key": key,
    "X-Heph-Filename": file.name,
    "X-Heph-Kind": category,
  };
  if (category === "import" && !/\.(step|stp)$/i.test(file.name)) headers["X-Heph-Units"] = units;
  return apiJson<FileAdmissionResult>("/files", { method: "POST", headers, body: file });
}
