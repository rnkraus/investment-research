"use client";

import { type ReactNode, useId, useRef } from "react";

export type FollowUpMode = "off" | "standard" | "ai";
export const DEFAULT_FOLLOW_UP_MODE: FollowUpMode = "ai";
const choices = [
  ["off", "Off", "Treat each question independently."],
  [
    "standard",
    "Standard",
    "Resolve clear references using the preceding question.",
  ],
  [
    "ai",
    "AI-assisted",
    "Use rules first, then let Luna clarify eligible questions automatically. This may incur a charge.",
  ],
] as const;

export function ComposerTool({
  name,
  icon,
  highlight,
  children,
  description,
  iconOnly = false,
}: {
  name: string;
  icon: ReactNode;
  highlight: boolean;
  children: ReactNode;
  description?: string;
  iconOnly?: boolean;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  return (
    <>
      <button
        ref={trigger}
        type="button"
        popoverTarget={id}
        aria-label={name}
        title={description ? name + " · " + description : name}
        className={`inline-flex h-9 shrink-0 items-center justify-center gap-1.5 rounded-lg px-2 text-xs font-medium hover:bg-surface-raised hover:text-ink focus-visible:outline-2 focus-visible:outline-accent ${highlight ? "bg-accent-tint text-accent" : "text-muted"}`}
      >
        <svg
          viewBox="0 0 24 24"
          width="17"
          height="17"
          fill="none"
          stroke="currentColor"
          strokeLinecap="round"
          strokeLinejoin="round"
          strokeWidth="1.8"
          aria-hidden="true"
        >
          {icon}
        </svg>
        {!iconOnly && (
          <span className="hidden @min-[46rem]:inline">{name}</span>
        )}
      </button>
      <div
        popover="auto"
        id={id}
        role="group"
        aria-label={name}
        onBeforeToggle={(event) => {
          const panel = event.currentTarget;
          if (event.newState !== "open" || !trigger.current) return;
          const rect = trigger.current.getBoundingClientRect();
          // A closed popover has no measurable width. Clamp it in CSS before first paint.
          panel.style.left = `clamp(12px, ${rect.left}px, 100vw - var(--panel-width) - 12px)`;
          const below = window.innerHeight - rect.bottom;
          const down = below > rect.top;
          panel.style.top = down ? rect.bottom + 8 + "px" : "auto";
          panel.style.bottom = down
            ? "auto"
            : window.innerHeight - rect.top + 8 + "px";
          panel.style.maxHeight =
            Math.max(80, (down ? below : rect.top) - 20) + "px";
        }}
        className="fixed inset-auto m-0 [--panel-width:18rem] w-(--panel-width) max-w-[calc(100vw-1.5rem)] overflow-y-auto overscroll-contain rounded-2xl border border-line-strong bg-surface p-4 text-sm text-ink shadow-xl"
      >
        <h3 className="mb-3 text-sm font-semibold">{name}</h3>
        {children}
      </div>
    </>
  );
}

export function SearchSettingsTool({
  custom,
  children,
}: {
  custom: boolean;
  children: ReactNode;
}) {
  return (
    <ComposerTool
      name="Search settings"
      highlight={custom}
      description={custom ? "Custom" : "Default"}
      icon={
        <>
          <path d="M3 7h3m4 0h11M3 17h11m4 0h3" />
          <circle cx="8" cy="7" r="2" />
          <circle cx="16" cy="17" r="2" />
        </>
      }
    >
      {children}
    </ComposerTool>
  );
}

export function ComposerTools({
  children,
  custom,
  mode = "off",
  onModeChange,
}: {
  children?: ReactNode;
  custom: boolean;
  mode?: FollowUpMode;
  onModeChange?: (value: FollowUpMode) => void;
}) {
  const group = useId();
  return (
    <div className="flex shrink-0 items-center gap-0.5">
      {children && (
        <SearchSettingsTool custom={custom}>{children}</SearchSettingsTool>
      )}
      <ComposerTool
        name="Follow-ups"
        description={choices.find(([value]) => mode === value)?.[1]}
        highlight={mode !== DEFAULT_FOLLOW_UP_MODE}
        icon={<path d="M9 5 4 10l5 5M4 10h10a6 6 0 0 1 6 6v3" />}
      >
        {choices.map(([value, label, hint]) => (
          <label
            key={value}
            className="flex cursor-pointer gap-3 rounded-lg py-2 has-disabled:cursor-default has-disabled:opacity-60"
          >
            <input
              type="radio"
              name={group}
              value={value}
              aria-label={label}
              checked={mode === value}
              disabled={!onModeChange && value !== "off"}
              onChange={() => onModeChange?.(value)}
              className="mt-1 self-start accent-accent"
            />
            <span>
              {label}
              <span className="mt-0.5 block text-xs leading-5 text-muted">
                {hint}
              </span>
            </span>
          </label>
        ))}
        <p className="mt-2 border-t border-line pt-3 text-xs leading-5 text-subtle">
          {onModeChange
            ? "Follow-ups can use up to three previous questions, searches and verified answers. Only current sources count as evidence."
            : "Follow-ups require a connected chat history. This workspace currently handles each question independently."}
        </p>
      </ComposerTool>
    </div>
  );
}
