// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it, vi } from 'vitest';
import { Box3, BoxGeometry, Group, Mesh, MeshStandardMaterial, OrthographicCamera, Vector3 } from 'three';
import { GLTFLoader, type GLTF } from 'three/addons/loaders/GLTFLoader.js';
import type { PerspectiveCamera, Vector2 } from 'three';
import type * as Three from 'three';
import type { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { ViewportEngine } from '../src/viewport/engine';
import { framingFor, turntableEye } from '../src/viewport/scene';
vi.mock('three', async importOriginal => {
  const actual = await importOriginal<typeof Three>();
  return { ...actual, WebGLRenderer: class {
    size = new actual.Vector2(740, 430);
    setClearColor() {} setPixelRatio() {} render() {} dispose() {}
    setSize(x: number, y: number) { this.size.set(x, y); }
    getSize(target: Vector2) { return target.copy(this.size); }
  } };
});
// Test-only inspection of engine internals; no mutable browser hook is shipped.
type Internals = { bounds: Box3; explodedBounds: Box3; camera: OrthographicCamera | PerspectiveCamera; controls: OrbitControls };

type CameraFrame = { right: Vector3; up: Vector3; away: Vector3 };
function cameraFrame(live: Internals): CameraFrame {
  live.camera.updateMatrixWorld(true);
  const right = new Vector3(); const up = new Vector3(); const away = new Vector3();
  live.camera.matrixWorld.extractBasis(right, up, away);
  return { right: right.normalize(), up: up.normalize(), away: away.normalize() };
}

function mousePointer(type: "pointerdown" | "pointermove" | "pointerup", x: number, y: number, shiftKey = false, button = 0): MouseEvent {
  const event = new MouseEvent(type, { bubbles: true, button, clientX: x, clientY: y, shiftKey });
  Object.defineProperties(event, { pointerId: { value: 1 }, pointerType: { value: "mouse" } });
  return event;
}
describe('resize preserves camera intent', () => {
  for (const ortho of [true, false]) it(`Fit adapts projection without changing eye/target/up; held pose survives (${ortho})`, () => {
    const canvas = document.createElement('canvas'); document.body.append(canvas);
    const settled = vi.fn(); const engine = new ViewportEngine(canvas, { onCameraSettled: settled });
    const live = engine as unknown as Internals;
    try {
      live.bounds = new Box3(new Vector3(-600, -90, -20), new Vector3(600, 90, 20));
      engine.frame('iso', false); engine.setOrtho(ortho);
      const pose = () => ({ eye: live.camera.position.toArray(), up: live.camera.up.toArray(), target: live.controls.target.toArray() });
      const fitPose = pose();
      const target0 = new Vector3(...fitPose.target);
      const dir0 = new Vector3(...fitPose.eye).sub(target0).normalize();
      for (const width of [740, 616, 664, 483, 664, 740]) {
        engine.resize(width, 430);
        const half = framingFor(live.bounds, 'iso', width / 430)!.halfHeight;
        if (ortho) {
          // The orthographic camera never moves to fit: only its extents do.
          expect(pose()).toEqual(fitPose);
          expect(engine.scale()).toBeCloseTo(half, 8);
        } else {
          // A FIXED LENS fits by MOVING (2026-09-20). Requiring the eye to
          // hold still under perspective is requiring the fov to change, and
          // solving for a fov that matched the ortho half-height is exactly
          // what magnified the near half of the model off the canvas. What
          // still holds — and is what this case is protecting — is that the
          // view DIRECTION, the target and the up are the framing's.
          expect(pose().target).toEqual(fitPose.target);
          expect(pose().up).toEqual(fitPose.up);
          const dir = new Vector3(...pose().eye).sub(target0).normalize();
          expect(dir.x).toBeCloseTo(dir0.x, 9);
          expect(dir.y).toBeCloseTo(dir0.y, 9);
          expect(dir.z).toBeCloseTo(dir0.z, 9);
          // Stepping back to clear the bounding circle shows MORE than the
          // orthographic half-height, never less.
          expect(engine.scale()).toBeGreaterThanOrEqual(half);
        }
      }
      live.controls.dispatchEvent({ type: 'start' });
      live.controls.dispatchEvent({ type: 'end' });
      expect(engine.cameraSnapshot().fit).toBe(true); // click without camera movement
      settled.mockClear();
      live.controls.dispatchEvent({ type: 'start' });
      live.camera.position.add(new Vector3(22, -18, 10));
      live.controls.target.add(new Vector3(12, 6, -8));
      if (live.camera instanceof OrthographicCamera) live.camera.zoom = 1.7;
      else live.camera.fov *= 0.75;
      live.controls.update(); live.controls.dispatchEvent({ type: 'end' });
      expect(settled).toHaveBeenCalledOnce();
      const held = pose(); const scale = engine.scale(); const zoom = live.camera.zoom;
      for (const width of [740, 616, 664, 483, 664, 740]) {
        engine.resize(width, 350);
        expect(pose()).toEqual(held); expect(live.camera.zoom).toBe(zoom); expect(engine.scale()).toBeCloseTo(scale, 8);
      }
      expect(settled).toHaveBeenCalledOnce(); // resize is not a viewpoint/navigation write
      engine.frame('iso', false); engine.resize(483, 430);
      const refit = framingFor(live.bounds, 'iso', 483 / 430)!.halfHeight;
      // Orthographic re-fit lands exactly on the framing's half-height.
      // Perspective steps back far enough to clear the bounding CIRCLE, so it
      // necessarily shows more than the rectangle's half-height — that extra
      // is the fit, not a drift.
      if (ortho) expect(engine.scale()).toBeCloseTo(refit, 8);
      else expect(engine.scale()).toBeGreaterThanOrEqual(refit);
    } finally { engine.dispose(); canvas.remove(); }
  });
});

describe("camera restoration after a transient geometry retry", () => {
  for (const ortho of [true, false]) {
    it(`restores the actual orbit, pan and zoom after replacement framing (${ortho})`, () => {
      const canvas = document.createElement("canvas"); document.body.append(canvas);
      const engine = new ViewportEngine(canvas, { onCameraSettled: () => undefined });
      const live = engine as unknown as Internals;
      try {
        engine.resize(800, 600);
        live.bounds = new Box3(new Vector3(-60, -25, -10), new Vector3(60, 25, 10));
        engine.setOrtho(ortho);
        engine.frame("iso", false);
        live.controls.dispatchEvent({ type: "start" });
        live.camera.position.add(new Vector3(19, -11, 7));
        live.controls.target.add(new Vector3(6, 4, -3));
        if (live.camera instanceof OrthographicCamera) live.camera.zoom = 1.65;
        else live.camera.position.addScaledVector(
          live.camera.position.clone().sub(live.controls.target).normalize(),
          24,
        );
        live.controls.update();
        live.controls.dispatchEvent({ type: "end" });
        const held = engine.cameraSnapshot();
        expect(held.fit).toBe(false);

        // A successful replacement establishes fresh scene metadata without
        // navigating away from the operator-owned camera, even temporarily.
        live.bounds = new Box3(new Vector3(-120, -45, -15), new Vector3(120, 45, 15));
        const frames: unknown[] = [];
        engine.onFrame(() => frames.push(engine.cameraSnapshot()));
        engine.frame("+X", false, { preserveCamera: true });
        expect(frames).toEqual([held]);
        expect(engine.cameraSnapshot()).toEqual(held);
      } finally {
        engine.dispose();
        canvas.remove();
      }
    });
  }
});

describe("retry keeps live camera intent", () => {
  for (const fit of [true, false]) it(`stale A completion cannot mutate B's scene or camera (${fit})`, async () => {
    const canvas = document.createElement("canvas"); document.body.append(canvas);
    const engine = new ViewportEngine(canvas, { onCameraSettled: () => undefined });
    const live = engine as unknown as Internals;
    const payload = () => {
      const scene = new Group();
      const mesh = new Mesh(new BoxGeometry(120, 50, 20), new MeshStandardMaterial());
      scene.add(mesh);
      return { scene, parser: { associations: new Map([[mesh, { meshes: 0 }]]) } } as unknown as GLTF;
    };
    const documents = [payload(), payload(), payload()];
    let releaseA!: (gltf: GLTF) => void;
    const parse = vi.spyOn(GLTFLoader.prototype, "parseAsync")
      .mockResolvedValueOnce(documents[0]!)
      .mockImplementationOnce(() => new Promise<GLTF>((resolve) => { releaseA = resolve; }))
      .mockResolvedValueOnce(documents[2]!);
    const geometry = { mesh_count: 1, solids: [{ mesh_index: 0, solid_index: 7, label: "fixture", explode_offset: [40, 0, 0] as const, primitive_count: 1 }] };
    try {
      await engine.load(new ArrayBuffer(0), geometry);
      engine.frame("+Z", false);
      if (!fit) {
        live.controls.dispatchEvent({ type: "start" });
        live.camera.position.add(new Vector3(8, 6, 4));
        live.controls.target.add(new Vector3(3, 2, 1));
        live.camera.zoom = 1.7;
        live.controls.update(); live.controls.dispatchEvent({ type: "end" });
      }
      const before = engine.cameraSnapshot();
      expect(before.fit).toBe(fit);
      let owner = "A";
      const a = engine.load(new ArrayBuffer(0), geometry, () => owner === "A");
      owner = "B";
      const b = await engine.load(new ArrayBuffer(0), geometry, () => owner === "B");
      engine.frame("+X", false, { preserveCamera: true });
      expect(engine.cameraSnapshot()).toEqual(before);
      const bounds = engine.boundsBox();
      releaseA(documents[1]!);
      expect(await a).toBeNull();
      expect(engine.solidIndex()).toBe(b);
      expect(engine.boundsBox()).toEqual(bounds);
      expect(engine.cameraSnapshot()).toEqual(before);
      engine.resize(400, 600);
      expect(engine.cameraSnapshot().fit).toBe(fit);
      if (!fit) expect(engine.scale()).toBe(before.scale);
    } finally {
      engine.dispose(); canvas.remove(); parse.mockRestore();
      for (const gltf of documents) gltf.scene.traverse((object) => {
        if (object instanceof Mesh) {
          object.geometry.dispose();
          if (object.material instanceof MeshStandardMaterial) object.material.dispose();
        }
      });
    }
  });

  for (const ortho of [true, false]) it(`keeps later projection/resize and pending wheel motion (${ortho})`, () => {
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => { frames.push(callback); return frames.length; });
    vi.stubGlobal("cancelAnimationFrame", () => undefined);
    const drain = () => {
      for (let count = 0; frames.length > 0 && count < 400; count += 1) frames.shift()!(count * 16);
      expect(frames).toHaveLength(0);
    };
    const canvases = [document.createElement("canvas"), document.createElement("canvas")];
    const engines = canvases.map((canvas) => {
      document.body.append(canvas);
      const engine = new ViewportEngine(canvas, { onCameraSettled: () => undefined });
      (engine as unknown as Internals).bounds = new Box3(new Vector3(-60, -25, -10), new Vector3(60, 25, 10));
      engine.frame("iso", false); engine.setOrtho(ortho);
      return engine;
    });
    try {
      drain();
      for (const engine of engines) {
        engine.setOrtho(!ortho);
        engine.resize(640, 480);
        engine.canvas.dispatchEvent(new WheelEvent("wheel", { deltaY: -140 }));
      }
      const [retried, control] = engines as [ViewportEngine, ViewportEngine];
      const before = retried.cameraSnapshot();
      retried.frame("+X", false, { preserveCamera: true });
      expect(retried.cameraSnapshot()).toEqual(before);
      drain();
      expect(retried.cameraSnapshot()).toEqual(control.cameraSnapshot());
      expect(retried.cameraSnapshot()).not.toEqual(before);
      expect(retried.cameraSnapshot().fit).toBe(false);
      for (const engine of engines) engine.resize(400, 480);
      expect(retried.cameraSnapshot()).toEqual(control.cameraSnapshot());
    } finally {
      for (const engine of engines) engine.dispose();
      for (const canvas of canvases) canvas.remove();
    }
  });

  for (const ortho of [true, false]) for (const exploded of [false, true]) for (const fit of [true, false]) {
    it(`keeps ${fit ? "Fit" : "held"}, its real bounds/view, resize and projection (${ortho}, ${exploded})`, () => {
      const canvas = document.createElement("canvas"); document.body.append(canvas);
      const settled = vi.fn();
      const engine = new ViewportEngine(canvas, { onCameraSettled: settled });
      const live = engine as unknown as Internals;
      try {
        live.bounds = new Box3(new Vector3(-60, -25, -10), new Vector3(60, 25, 10));
        live.explodedBounds = new Box3(new Vector3(-240, -35, -20), new Vector3(240, 35, 20));
        engine.resize(800, 600);
        engine.setOrtho(ortho);
        engine.frame("+Z", exploded);
        if (!fit) {
          live.controls.dispatchEvent({ type: "start" });
          live.camera.position.add(new Vector3(19, -11, 7));
          live.controls.target.add(new Vector3(6, 4, -3));
          live.camera.zoom = 1.65;
          live.controls.update();
          live.controls.dispatchEvent({ type: "end" });
        }
        const before = engine.cameraSnapshot();
        expect(before.fit).toBe(fit);
        settled.mockClear();
        // The replacement has different extents. A transport retry must not
        // navigate, nor infer Fit's view/explode intent from a rounded UI name.
        const shift = new Vector3(45, -30, 20);
        live.bounds = new Box3(new Vector3(-120, -45, -15), new Vector3(120, 45, 15)).translate(shift);
        live.explodedBounds = new Box3(new Vector3(-480, -55, -25), new Vector3(480, 55, 25)).translate(shift);
        engine.frame("+X", !exploded, { preserveCamera: true });
        expect(engine.cameraSnapshot()).toEqual(before);
        if (ortho) {
          // Depth must cover the replacement from the RETAINED eye, rather
          // than the farther-away eye a temporary replacement fit would use.
          const bounds = (fit ? exploded : !exploded) ? live.explodedBounds : live.bounds;
          const depth = bounds.getCenter(new Vector3()).sub(live.camera.position)
            .dot(live.camera.getWorldDirection(new Vector3()));
          const radius = bounds.getSize(new Vector3()).length() / 2;
          expect(live.camera.near).toBeLessThanOrEqual(Math.max(depth - radius, 0.01));
          expect(live.camera.far).toBeGreaterThan(depth + radius);
        }
        for (const width of [400, 950]) {
          engine.resize(width, 600);
          const resized = engine.cameraSnapshot();
          expect(resized.fit).toBe(fit);
          expect(resized.zoom).toBe(before.zoom);
          expect(resized.target).toEqual(before.target);
          expect(resized.up).toEqual(before.up);
          if (!fit || ortho) expect(resized.eye).toEqual(before.eye);
          if (!fit) expect(resized.scale).toBe(before.scale);
          else {
            const framing = framingFor(exploded ? live.explodedBounds : live.bounds, "+Z", width / 600)!;
            if (ortho) expect(resized.scale).toBeCloseTo(framing.halfHeight, 10);
            else {
              // Z-up cameras stand a hair off the pole for the +Z view.
              const target = new Vector3(...framing.target);
              const expected = turntableEye(new Vector3(...framing.eye), target, framing.up).sub(target).normalize();
              const actual = new Vector3(...resized.eye).sub(new Vector3(...resized.target)).normalize();
              expect(actual.distanceTo(expected)).toBeLessThan(1e-12);
              expect(resized.scale).toBeCloseTo(Math.hypot(framing.halfWidth, framing.halfHeight) * 1.05 / Math.cos(35 * Math.PI / 360), 10);
            }
          }
        }
        const beforeToggle = engine.cameraSnapshot();
        engine.setOrtho(!ortho);
        expect(engine.cameraSnapshot().fit).toBe(fit);
        if (fit) {
          const switched = engine.cameraSnapshot();
          // Explicitly framing the actual intent must produce the same result
          // as projection navigation after retry (not +X / !exploded).
          engine.frame("+Z", exploded);
          expect(engine.cameraSnapshot()).toEqual(switched);
        } else {
          const switched = engine.cameraSnapshot();
          expect(switched.target).toEqual(beforeToggle.target);
          expect(switched.up).toEqual(beforeToggle.up);
          const beforeDirection = new Vector3(...beforeToggle.eye).sub(new Vector3(...beforeToggle.target)).normalize();
          const afterDirection = new Vector3(...switched.eye).sub(new Vector3(...switched.target)).normalize();
          expect(afterDirection.distanceTo(beforeDirection)).toBeLessThan(1e-12);
        }
        expect(settled).not.toHaveBeenCalled();
      } finally { engine.dispose(); canvas.remove(); }
    });
  }
});

