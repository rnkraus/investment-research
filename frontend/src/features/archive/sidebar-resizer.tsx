import { useRef, useSyncExternalStore, type KeyboardEvent } from "react";

import { archiveCopy } from "./copy";
import {
  limitSidebarWidth,
  saveSidebarWidth,
  setSidebarWidth,
  sidebarLimits,
} from "./sidebar-width";

const STEP = 16;

function subscribe(onChange: () => void) {
  window.addEventListener("resize", onChange);
  return () => window.removeEventListener("resize", onChange);
}

/** The right edge of the document sidebar. Most of it lies outside, beside the scrollbar. */
export function SidebarResizer({
  panelId,
  width,
}: {
  readonly panelId: string;
  readonly width: number | null;
}) {
  const viewport = useSyncExternalStore(
    subscribe,
    () => window.innerWidth,
    () => 1280,
  );
  const start = useRef<{ x: number; width: number } | null>(null);
  const { min, max } = sidebarLimits(viewport);
  const shown = limitSidebarWidth(
    width ?? Math.min(320, viewport * 0.21),
    viewport,
  );

  function finish() {
    if (!start.current) return;
    start.current = null;
    saveSidebarWidth();
  }

  function onKeyDown(event: KeyboardEvent) {
    const next = {
      ArrowLeft: shown - STEP,
      ArrowRight: shown + STEP,
      Home: min,
      End: max,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    setSidebarWidth(limitSidebarWidth(next, viewport));
    saveSidebarWidth();
  }

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-controls={panelId}
      aria-label={archiveCopy.catalog.resizeDocuments}
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuenow={shown}
      tabIndex={0}
      title={archiveCopy.catalog.resizeHint}
      onKeyDown={onKeyDown}
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        // Without this the browser would select text while dragging.
        event.preventDefault();
        event.currentTarget.setPointerCapture(event.pointerId);
        start.current = { x: event.clientX, width: shown };
      }}
      onPointerMove={(event) => {
        if (!start.current || event.clientX === start.current.x) return;
        const moved = start.current.width + event.clientX - start.current.x;
        setSidebarWidth(limitSidebarWidth(moved, viewport));
      }}
      onPointerUp={finish}
      onLostPointerCapture={finish}
      onDoubleClick={() => {
        setSidebarWidth(null);
        saveSidebarWidth();
      }}
      className="group/resize absolute inset-y-0 -right-2 z-20 w-2.5 cursor-col-resize touch-none focus-visible:outline-none"
    >
      <span
        aria-hidden="true"
        className="ml-px block h-full w-0.5 group-hover/resize:bg-accent group-focus-visible/resize:bg-accent group-active/resize:bg-accent"
      />
    </div>
  );
}
