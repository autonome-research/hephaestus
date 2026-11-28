// Synthetic lease races only; real geometry is verified by the HTTP/Chromium proof.
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { ScanComparisonPanel } from "../src/components/inspector/ScanComparisonPanel";
import { keys } from "../src/api/queries";
import { workspaceStore } from "../src/state/react";
import { DEFAULT_STATE } from "../src/state/workspace";
import { TOKEN_STORAGE_KEY } from "../src/api/token";
const cleanup: Array<() => void> = [];
afterEach(() => { cleanup.splice(0).forEach(f=>f()); vi.unstubAllGlobals(); workspaceStore.reset(DEFAULT_STATE); sessionStorage.clear(); });
const tick = async () => { await act(async () => { await new Promise(r=>setTimeout(r, 15)); }); };
for (const late of [false, true]) it(`same artifact/new source without observed stale; late=${late}`, async () => {
  sessionStorage.setItem(TOKEN_STORAGE_KEY, "synthetic");
  workspaceStore.reset({...DEFAULT_STATE, part:"leg"});
  let identity="server-source-a", offline=false, reads=0, release!:()=>void;
  const receipt=(id:string)=>({status:"ok",build_input_identity:id,comparison_input_identity:"server-comparison-"+id,
    part:{name:"leg",artifact_ref:"same-mesh"},scan:{path:"leg.stl",units:"mm",sha256:"mesh",canonical_hash:"canonical"},
    build_inputs:{script:id,imports:{"leg.stl":"mesh"}},distance:{part_artifact_ref:"same-mesh"},orientation_declaration:"as_posed_declared",align:"as_posed"});
  vi.stubGlobal("fetch",vi.fn(async (url:string)=>{
    if(url.endsWith("/build")){if(offline)throw Error("offline");return Response.json({status:"ok",current:true,stale:false,artifact_ref:"same-mesh",build_input_identity:identity,geometry_count:1,geometries:[]});}
    if(url.includes("scan-comparison")){reads++;const id=new URL(url,"http://test").searchParams.get("build_input_identity")!;
      if(late&&reads===1)await new Promise<void>(r=>{release=r;}); return Response.json(receipt(id));}
    throw Error("unexpected request");
  }));
  const client=new QueryClient({defaultOptions:{queries:{retry:false}}});const host=document.createElement("div");document.body.append(host);const root=createRoot(host);
  act(()=>root.render(<QueryClientProvider client={client}><ScanComparisonPanel/></QueryClientProvider>));cleanup.push(()=>{act(()=>root.unmount());host.remove();client.clear();});await tick();await tick();
  const input=host.querySelector('input')!;act(()=>{Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value")!.set!.call(input,"leg.stl");input.dispatchEvent(new Event("input",{bubbles:true}));});
  const select=host.querySelector('select')!;act(()=>{select.value="mm";select.dispatchEvent(new Event("change",{bubbles:true}));host.querySelector<HTMLInputElement>('input[type=checkbox]')!.click();});await tick();
  act(()=>host.querySelector('button')!.click());await tick();await tick();
  if(!late)expect(host.querySelector('[data-scan-comparison="sampled"]')).not.toBeNull();
  identity="server-source-b";await act(async()=>{await client.invalidateQueries({queryKey:keys.build("leg")});});await tick();
  if(late){release();await tick();}
  expect(host.querySelector('[data-scan-numbers]')).toBeNull();
  for(let i=0;i<3;i++){await act(async()=>{await client.invalidateQueries({queryKey:keys.build("leg")});});await tick();expect(host.querySelector('[data-scan-numbers]')).toBeNull();}
  // Even a later return to a previous identity must not resurrect a discarded receipt.
  identity="server-source-a";await act(async()=>{await client.invalidateQueries({queryKey:keys.build("leg")});});await tick();expect(reads).toBe(1);expect(host.querySelector('[data-scan-numbers]')).toBeNull();
  act(()=>host.querySelector('button')!.click());await tick();expect(host.querySelector('[data-scan-numbers]')).not.toBeNull();
  offline=true;await act(async()=>{await client.invalidateQueries({queryKey:keys.build("leg")});});await tick();expect(host.querySelector('[data-scan-numbers]')).toBeNull();
  offline=false;await act(async()=>{await client.invalidateQueries({queryKey:keys.build("leg")});});await tick();expect(host.querySelector('[data-scan-numbers]')).toBeNull();expect(reads).toBe(2);
  act(()=>workspaceStore.reset({...DEFAULT_STATE,part:"other"}));await tick();expect(host.querySelector('[data-scan-numbers]')).toBeNull();
});
