"use client";

import { useId, useState } from "react";

import type { ArchiveFilters } from "@/lib/api/client";

export type PublicationDates = Pick<
  ArchiveFilters,
  "published_from" | "published_to"
>;

export function PublicationDateFilter({
  applied,
  disabled,
  onApply,
}: {
  readonly applied: PublicationDates;
  readonly disabled: boolean;
  readonly onApply: (dates: PublicationDates) => void;
}) {
  const fromId = useId();
  const toId = useId();
  const [from, setFrom] = useState(applied.published_from ?? "");
  const [to, setTo] = useState(applied.published_to ?? "");
  const reversed = from !== "" && to !== "" && from > to;
  const active = applied.published_from != null || applied.published_to != null;
  const inputClass =
    "w-full min-w-0 rounded-lg border border-line-strong bg-surface px-1.5 py-2 text-xs text-ink focus:border-accent-deep focus:outline-none focus:ring-3 focus:ring-accent-tint";
  const buttonClass =
    "rounded-lg border border-line-strong px-2.5 py-1.5 text-xs font-semibold hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50";

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (!reversed) {
          onApply({
            published_from: from || undefined,
            published_to: to || undefined,
          });
        }
      }}
    >
      <fieldset
        disabled={disabled}
        className="min-w-0 space-y-2 text-sm text-muted"
      >
        <legend className="text-xs font-semibold tracking-wide text-subtle uppercase">
          Publication date
        </legend>
        <div className="grid grid-cols-2 gap-2">
          <label htmlFor={fromId} className="grid min-w-0 gap-1 text-xs">
            Published from
            <input
              id={fromId}
              type="date"
              min="0001-01-01"
              max="9999-12-31"
              value={from}
              onChange={(event) => setFrom(event.target.value)}
              className={inputClass}
            />
          </label>
          <label htmlFor={toId} className="grid min-w-0 gap-1 text-xs">
            Published through
            <input
              id={toId}
              type="date"
              min="0001-01-01"
              max="9999-12-31"
              value={to}
              onChange={(event) => setTo(event.target.value)}
              className={inputClass}
            />
          </label>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="submit" disabled={reversed} className={buttonClass}>
            Apply dates
          </button>
          {active && (
            <button
              type="button"
              className={buttonClass}
              onClick={() => {
                setFrom("");
                setTo("");
                onApply({});
              }}
            >
              Clear dates
            </button>
          )}
        </div>
        {reversed && (
          <p role="alert">The start date must be on or before the end date.</p>
        )}
        <p aria-live="polite" className="text-xs text-muted">
          {active
            ? `Applied: ${applied.published_from ?? "Any start"} through ${applied.published_to ?? "any end"} (UTC, inclusive).`
            : null}
        </p>
      </fieldset>
    </form>
  );
}
