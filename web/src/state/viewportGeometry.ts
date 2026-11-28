// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0

/**
 * How many solids the loaded GLB has, published by `Viewport` for the stage
 * rail's Explode control (2026-11-28). The rail is the viewport's sibling, so
 * it cannot read the loaded document directly; `null` means nothing is loaded.
 */

type Listener = () => void;

let meshCount: number | null = null;
const listeners = new Set<Listener>();

export const viewportGeometryStore = {
  getSnapshot: (): number | null => meshCount,
  subscribe(listener: Listener): () => void {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
  setMeshCount(next: number | null): void {
    if (next === meshCount) return;
    meshCount = next;
    for (const listener of listeners) listener();
  },
};
