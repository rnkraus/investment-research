"use client";

import { useEffect, useId, useState } from "react";

import { FILTER_LIMIT } from "./archive-filters";

interface ScopePage<Item> {
  readonly items: readonly Item[];
  readonly next_cursor?: string | null;
}

interface ArchiveScopePickerProps<Item> {
  readonly selected: readonly Item[];
  readonly disabled: boolean;
  readonly onChange: (items: readonly Item[]) => void;
  readonly search: (query: string, cursor?: string) => Promise<ScopePage<Item>>;
  readonly itemKey: (item: Item) => string;
  readonly itemLabel: (item: Item) => string;
  readonly terms: (item: Item) => readonly string[];
  readonly title: string;
  readonly inputLabel: string;
  readonly placeholder: string;
  readonly maxLength?: number;
  readonly resultsName: string;
  readonly clearLabel: string;
}

export function ArchiveScopePicker<Item>({
  selected,
  disabled,
  onChange,
  search,
  itemKey,
  itemLabel,
  terms,
  title,
  inputLabel,
  placeholder,
  maxLength,
  resultsName,
  clearLabel,
}: ArchiveScopePickerProps<Item>) {
  const searchId = useId();
  const [draft, setDraft] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [cursor, setCursor] = useState<string>();
  const [result, setResult] = useState<ScopePage<Item> | "error" | null>(null);
  const query = draft.trim();
  const atLimit = selected.length >= FILTER_LIMIT;
  const visible = open && !disabled;
  const selectedKeys = new Set(selected.map(itemKey));

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    const timer = setTimeout(
      async () => {
        try {
          const page = await search(query, cursor);
          if (!cancelled) setResult(page);
        } catch {
          if (!cancelled) setResult("error");
        }
      },
      query && !cursor ? 180 : 0,
    );
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [visible, query, cursor, search]);

  // Both catalog endpoints also return substring hits. Only suggest prefixes.
  const prefix = query.replace(/^@/, "").toLowerCase();
  const page = result === "error" ? null : result;
  const items =
    page?.items.filter((item) =>
      terms(item).some((term) =>
        term.replace(/^@/, "").toLowerCase().startsWith(prefix),
      ),
    ) ?? [];
  const next = page?.next_cursor;
  const count = items.length + (next ? 1 : 0);

  function close() {
    setOpen(false);
    setDraft("");
    setResult(null);
    setCursor(undefined);
    setActive(-1);
  }

  function choose(index: number) {
    const item = items[index];
    if (item) {
      const key = itemKey(item);
      if (selectedKeys.has(key)) {
        onChange(selected.filter((choice) => itemKey(choice) !== key));
      } else {
        if (atLimit) return;
        onChange([...selected, item]);
      }
      close();
    } else if (next && index === items.length) {
      setCursor(next);
      setResult(null);
      setActive(-1);
    }
  }

  function highlight(index: number) {
    setActive(index);
    document
      .getElementById(searchId + "-" + index)
      ?.scrollIntoView({ block: "nearest" });
  }

  return (
    <div className="relative min-w-0 text-sm text-muted">
      <label
        htmlFor={searchId}
        className="mb-2 block text-xs font-semibold tracking-wide text-subtle uppercase"
      >
        {title}
      </label>
      <div className="relative">
        <input
          id={searchId}
          role="combobox"
          aria-label={inputLabel}
          aria-expanded={visible}
          aria-controls={visible ? searchId + "-list" : undefined}
          aria-autocomplete="list"
          aria-activedescendant={
            visible && active >= 0 ? searchId + "-" + active : undefined
          }
          autoComplete="off"
          disabled={disabled}
          className="w-full rounded-lg border border-line-strong bg-surface px-3 py-2 pr-8 text-ink focus:border-accent-deep focus:outline-none focus:ring-3 focus:ring-accent-tint"
          maxLength={maxLength}
          placeholder={
            atLimit
              ? `${FILTER_LIMIT} selected · remove one to add more`
              : placeholder
          }
          value={draft}
          onFocus={() => setOpen(true)}
          onClick={() => setOpen(true)}
          onBlur={close}
          onChange={(e) => {
            const value = e.target.value;
            if (value.trim() !== query || cursor) setResult(null);
            setDraft(value);
            setActive(-1);
            setCursor(undefined);
            setOpen(true);
          }}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing) return;
            if (e.key === "Escape" && visible) {
              e.preventDefault();
              close();
            }
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault();
              setOpen(true);
              if (count)
                highlight(
                  e.key === "ArrowDown"
                    ? (active + 1) % count
                    : active <= 0
                      ? count - 1
                      : active - 1,
                );
            }
            if (e.key === "Enter" && visible && count) {
              e.preventDefault();
              choose(Math.max(active, 0));
            }
          }}
        />
        {selected.length > 0 && (
          <button
            type="button"
            disabled={disabled}
            aria-label={clearLabel}
            title={clearLabel}
            className="absolute inset-y-0 right-0 w-8 rounded-lg text-lg text-subtle hover:text-ink focus-visible:outline-2 focus-visible:outline-accent"
            onClick={() => {
              close();
              onChange([]);
            }}
          >
            ×
          </button>
        )}
      </div>
      {visible && (
        <div className="absolute inset-x-0 z-20 mt-1 rounded-xl border border-line-strong bg-surface p-1 shadow-xl">
          <ul
            id={searchId + "-list"}
            role="listbox"
            aria-multiselectable="true"
            aria-label={title}
            className="max-h-52 overflow-y-auto overscroll-contain"
          >
            {Array.from({ length: count }, (_, index) => {
              const item = items[index];
              const checked = !!item && selectedKeys.has(itemKey(item));
              return (
                <li
                  key={item ? itemKey(item) : "next-page"}
                  id={searchId + "-" + index}
                  role="option"
                  aria-selected={checked}
                  aria-disabled={!!item && atLimit && !checked}
                  className={`flex cursor-pointer items-center justify-between gap-2 rounded-lg px-3 py-2 wrap-anywhere aria-disabled:cursor-not-allowed aria-disabled:opacity-50 hover:bg-surface-raised ${active === index ? "bg-surface-raised text-ink" : ""}`}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => choose(index)}
                >
                  {item ? itemLabel(item) : "Next " + resultsName}
                  {checked && (
                    <span aria-hidden="true" className="shrink-0 text-accent">
                      ✓
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
          {!count && (
            <p role="status" className="px-3 py-2 text-xs">
              {result === "error"
                ? "Filter options could not be loaded. Try again."
                : !page
                  ? "Loading…"
                  : `No matching ${resultsName}.`}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
