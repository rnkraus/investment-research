"use client";

import { useId } from "react";

import type { LexicalSearchStrategy } from "@/lib/api/client";

export const DEFAULT_KEYWORD_STRATEGY = "weighted_or";

const KEYWORD_STRATEGIES = [
  { value: DEFAULT_KEYWORD_STRATEGY, label: "Weighted OR (default)" },
  { value: "plain_or", label: "Simple OR" },
  { value: "websearch", label: "Websearch" },
] as const satisfies readonly { value: LexicalSearchStrategy; label: string }[];

export function KeywordStrategySelect({
  value,
  onChange,
  disabled,
}: {
  readonly value: LexicalSearchStrategy;
  readonly onChange: (value: LexicalSearchStrategy) => void;
  readonly disabled: boolean;
}) {
  const id = useId();

  return (
    <div className="flex flex-wrap items-center gap-2">
      <label htmlFor={id} className="text-sm font-semibold text-muted">
        Keyword strategy
      </label>
      <select
        id={id}
        value={value}
        disabled={disabled}
        className="rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm focus:border-accent-deep focus:outline-none focus:ring-3 focus:ring-accent-tint"
        onChange={(event) => {
          const selected = KEYWORD_STRATEGIES.find(
            ({ value }) => value === event.target.value,
          );
          if (selected) onChange(selected.value);
        }}
      >
        {KEYWORD_STRATEGIES.map(({ value, label }) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </select>
    </div>
  );
}
