// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
// Synthetic test bytes; mocked HTTP is NOT a live browser/core/build proof.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FileAdmissionPanel } from "../src/components/inspector/FileAdmissionPanel";
import { fileAdmissionError } from "../src/api/files";
import { holdPastedToken } from "../src/api/token";
import { keys } from "../src/api/queries";

const receipt = { status: "ok", name: "handle.txt", kind: "reference", bytes: 12, sha256: `sha256:${"a".repeat(64)}`, identity: `artifact:reference:sha256:${"a".repeat(64)}`, admitted: true };
let host: HTMLDivElement;
let root: Root;
let client: QueryClient;
let fetchMock: ReturnType<typeof vi.fn>;
const file = (name = "handle.txt") => new File(["12 mm handle"], name, { type: "text/plain" });

async function settle(): Promise<void> { await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); }); }
function select(label: string): HTMLSelectElement { return host.querySelector(`select[aria-label="${label}"]`) as HTMLSelectElement; }
function button(text: string): HTMLButtonElement { return [...host.querySelectorAll("button")].find(b => b.textContent?.includes(text)) as HTMLButtonElement; }
async function choose(f: File): Promise<void> {
  const input = host.querySelector('input[type="file"]') as HTMLInputElement;
  Object.defineProperty(input, "files", { configurable: true, value: [f] });
  await act(async () => { input.dispatchEvent(new Event("change", { bubbles: true })); });
}
async function change(label: string, value: string): Promise<void> {
  const element = select(label);
  await act(async () => { element.value = value; element.dispatchEvent(new Event("change", { bubbles: true })); });
}
async function click(text: string): Promise<void> { await act(async () => { button(text).click(); }); await settle(); }

