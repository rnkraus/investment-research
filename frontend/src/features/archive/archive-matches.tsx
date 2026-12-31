import { useEffect, useId, useRef, useState } from "react";
import type {
  ArchiveFilters,
  ArchiveSearchMode,
  ArchiveSearchResult,
  CompanySummary,
  DocumentCatalogEntry,
} from "@/lib/api/client";
import { FILTER_LIMIT } from "./archive-filters";
import { highlightPattern, passagePreview } from "./archive-match-text";
import { archiveCopy } from "./copy";
import { OriginalViewer } from "./original-viewer";
import { formatPublicationDate } from "./publication-date";

type Hit =
  | ArchiveSearchResult["items"][number]
  | ArchiveSearchResult["documents"][number]
  | NonNullable<ArchiveSearchResult["image_pages"]>[number];
const categories = [
  "All",
  "Companies",
  "Documents",
  "Passages",
  "Images",
] as const;
type Category = (typeof categories)[number];

function originalPath(hit: Hit) {
  const path =
    "/documents/" + hit.document_id + "/versions/" + hit.document_version_id;
  return "page_number" in hit && hit.page_number
    ? path + "?page=" + hit.page_number
    : path;
}

function Highlight({ text, pattern }: { text: string; pattern?: RegExp }) {
  if (!pattern) return text;
  return text.split(pattern).map((part, index) =>
    index % 2 ? (
      <mark key={index} className="rounded-sm bg-accent-tint text-accent">
        {part}
      </mark>
    ) : (
      part
    ),
  );
}

function Passage({ text, pattern }: { text: string; pattern?: RegExp }) {
  const [expanded, setExpanded] = useState(false);
  const id = useId();
  const preview = passagePreview(text);
  return (
    <>
      <p
        id={id}
        className="mt-2 text-sm leading-6 whitespace-pre-wrap text-muted wrap-anywhere"
      >
        <Highlight text={expanded ? text : preview} pattern={pattern} />
      </p>
      {preview !== text && (
        <button
          type="button"
          aria-controls={id}
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
          className="mt-1 text-xs font-medium text-accent hover:underline focus-visible:outline-accent"
        >
          {expanded ? "Show less" : "Show more"}
        </button>
      )}
    </>
  );
}

