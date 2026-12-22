"use client";

import {
  useState,
  useRef,
  useEffect,
  useMemo,
  useDeferredValue,
  Fragment,
} from "react";
import {
  apiClient,
  joinPages,
  type ReadingPage,
  type ReadingSource,
} from "@/lib/api/client";
import type { VerifiedSecSource } from "./sec-source";
import { readingUnits, findText, isStandardSection } from "./reading-text";

type Props = { title: string; version: string } & (
  { run: string } | { view: VerifiedSecSource }
);
const control =
  "rounded-lg border border-line-strong px-3 py-1.5 text-xs font-semibold hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-40";

export function SecReader(props: Props) {
  const [open, setOpen] = useState(false);
  const view = "view" in props ? props.view : undefined;
  const run = "run" in props ? props.run : undefined;
  const version = props.version;
  const source = useMemo<ReadingSource>(
    () =>
      view
        ? {
            version,
            answer: view.answer_id,
            reference: view.citation.evidence_span_id,
            ordinal: view.block.ordinal,
            text: view.block.text,
          }
        : { version, run: run! },
    [version, view, run],
  );
  return (
    <>
      <button
        type="button"
        className={control + " text-accent"}
        onClick={() => setOpen(true)}
      >
        Open reading view
      </button>
      {open && (
        <Reader
          key={"run" in source ? source.run : source.reference}
          source={source}
          title={props.title}
          view={view}
          close={() => setOpen(false)}
        />
      )}
    </>
  );
}

function Gap({ size }: { size: number }) {
  return (
    <p className="my-4 rounded-lg border-l-2 border-warning bg-warning-tint px-3 py-2 text-xs text-warning">
      {size} text {size === 1 ? "block" : "blocks"} omitted here
    </p>
  );
}