beforeEach(async () => {
  holdPastedToken("test-workspace-token");
  fetchMock = vi.fn(async () => new Response(JSON.stringify(receipt), { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  host = document.createElement("div"); document.body.append(host);
  root = createRoot(host);
  await act(async () => { root.render(<QueryClientProvider client={client}><FileAdmissionPanel /></QueryClientProvider>); });
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); client.clear(); vi.unstubAllGlobals(); });

describe("operator admission (synthetic bytes, mocked server receipt)", () => {
  it("sends actual File bytes and exact bearer/headers to real route; receipt is registration only", async () => {
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await choose(file());
    await click("Register selected file");
    expect(invalidate).toHaveBeenCalledWith({ queryKey: keys.project() });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: keys.parts() });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/files");
    expect(init.method).toBe("POST");
    expect(init.body).toBeInstanceOf(File);
    expect(await (init.body as File).text()).toBe("12 mm handle");
    const headers = new Headers(init.headers);
    expect(headers.get("Authorization")).toBe("Bearer test-workspace-token");
    expect(headers.get("Content-Type")).toBe("application/octet-stream");
    expect(headers.get("X-Heph-Kind")).toBe("reference");
    expect(headers.get("X-Heph-Filename")).toBe("handle.txt");
    expect(headers.has("X-Heph-Units")).toBe(false);
    expect(headers.get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/);
    expect(host.querySelector('[data-file-admission="admitted"]')?.textContent).toContain(receipt.sha256);
    expect(host.querySelector('[data-source="files.sha256"]')?.getAttribute("data-value")).toBe(receipt.sha256);
    expect(host.querySelector('[data-source="files.identity"]')?.getAttribute("data-value")).toBe(receipt.identity);
    expect(host.textContent).toContain("Registration only");
    expect(button("Register selected file").disabled).toBe(true);
  });

  it("requires explicit mesh units, without guessing; STEP forbids units on the wire", async () => {
    await change("File kind", "import");
    await choose(file("leg.stl"));
    expect(button("Register selected file").disabled).toBe(true);
    expect(host.textContent).toContain("Declare scan/mesh units explicitly");
    await change("Scan units", "mm");
    await click("Register selected file");
    expect(new Headers((fetchMock.mock.calls[0] as [string, RequestInit])[1].headers).get("X-Heph-Units")).toBe("mm");
    await click("Clear selection / error");
    await choose(file("leg.step"));
    expect(host.querySelector('[aria-label="Scan units"]')).toBeNull();
    await click("Register selected file");
    expect(new Headers((fetchMock.mock.calls[1] as [string, RequestInit])[1].headers).has("X-Heph-Units")).toBe(false);
  });

  it("selection does not upload; while in flight the file, kind and units are locked", async () => {
    await change("File kind", "import");
    await choose(file("leg.stl"));
    await change("Scan units", "mm");
    expect(fetchMock).not.toHaveBeenCalled();
    let resolve!: (response: Response) => void;
    // The mocked fetch promise deliberately remains unresolved while loading is asserted.
    // eslint-disable-next-line @typescript-eslint/no-misused-promises
    fetchMock.mockImplementationOnce(() => new Promise<Response>(r => { resolve = r; }));
    await act(async () => { button("Register selected file").click(); });
    expect(host.querySelector('[data-file-admission="uploading"]')).not.toBeNull();
    expect((host.querySelector('input[type="file"]') as HTMLInputElement).disabled).toBe(true);
    expect(select("File kind").disabled).toBe(true);
    expect(select("Scan units").disabled).toBe(true);
    expect(button("Clear selection / error").disabled).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await act(async () => { resolve(new Response(JSON.stringify({ ...receipt, kind: "mesh", name: "leg.stl" }), { status: 200 })); });
    expect(host.querySelector('[data-admitted-kind="mesh"]')?.textContent).toContain("Registration only");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("names rejection and clears it without resending", async () => {
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ status: "error", reason: "conflict", message: "target exists" }), { status: 409 }));
    await choose(file()); await click("Register selected file");
    expect(host.querySelector('[data-file-admission="rejected"] [role="alert"]')?.textContent).toContain("conflict: target exists");
    expect(host.textContent).not.toContain(receipt.sha256);
    await click("Clear selection / error");
    expect(host.querySelector('[role="alert"]')).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("lost response does not retry; only explicit replay sends SAME file, name and key", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("network failed"));
    await choose(file()); await click("Register selected file");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(host.querySelector('[data-file-admission="unknown"]')?.textContent).toContain("Admission is unknown");
    expect(button("Register selected file").disabled).toBe(true);
    await settle(); expect(fetchMock).toHaveBeenCalledTimes(1);
    await click("Explicit replay");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const first = (fetchMock.mock.calls[0] as [string, RequestInit])[1];
    const second = (fetchMock.mock.calls[1] as [string, RequestInit])[1];
    expect(second.body).toBe(first.body);
    expect(new Headers(second.headers).get("Idempotency-Key")).toBe(new Headers(first.headers).get("Idempotency-Key"));
    expect(host.querySelector('[data-file-admission="admitted"]')).not.toBeNull();
  });

  it("structured HTTP 500 after possible admission stays unknown until explicit same-key replay", async () => {
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ status: "error", reason: "internal_error", message: "Internal failure" }), { status: 500 }));
    await choose(file()); await click("Register selected file");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(host.querySelector('[data-file-admission="unknown"]')?.textContent).toContain("Admission is unknown");
    expect(button("Register selected file").disabled).toBe(true);
    await settle(); expect(fetchMock).toHaveBeenCalledTimes(1);
    await click("Explicit replay");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const first = (fetchMock.mock.calls[0] as [string, RequestInit])[1];
    const replay = (fetchMock.mock.calls[1] as [string, RequestInit])[1];
    expect(replay.body).toBe(first.body);
    expect(new Headers(replay.headers).get("Idempotency-Key")).toBe(new Headers(first.headers).get("Idempotency-Key"));
    expect(host.querySelector('[data-file-admission="admitted"]')).not.toBeNull();
  });

  it("rejects unsupported PDF, paths, empty and oversized files before transport", async () => {
    for (const f of [file("scan.pdf"), file("../scan.txt"), new File([], "empty.txt"), new File([new Uint8Array(8_388_609)], "huge.txt")]) {
      expect(fileAdmissionError(f, "reference", "")).not.toBeNull();
    }
    await choose(file("scan.pdf"));
    expect(button("Register selected file").disabled).toBe(true);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