describe("ordinary axis drag", () => {
  for (const view of ["iso", "+Z"]) for (const ortho of [true, false]) {
    it(`orbits as a turntable about world Z, pans on right/Shift drag, keeps Fit, and settles (${view}, ${ortho ? "ortho" : "perspective"})`, () => {
      const frames: FrameRequestCallback[] = [];
      vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => { frames.push(callback); return frames.length; });
      vi.stubGlobal("cancelAnimationFrame", () => undefined);
      const drain = () => {
        for (let count = 0; frames.length > 0 && count < 200; count += 1) frames.shift()!(count * 16);
        expect(frames, "camera animation did not settle").toHaveLength(0);
      };

      const canvas = document.createElement("canvas"); document.body.append(canvas);
      Object.defineProperty(canvas, "clientHeight", { value: 600 });
      Object.defineProperty(canvas, "clientWidth", { value: 800 });
      Object.assign(canvas, { setPointerCapture: () => undefined, releasePointerCapture: () => undefined });
      const settled = vi.fn(); const engine = new ViewportEngine(canvas, { onCameraSettled: settled });
      const live = engine as unknown as Internals;
      live.bounds = new Box3(new Vector3(-60, -25, -10), new Vector3(60, 25, 10));
      engine.resize(800, 600); engine.setOrtho(ortho); engine.frame(view, false); drain();

      const drag = (dx: number, dy: number, shift = false, button = 0) => {
        canvas.dispatchEvent(mousePointer("pointerdown", 400, 300, shift, button));
        document.dispatchEvent(mousePointer("pointermove", 400 + dx, 300 + dy, shift, button));
        document.dispatchEvent(mousePointer("pointerup", 400 + dx, 300 + dy, shift, button));
        drain();
      };
      const zUp = () => expect(live.camera.up.toArray()).toEqual([0, 0, 1]);

      try {
        // TURNTABLE (2026-11-28). A horizontal pointer move spins the eye
        // about WORLD Z through the target: the elevation is unchanged, the
        // camera stays Z-up, world Z still points up the screen, and the
        // screen's horizontal stays level — no roll, no corkscrew. Before the
        // fix the orbit axis was the framing's tilted screen-up, so from iso
        // this drag changed the elevation and rolled the horizon.
        let initial = cameraFrame(live);
        zUp();
        expect(initial.right.z).toBeCloseTo(0, 9);
        expect(initial.up.z).toBeGreaterThan(0);
        for (const dx of [60, 60, -150]) {
          drag(dx, 0);
          const after = cameraFrame(live);
          zUp();
          expect(after.away.z).toBeCloseTo(initial.away.z, 9);
          expect(after.right.z).toBeCloseTo(0, 9);
          expect(after.up.z).toBeGreaterThan(0);
          expect(after.up.z).toBeCloseTo(initial.up.z, 9);
          expect(live.controls.update()).toBe(false);
        }
        let after = cameraFrame(live);
        expect(after.right.dot(initial.right)).toBeLessThan(0.999); // it did spin

        // A vertical pointer move rotates around the initial screen-right axis.
        engine.frame(view, false); drain(); initial = cameraFrame(live);
        drag(0, -60); after = cameraFrame(live);
        zUp();
        expect(after.away.dot(initial.right)).toBeCloseTo(0, 9);
        expect(after.right.dot(initial.right)).toBeCloseTo(1, 9);
        expect(after.away.z).toBeLessThan(initial.away.z);
        expect(live.controls.update()).toBe(false);

        // Right drag and Shift+left drag pan: eye and target translate
        // together, in the screen plane, without changing the view direction.
        for (const [shift, button] of [[true, 0], [false, 2]] as const) {
          engine.frame(view, false); drain(); initial = cameraFrame(live);
          const target = live.controls.target.clone(); const eye = live.camera.position.clone();
          drag(60, 35, shift, button); after = cameraFrame(live);
          zUp();
          expect(after.away.dot(initial.away)).toBeCloseTo(1, 12);
          expect(live.controls.target.distanceTo(target)).toBeGreaterThan(0);
          const eyeShift = live.camera.position.clone().sub(eye);
          const targetShift = live.controls.target.clone().sub(target);
          expect(eyeShift.distanceTo(targetShift)).toBeCloseTo(0, 10);
          expect(targetShift.dot(initial.away)).toBeCloseTo(0, 9);
          expect(live.controls.update()).toBe(false);
        }

        // An explicit view/Fit wins even when invoked before damping's queued
        // frames run; old inertia must not pull the newly framed camera away.
        engine.frame(view, false); drain();
        const fitted = engine.cameraSnapshot();
        canvas.dispatchEvent(mousePointer("pointerdown", 400, 300));
        document.dispatchEvent(mousePointer("pointermove", 460, 300));
        document.dispatchEvent(mousePointer("pointerup", 460, 300));
        engine.frame(view, false); drain();
        const reframed = engine.cameraSnapshot();
        expect(reframed.eye).toEqual(fitted.eye);
        expect(reframed.target).toEqual(fitted.target);
        expect(reframed.up).toEqual(fitted.up);
        expect(reframed.fit).toBe(true);
        expect(live.controls.update()).toBe(false);
        expect(settled).toHaveBeenCalled();
      } finally { engine.dispose(); canvas.remove(); }
    });
  }
});

