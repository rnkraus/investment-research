// The width of the document sidebar is a preference of this browser. It holds no archive data.
const STORAGE_KEY = "document-sidebar-width";
const MIN_WIDTH = 256;
const MAX_WIDTH = 720;
// The research view keeps more than half of the window.
const MAX_SHARE = 0.45;

export function sidebarLimits(viewport: number) {
  return {
    min: MIN_WIDTH,
    max: Math.max(
      MIN_WIDTH,
      Math.min(MAX_WIDTH, Math.round(viewport * MAX_SHARE)),
    ),
  };
}

export function limitSidebarWidth(width: number, viewport: number) {
  const { min, max } = sidebarLimits(viewport);
  return Math.min(max, Math.max(min, Math.round(width)));
}

export function parseSidebarWidth(value: string | null): number | null {
  const width = value && /^\d{1,4}$/.test(value) ? Number(value) : 0;
  return width >= MIN_WIDTH && width <= MAX_WIDTH ? width : null;
}

const listeners = new Set<() => void>();
let current: number | null | undefined;

export function subscribeSidebarWidth(onChange: () => void) {
  listeners.add(onChange);
  return () => {
    listeners.delete(onChange);
  };
}

/** Return the chosen width, or null for the default width. */
export function readSidebarWidth(): number | null {
  if (current === undefined) {
    try {
      current = parseSidebarWidth(window.localStorage.getItem(STORAGE_KEY));
    } catch {
      current = null;
    }
  }
  return current;
}

export function setSidebarWidth(width: number | null) {
  current = width;
  for (const listener of listeners) listener();
}

export function saveSidebarWidth() {
  try {
    if (current == null) window.localStorage.removeItem(STORAGE_KEY);
    else window.localStorage.setItem(STORAGE_KEY, String(current));
  } catch {
    // Without storage the width lasts until the page is reloaded.
  }
}
