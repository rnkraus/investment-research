import {
  useId,
  useLayoutEffect,
  useRef,
  useSyncExternalStore,
  type ReactNode,
} from "react";

import { archiveCopy } from "./copy";
import { SidebarResizer } from "./sidebar-resizer";
import { readSidebarWidth, subscribeSidebarWidth } from "./sidebar-width";

const narrowScreen = "(width < 64rem)";

function subscribe(onChange: () => void) {
  const media = window.matchMedia(narrowScreen);
  media.addEventListener("change", onChange);
  return () => media.removeEventListener("change", onChange);
}

export function WorkspaceSidebar({
  side,
  expanded,
  onToggle,
  disabled,
  children,
}: {
  readonly side: "left" | "right";
  readonly expanded: boolean;
  readonly onToggle: () => void;
  readonly disabled?: boolean;
  readonly children: ReactNode;
}) {
  const mobile = useSyncExternalStore(
    subscribe,
    () => window.matchMedia(narrowScreen).matches,
    () => false,
  );
  const drawer = useRef<HTMLDialogElement>(null);
  const panelId = useId();
  const left = side === "left";
  const visible = !mobile && expanded;
  // Keep the panel mounted across breakpoints so filter drafts survive resizing.
  useLayoutEffect(() => {
    const panel = drawer.current;
    if (!panel) return;
    if (panel.matches(":modal")) panel.close();
    panel.open = visible;
  }, [mobile, visible]);
  const label = left
    ? visible
      ? archiveCopy.catalog.hideDocuments
      : archiveCopy.catalog.showDocuments
    : visible
      ? "Hide filters"
      : "Show filters";
  const position = left
    ? visible
      ? "right-3"
      : "left-3"
    : visible
      ? "left-3"
      : "right-3";
  const chosen = useSyncExternalStore(
    subscribeSidebarWidth,
    readSidebarWidth,
    () => null,
  );
  const resized = left && visible && chosen !== null;
  const width = left
    ? "lg:w-[clamp(16rem,21vw,20rem)]"
    : "lg:w-[clamp(17rem,21vw,20rem)]";

  return (
    <div
      className={`shrink-0 ${visible ? "relative " + width : "lg:relative lg:w-0"}`}
      style={
        // A smaller window narrows the sidebar without changing the saved width.
        resized ? { width: `clamp(16rem, ${chosen}px, 45vw)` } : undefined
      }
    >
      <button
        type="button"
        aria-controls={panelId}
        aria-expanded={mobile ? undefined : expanded}
        aria-haspopup={mobile ? "dialog" : undefined}
        title={label}
        aria-label={label}
        disabled={disabled}
        onClick={() => (mobile ? drawer.current?.showModal() : onToggle())}
        className={`fixed top-2 z-10 grid size-11 place-items-center rounded-lg border border-line bg-surface text-ink lg:absolute lg:top-3 lg:size-9 lg:border-0 lg:bg-transparent lg:text-muted hover:bg-surface-raised hover:text-ink focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50 ${position} ${left ? "max-lg:left-1" : "max-lg:right-1"}`}
      >
        <svg
          aria-hidden="true"
          width="21"
          height="21"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.7"
          strokeLinecap="round"
        >
          <rect x="2.5" y="4" width="19" height="16" rx="3" />
          <path d={left ? "M9 4v16" : "M15 4v16"} />
        </svg>
      </button>
      <dialog
        ref={drawer}
        id={panelId}
        aria-label={left ? "Documents and chats" : "Filters"}
        className={`m-0 max-h-none max-w-none bg-surface p-0 text-ink backdrop:bg-black/50 lg:static lg:h-full lg:w-full max-lg:fixed max-lg:top-0 max-lg:h-dvh max-lg:w-[min(90vw,22rem)] ${left ? "left-0 right-auto" : "left-auto right-0"}`}
      >
        <aside
          aria-label={left ? "Documents and chats" : "Filters"}
          className={`flex h-full min-w-0 flex-col border-line ${left ? "border-r" : "border-l"}`}
        >
          {mobile && (
            <button
              type="button"
              onClick={() => drawer.current?.close()}
              aria-label={left ? "Close documents" : "Close filters"}
              className={`absolute top-3 grid size-9 place-items-center rounded-lg text-xl hover:bg-surface-raised ${left ? "right-3" : "left-3"}`}
            >
              ×
            </button>
          )}
          {children}
        </aside>
      </dialog>
      {left && visible && <SidebarResizer panelId={panelId} width={chosen} />}
    </div>
  );
}