/*
 * §5.5's projection toggle, and the size it must not change.
 *
 * "Toggling the projection must not steal an orbit" is the engine's rule, and
 * for an ORBITED camera it is the whole rule. For a camera still on its
 * framing it was implemented as a conversion — a fov and a distance into a
 * half-height — which preserved the pose and changed the SIZE, because the
 * perspective fit steps back far enough to clear the bounding CIRCLE while the
 * orthographic one fits the rectangle. The part came out smaller than
 * `heph render` draws it, which is the join G4.5 measures across.
 */
describe("the projection toggle", () => {
  type Live = { bounds: Box3; camera: OrthographicCamera | PerspectiveCamera; controls: OrbitControls };

  it("re-frames a camera that is still on its framing, and holds an orbited one", () => {
    const canvas = document.createElement("canvas"); document.body.append(canvas);
    const engine = new ViewportEngine(canvas, { onCameraSettled: () => undefined });
    const live = engine as unknown as Live;
    try {
      live.bounds = new Box3(new Vector3(-600, -90, -20), new Vector3(600, 90, 20));
      engine.resize(740, 430);
      engine.setOrtho(false);
      engine.frame("iso", false);
      expect(engine.cameraSnapshot().fit).toBe(true);

      // Still fitted: the orthographic camera lands on the framing's own
      // half-height rather than on a half-height read off the fixed lens.
      engine.setOrtho(true);
      const half = framingFor(live.bounds, "iso", 740 / 430)!.halfHeight;
      expect(engine.scale()).toBeCloseTo(half, 8);
      expect(engine.cameraSnapshot().fit).toBe(true);

      // Orbited: the pose is the operator's and the toggle leaves it alone.
      live.controls.dispatchEvent({ type: "start" });
      live.camera.position.add(new Vector3(31, -17, 9));
      live.controls.update();
      live.controls.dispatchEvent({ type: "end" });
      expect(engine.cameraSnapshot().fit).toBe(false);
      const held = live.camera.position.toArray();
      engine.setOrtho(false);
      const after = new Vector3(...live.camera.position.toArray());
      const target = live.controls.target;
      const before = new Vector3(...held).sub(target).normalize();
      const now = after.clone().sub(target).normalize();
      expect(now.x).toBeCloseTo(before.x, 9);
      expect(now.y).toBeCloseTo(before.y, 9);
      expect(now.z).toBeCloseTo(before.z, 9);
      expect(engine.cameraSnapshot().fit).toBe(false);
    } finally { engine.dispose(); canvas.remove(); }
  });
});
