import { useId, useRef, useState } from "react";
import type { DocumentCatalogEntry } from "@/lib/api/client";
import { archiveCopy } from "./copy";

export function DocumentCatalogRow({
  document,
  ticker,
  inCompanyGroup,
  selected,
  selectionDisabled,
  onSelect,
  focused,
  focusDisabled,
  onFocusToggle,
  onOpen,
  onRename,
  active,
}: {
  document: DocumentCatalogEntry;
  ticker: string | null;
  /** The group already names the company, so the row leaves it out. */
  inCompanyGroup: boolean;
  selected: boolean;
  selectionDisabled: boolean;
  onSelect: () => void;
  focused: boolean;
  focusDisabled: boolean;
  onFocusToggle?: () => void;
  onOpen: (action: "edit" | "original") => void;
  onRename: () => void;
  active: boolean;
}) {
  const shortTitle = inCompanyGroup ? document.sec_title : undefined;
  const filing = document.sec_sidebar_title;
  const title = shortTitle
    ? [shortTitle, filing].filter(Boolean).join(" · ")
    : (filing ?? document.title);
  const copy = archiveCopy.catalog;
  const actionsId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const [placement, setPlacement] = useState<"above" | "below" | null>(null);
  const expanded = placement !== null;
  const hasOriginal = document.original_url !== null;
  const actionClass =
    "block w-full rounded-lg px-3 py-2 text-left text-sm text-muted hover:bg-surface-raised hover:text-ink";
  return (
    <li className="group relative my-0.5 flex min-w-0 items-center gap-1 rounded-lg pl-2 hover:bg-surface-raised has-[[aria-expanded=true]]:bg-surface-raised">
      <input
        aria-label={copy.selectDocument + ": " + title}
        type="checkbox"
        className="size-3.5 shrink-0 accent-accent"
        checked={selected}
        disabled={selectionDisabled}
        onChange={onSelect}
      />
      <button
        type="button"
        className="min-w-0 flex-1 truncate px-1.5 py-2 text-left text-sm text-muted hover:text-ink aria-current:text-accent"
        aria-label={title}
        aria-current={active ? "page" : undefined}
        title={document.title}
        onClick={() => onOpen(hasOriginal ? "original" : "edit")}
      >
        {shortTitle ? (
          <>
            <span className="line-clamp-2 whitespace-normal">{shortTitle}</span>
            {filing && (
              <span className="block truncate text-xs text-subtle">
                {filing}
              </span>
            )}
          </>
        ) : (
          title
        )}
      </button>
      {!hasOriginal && !document.sec_sidebar_title && (
        <span
          className="shrink-0 rounded bg-surface-raised px-1 text-[10px] font-medium text-subtle"
          title={copy.html}
        >
          HTML
        </span>
      )}
      {ticker && (
        <span className="shrink-0 text-[11px] font-semibold tracking-wide text-subtle">
          {ticker}
        </span>
      )}
      {onFocusToggle && (
        <button
          type="button"
          aria-label={archiveCopy.focus.focus + ": " + title}
          title={archiveCopy.focus.focus}
          aria-pressed={focused}
          disabled={focusDisabled}
          onClick={onFocusToggle}
          className="grid size-6 shrink-0 place-items-center rounded text-subtle hover:text-accent aria-pressed:bg-accent-tint aria-pressed:text-accent disabled:opacity-40"
        >
          <svg
            width="15"
            height="15"
            viewBox="0 0 24 24"
            fill={focused ? "currentColor" : "none"}
            stroke="currentColor"
            strokeWidth="1.7"
            aria-hidden="true"
          >
            <path d="M12 3 14.8 9l6.6.8-4.9 4.6 1.3 6.6L12 17.6 6.2 21l1.3-6.6-4.9-4.6 6.6-.8Z" />
          </svg>
        </button>
      )}
      <div
        className="relative mr-1 shrink-0"
        onBlur={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget)) setPlacement(null);
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape" && expanded) {
            e.preventDefault();
            setPlacement(null);
            trigger.current?.focus();
          }
        }}
      >
        <button
          type="button"
          ref={trigger}
          aria-label={copy.documentActions + " " + title}
          aria-expanded={expanded}
          aria-controls={actionsId}
          title="Document actions"
          className="grid size-8 shrink-0 cursor-pointer place-items-center rounded-lg text-muted hover:bg-surface-raised hover:text-ink focus-visible:outline-2 focus-visible:outline-accent aria-expanded:bg-accent-tint aria-expanded:text-accent"
          onClick={(e) => {
            if (expanded) {
              setPlacement(null);
              return;
            }
            const button = e.currentTarget;
            button.focus({ preventScroll: true });
            const bounds = button.closest("section")?.getBoundingClientRect();
            const rect = button.getBoundingClientRect();
            setPlacement(
              bounds &&
                bounds.bottom - rect.bottom < 205 &&
                rect.top - bounds.top > 205
                ? "above"
                : "below",
            );
          }}
        >
          <svg
            width="20"
            height="20"
            viewBox="0 0 20 20"
            fill="currentColor"
            aria-hidden="true"
          >
            <circle cx="4" cy="10" r="1.7" />
            <circle cx="10" cy="10" r="1.7" />
            <circle cx="16" cy="10" r="1.7" />
          </svg>
        </button>
        <div
          id={actionsId}
          hidden={!expanded}
          className={`absolute right-0 z-20 w-48 rounded-xl border border-line-strong bg-surface p-1 shadow-xl ${placement === "above" ? "bottom-full mb-1" : "top-full mt-1"}`}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => setPlacement(null)}
        >
          <p className="px-3 py-1 text-xs text-subtle">
            {document.processing
              ? copy.statuses[document.processing.state]
              : copy.notProcessed}
          </p>
          {hasOriginal && (
            <button
              className={actionClass}
              type="button"
              onClick={() => onOpen("original")}
            >
              {copy.openOriginal}
            </button>
          )}
          <button
            className={actionClass}
            type="button"
            onClick={() => onOpen("edit")}
          >
            Edit document info
          </button>
          <button className={actionClass} type="button" onClick={onRename}>
            Rename document
          </button>
          {hasOriginal && (
            <a
              className={actionClass}
              aria-label={copy.openOriginal + ": " + title}
              href={`/documents/${document.document_id}/versions/${document.document_version_id}`}
              target="_blank"
              rel="noopener noreferrer"
            >
              Open in new tab ↗
            </a>
          )}
        </div>
      </div>
    </li>
  );
}