function Reader({
  source,
  title,
  view,
  close,
}: {
  source: ReadingSource;
  title: string;
  view?: VerifiedSecSource;
  close: () => void;
}) {
  const modal = useRef<HTMLDialogElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const end = useRef<HTMLDivElement>(null);
  const [pages, setPages] = useState<ReadingPage[]>([]);
  const [failed, setFailed] = useState(false);
  const [more, setMore] = useState(false);
  const [start, setStart] = useState(false);
  const [query, setQuery] = useState("");
  const term = useDeferredValue(query.trim());
  const [index, setIndex] = useState(0);
  const [jump, setJump] = useState(0);
  const first = pages[0],
    last = pages.at(-1);
  const earlier = first?.page > 0;
  const later = !!last && last.page + 1 < last.pages;
  const complete = !!first && !earlier && !later;
  const showAll = !!term || start;
  const next = !first
    ? undefined
    : showAll && earlier
      ? first.page - 1
      : later && (term || more)
        ? last!.page + 1
        : null;

  useEffect(() => {
    const dialog = modal.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  useEffect(() => {
    if (failed || next === null) return;
    const controller = new AbortController();
    apiClient.sec
      .readingPage(source, controller.signal, next)
      .then((page) => {
        if (controller.signal.aborted) return;
        const combined = joinPages(pages, page);
        setPages(combined);
        setMore(false);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      });
    return () => controller.abort();
  }, [source, next, pages, failed]);
  useEffect(() => {
    if (!later || !end.current || failed) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setMore(true);
      },
      { root: body.current, rootMargin: "400px" },
    );
    observer.observe(end.current);
    return () => observer.disconnect();
  }, [later, pages, failed]);
  const [includeStandard, setIncludeStandard] = useState(false);
  const allUnits = useMemo(
    () => readingUnits(pages, view?.block.ordinal),
    [pages, view],
  );
  const hasStandard = allUnits.some(isStandardSection);
  const units = useMemo(
    () =>
      includeStandard
        ? allUnits
        : allUnits.filter((unit) => !isStandardSection(unit)),
    [allUnits, includeStandard],
  );
  const matches = useMemo(
    () => findText(units, complete ? term : "", index),
    [units, term, index, complete],
  );
  const selected = matches.selected;
  const ready = !!first;
  useEffect(() => {
    if (!ready || failed) return;
    if (start && !earlier) {
      body.current?.scrollTo(0, 0);
      return;
    }
    if (selected || (!term && view && !start))
      body.current?.querySelector("mark")?.scrollIntoView({ block: "center" });
  }, [ready, failed, term, view, start, earlier, selected, jump]);
  const go = (delta: number) => {
    if (matches.count)
      setIndex((i) => (i + delta + matches.count) % matches.count);
  };
  const tail =
    last && !later
      ? last.published_blocks +
        last.withheld_blocks -
        last.blocks[last.blocks.length - 1].ordinal -
        1
      : 0;
  return (
    <dialog
      ref={modal}
      aria-label="SEC reading view"
      onCancel={close}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          modal.current?.close();
          close();
        }
      }}
      className="m-auto h-[88dvh] w-[min(94vw,58rem)] overflow-hidden rounded-2xl border border-line bg-surface text-ink shadow-2xl backdrop:bg-black/60"
    >
      <div className="flex h-full flex-col">
        <header className="space-y-3 border-b border-line px-5 py-4">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-xs font-semibold text-accent">
                SEC ·{" "}
                {view
                  ? (view.is_current_version ? "Cited" : "Historical") +
                    " version " +
                    view.version_number
                  : "Reading view"}
              </p>
              <h2 className="mt-1 truncate text-lg font-semibold" title={title}>
                {title}
              </h2>
            </div>
            <button
              type="button"
              className={control}
              onClick={() => {
                modal.current?.close();
                close();
              }}
              aria-label="Close reading view"
            >
              Close
            </button>
          </div>
          {!failed && (
            <div className="flex flex-wrap items-center gap-2">
              {hasStandard && (
                <label className="flex items-center gap-2 text-xs text-muted">
                  <input
                    type="checkbox"
                    checked={includeStandard}
                    onChange={(event) => {
                      setIncludeStandard(event.target.checked);
                      setIndex(0);
                    }}
                  />
                  Show standard sections
                </label>
              )}
              <input
                type="search"
                aria-label="Find in document"
                placeholder="Find in document"
                value={query}
                maxLength={200}
                onChange={(e) => {
                  setQuery(e.target.value);
                  setIndex(0);
                  setStart(false);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    go(e.shiftKey ? -1 : 1);
                  }
                }}
                className="min-w-32 flex-1 rounded-lg border border-line-strong bg-canvas px-3 py-2 text-sm focus:border-accent"
              />
              <span role="status" className="text-xs tabular-nums text-muted">
                {term
                  ? !complete
                    ? "Searching…"
                    : matches.count
                      ? index + 1 + " of " + matches.count
                      : "No matches"
                  : ""}
              </span>
              <button
                type="button"
                className={control}
                disabled={!matches.count}
                aria-label="Previous match"
                onClick={() => go(-1)}
              >
                ↑
              </button>
              <button
                type="button"
                className={control}
                disabled={!matches.count}
                aria-label="Next match"
                onClick={() => go(1)}
              >
                ↓
              </button>
              <button
                type="button"
                className={control}
                onClick={() => {
                  setQuery("");
                  setStart(true);
                  setJump((j) => j + 1);
                }}
              >
                Beginning
              </button>
              {view && (
                <button
                  type="button"
                  className={control + " text-accent"}
                  onClick={() => {
                    setQuery("");
                    setStart(false);
                    setJump((j) => j + 1);
                  }}
                >
                  Jump to citation
                </button>
              )}
            </div>
          )}
          {first && !failed && (
            <p className="text-xs text-subtle">
              {first.parser} · {first.published_blocks.toLocaleString("en-US")}{" "}
              text blocks
              {first.withheld_blocks > 0 &&
                " · " + first.withheld_blocks + " withheld"}
              {first.omitted_images > 0 &&
                " · " + first.omitted_images + " images omitted"}
            </p>
          )}
        </header>
        <div
          ref={body}
          tabIndex={0}
          aria-label="Filing text"
          className="min-h-0 flex-1 overflow-y-auto overscroll-contain bg-canvas"
        >
          {failed ? (
            <p role="alert" className="p-6 text-danger">
              This reading view is unavailable. Close it and reopen the source.
            </p>
          ) : (
            <article className="mx-auto max-w-3xl px-6 py-7 text-base leading-7 wrap-anywhere">
              {earlier && (
                <p className="mb-5 text-xs text-muted">
                  {showAll
                    ? "Loading earlier passages…"
                    : "Use Beginning to read the earlier passages."}
                </p>
              )}
              {allUnits.map((unit) => {
                const { block, text, gap, citationOffset } = unit;
                if (!includeStandard && isStandardSection(unit))
                  return gap ? <Gap key={block.ordinal} size={gap} /> : null;
                const from =
                  citationOffset !== undefined && view
                    ? citationOffset + view.anchor.before.length
                    : undefined;
                const match = term
                  ? selected?.ordinal === block.ordinal
                    ? selected
                    : undefined
                  : from !== undefined && view
                    ? { start: from, end: from + view.anchor.exact.length }
                    : undefined;
                const content = match ? (
                  <>
                    {text.slice(0, match.start)}
                    <mark className="rounded-sm bg-amber-300 text-slate-950">
                      {text.slice(match.start, match.end)}
                    </mark>
                    {text.slice(match.end)}
                  </>
                ) : (
                  text
                );
                return (
                  <Fragment key={block.ordinal}>
                    {gap > 0 && <Gap size={gap} />}
                    {block.cell ? (
                      <div className="grid grid-cols-[9rem_1fr] gap-3 border-b border-line py-1.5 text-sm tabular-nums">
                        <span className="text-xs text-subtle">
                          Table {block.cell[0]} · Row {block.cell[1]} · Cell{" "}
                          {block.cell[2]}
                        </span>
                        <span>{content}</span>
                      </div>
                    ) : block.kind === "HEADING" ? (
                      <h3 className="mt-6 mb-3 text-xl font-semibold">
                        {content}
                      </h3>
                    ) : (
                      <p
                        className={
                          block.kind === "LIST_ITEM"
                            ? "my-2 ml-6 list-item list-disc"
                            : "my-4"
                        }
                      >
                        {content}
                      </p>
                    )}
                  </Fragment>
                );
              })}
              {tail > 0 && <Gap size={tail} />}
              <div ref={end} className="py-4 text-center text-xs text-muted">
                {later || !first ? "Loading text…" : "End of document"}
              </div>
            </article>
          )}
        </div>
      </div>
    </dialog>
  );
}