export function ArchiveMatches({
  query,
  result,
  mode,
  documents,
  filters,
  disabled,
  onSelectCompany,
}: {
  query: string;
  result: ArchiveSearchResult;
  mode: ArchiveSearchMode;
  documents: readonly DocumentCatalogEntry[];
  filters: ArchiveFilters;
  disabled: boolean;
  onSelectCompany: (company: CompanySummary) => void;
}) {
  const [category, setCategory] = useState<Category>("All");
  const [preview, setPreview] = useState<Hit>();
  const opener = useRef<HTMLAnchorElement>(null);
  const back = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const selectedIds = filters.company_id
    ? [filters.company_id]
    : (filters.company_ids ?? []);
  const imagePages = result.image_pages ?? [];
  const total =
    result.companies.length +
    result.documents.length +
    result.items.length +
    imagePages.length;
  const counts = {
    All: total,
    Companies: result.companies.length,
    Documents: result.documents.length,
    Passages: result.items.length,
    Images: imagePages.length,
  };
  const pattern = mode === "semantic" ? undefined : highlightPattern(query);
  const passageLabel =
    mode === "keyword"
      ? "Text passages"
      : mode === "hybrid"
        ? "Hybrid passages"
        : "Semantic passages";
  const visible = (name: Category) =>
    counts[name] > 0 && (category === "All" || category === name);
  useEffect(() => {
    if (preview) back.current?.focus();
    else opener.current?.focus({ preventScroll: true });
  }, [preview]);

  function resultRow(hit: Hit) {
    const passage = "passage" in hit;
    const image = "excerpt" in hit;
    const date = formatPublicationDate(hit.published_at);
    const doc = documents.find(
      (d) =>
        d.document_id === hit.document_id &&
        d.document_version_id === hit.document_version_id,
    );
    const companies = doc?.companies?.map((c) => c.name).join(", ");
    const restricted =
      doc?.original_url === null ||
      (passage
        ? hit.source_locator_kind === "HTML_BLOCK"
        : !image && hit.original_available === false);
    const location = restricted
      ? archiveCopy.catalog.html
      : passage
        ? hit.page_number
          ? "Page " + hit.page_number
          : "Pasted text"
        : image
          ? "Page " + hit.page_number
          : undefined;
    return (
      <li
        key={
          passage
            ? hit.chunk_id
            : image
              ? hit.document_version_id + ":" + hit.page_number
              : hit.document_version_id
        }
        className="group py-4"
      >
        <h4>
          {restricted ? (
            <span className="wrap-anywhere text-base font-semibold text-ink">
              <Highlight text={hit.title} pattern={pattern} />
            </span>
          ) : (
            <a
              href={originalPath(hit)}
              onClick={(event) => {
                if (
                  event.metaKey ||
                  event.ctrlKey ||
                  event.shiftKey ||
                  event.altKey
                )
                  return;
                event.preventDefault();
                opener.current = event.currentTarget;
                setPreview(hit);
              }}
              className="flex items-start justify-between gap-4 rounded text-base font-semibold text-ink hover:text-accent focus-visible:outline-accent"
            >
              <span className="wrap-anywhere">
                <Highlight text={hit.title} pattern={pattern} />
              </span>
              <svg
                width="16"
                height="16"
                viewBox="0 0 16 16"
                stroke="currentColor"
                fill="none"
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth="1.5"
                aria-hidden="true"
                className="mt-1 shrink-0 text-subtle group-hover:text-accent"
              >
                <path d="M4 12 12 4M4 4h8v8" />
              </svg>
            </a>
          )}
        </h4>
        {(companies || date || location) && (
          <p className="mt-1 text-xs leading-5 text-subtle">
            {[companies, location, date && "Published " + date]
              .filter(Boolean)
              .join(" · ")}
          </p>
        )}
        {passage && <Passage text={hit.passage} pattern={pattern} />}
        {image && <Passage text={hit.excerpt} pattern={pattern} />}
      </li>
    );
  }

  return (
    <section
      aria-label="Archive search results"
      className="relative flex min-h-0 flex-1 flex-col"
    >
      <div
        className={
          preview
            ? "invisible flex min-h-0 flex-1 flex-col"
            : "flex min-h-0 flex-1 flex-col"
        }
        inert={!!preview}
      >
        <p
          role="status"
          className={
            total
              ? "sr-only"
              : "mt-8 text-center text-sm text-muted wrap-anywhere"
          }
        >
          {total ? `Matches for “${query}”.` : `No matches for “${query}”.`}
        </p>
        {total > 0 && (
          <>
            <div
              role="group"
              aria-label="Filter results"
              className="flex shrink-0 flex-wrap gap-x-4 border-b border-line px-1"
            >
              {categories
                .filter((name) => name !== "Images" || imagePages.length > 0)
                .map((name) => (
                  <button
                    type="button"
                    key={name}
                    aria-pressed={category === name}
                    disabled={counts[name] === 0}
                    onClick={() => {
                      setCategory(name);
                      list.current?.scrollTo(0, 0);
                    }}
                    className="-mb-px inline-flex items-center gap-1.5 border-b-2 border-transparent py-2.5 text-sm font-medium text-muted hover:text-ink focus-visible:outline-accent disabled:opacity-45 aria-pressed:border-accent aria-pressed:text-accent"
                  >
                    {name}
                    <span className="text-xs tabular-nums">
                      {counts[name]}
                      {result.has_more &&
                      (name === "All" || name === "Passages")
                        ? "+"
                        : ""}
                    </span>
                  </button>
                ))}
            </div>
            <div
              ref={list}
              className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-1 pb-6"
            >
              <p className="mt-3 truncate text-xs text-subtle" title={query}>
                {total}
                {result.has_more ? "+" : ""}{" "}
                {total === 1 && !result.has_more ? "result" : "results"} for “
                {query}”
              </p>
              {visible("Companies") && (
                <div className="mt-5">
                  <h3 className="text-xs font-semibold tracking-wide text-subtle uppercase">
                    Companies
                  </h3>
                  <ul className="divide-y divide-line">
                    {result.companies.map((company) => {
                      const selected = selectedIds.includes(company.company_id);
                      return (
                        <li
                          key={company.company_id}
                          className="flex flex-wrap items-center justify-between gap-3 py-3"
                        >
                          <span className="font-semibold">
                            <Highlight
                              text={
                                company.name +
                                (company.ticker
                                  ? " (" + company.ticker + ")"
                                  : "")
                              }
                              pattern={pattern}
                            />
                          </span>
                          <button
                            type="button"
                            disabled={
                              disabled ||
                              selectedIds.length >= FILTER_LIMIT ||
                              selected
                            }
                            onClick={() => onSelectCompany(company)}
                            aria-label={
                              selected
                                ? undefined
                                : "Use as company filter for " + company.name
                            }
                            className="rounded-lg bg-surface-raised px-3 py-2 text-xs font-medium text-accent hover:bg-accent-tint focus-visible:outline-accent disabled:opacity-50"
                          >
                            {selected
                              ? "Company selected"
                              : "Use as company filter"}
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              )}
              {visible("Documents") && (
                <div className="mt-5">
                  <h3 className="text-xs font-semibold tracking-wide text-subtle uppercase">
                    Documents
                  </h3>
                  <ul className="divide-y divide-line">
                    {result.documents.map(resultRow)}
                  </ul>
                </div>
              )}
              {visible("Passages") && (
                <div className="mt-5">
                  <h3 className="text-xs font-semibold tracking-wide text-subtle uppercase">
                    {passageLabel}
                  </h3>
                  <ol className="divide-y divide-line">
                    {result.items.map(resultRow)}
                  </ol>
                  {result.has_more && (
                    <p className="text-xs text-muted">
                      Refine the search to narrow the passage matches.
                    </p>
                  )}
                </div>
              )}
              {visible("Images") && (
                <div className="mt-5">
                  <h3 className="text-xs font-semibold tracking-wide text-subtle uppercase">
                    {archiveCopy.imageMatches.heading}
                  </h3>
                  <p className="mt-1 text-xs leading-5 text-muted">
                    {archiveCopy.imageMatches.note}
                  </p>
                  <ol className="divide-y divide-line">
                    {imagePages.map(resultRow)}
                  </ol>
                </div>
              )}
            </div>
          </>
        )}
      </div>
      {preview && (
        <section
          aria-label="Original preview"
          className="absolute inset-0 flex flex-col"
          onKeyDown={(event) => {
            if (event.key === "Escape") setPreview(undefined);
          }}
        >
          <div className="flex items-center gap-3 border-b border-line py-3 text-xs">
            <button
              ref={back}
              type="button"
              className="shrink-0 rounded-lg bg-surface-raised px-3 py-2 text-muted hover:text-ink focus-visible:outline-accent"
              onClick={() => setPreview(undefined)}
            >
              ← Back to results
            </button>
            <h3
              className="min-w-0 flex-1 truncate text-sm font-medium"
              title={preview.title}
            >
              {preview.title}
            </h3>
            <a
              href={originalPath(preview)}
              target="_blank"
              rel="noopener noreferrer"
              className="shrink-0 text-accent hover:underline"
            >
              Open original ↗
            </a>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
            <OriginalViewer
              embedded
              documentId={preview.document_id}
              documentVersionId={preview.document_version_id}
              page={
                "page_number" in preview
                  ? (preview.page_number ?? undefined)
                  : undefined
              }
            />
          </div>
        </section>
      )}
    </section>
  );
}
