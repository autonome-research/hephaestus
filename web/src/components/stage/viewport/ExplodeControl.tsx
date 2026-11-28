// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
//
// Explode, docked in the stage rail (2026-11-28).
//
// It used to be a card in the viewport's bottom band, which took a full row of
// the well even when the part could not explode, and on one-solid parts it
// vanished entirely so the feature read as removed. Now it is one rail icon
// beside grid / wireframe / ortho: pressed while the model is exploded, it opens
// a small non-modal panel with the slider. No scrim — the point of dragging the
// slider is watching the model move. On a single solid the icon is disabled and
// says why.

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { copy } from "../../../copy";
import { useWorkspace, workspaceStore } from "../../../state/react";
import { viewportGeometryStore } from "../../../state/viewportGeometry";
import { Button, Slider } from "../../../system";
import styles from "./ExplodeControl.module.css";

const STEP = 0.01;

export function ExplodeControl(): React.JSX.Element {
  const t = useWorkspace((s) => s.explode_t);
  const meshCount = useSyncExternalStore(
    viewportGeometryStore.subscribe,
    viewportGeometryStore.getSnapshot,
    viewportGeometryStore.getSnapshot,
  );
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement | null>(null);
  // A loaded single solid cannot separate. While nothing is loaded the control
  // stays usable so an exploded `t` from the URL can still be returned to 0.
  const single = meshCount !== null && meshCount <= 1 && t === 0;

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "Escape") setOpen(false);
    };
    const onPointer = (event: PointerEvent): void => {
      if (root.current !== null && !root.current.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onPointer);
    };
  }, [open]);

  if (single) {
    return (
      <div className={styles["root"]} data-explode-t={t} data-explode-unavailable="">
        <Button
          variant="toggle"
          pressed={false}
          icon="explode"
          iconLabel={copy.viewport.explode.label}
          disabled
          reason={copy.viewport.explode.noop}
          data-explode-toggle=""
        />
      </div>
    );
  }

  return (
    <div className={styles["root"]} ref={root} data-explode-t={t}>
      <Button
        variant="toggle"
        pressed={open || t > 0}
        icon="explode"
        iconLabel={copy.viewport.explode.label}
        title={copy.viewport.explode.label}
        onClick={() => {
          setOpen((was) => !was);
        }}
        data-explode-toggle=""
      />
      {open ? (
        <div className={styles["panel"]} role="group" aria-label={copy.viewport.explode.label} data-explode-panel="">
          <Slider
            className={styles["slider"]}
            label={copy.viewport.explode.label}
            value={t}
            min={0}
            max={1}
            step={STEP}
            data-testid="explode-slider"
            onChange={(next) => {
              workspaceStore.update({ explode_t: next });
            }}
          />
          {t === 0 ? (
            <Button variant="quiet" disabled reason={copy.viewport.explode.resetDisabled}>
              {copy.viewport.explode.reset}
            </Button>
          ) : (
            <Button
              variant="quiet"
              data-explode-reset=""
              onClick={() => {
                workspaceStore.update({ explode_t: 0 });
              }}
            >
              {copy.viewport.explode.reset}
            </Button>
          )}
        </div>
      ) : null}
    </div>
  );
}
