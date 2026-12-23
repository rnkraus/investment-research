"use client";

import { useId, useEffect, useRef, useState } from "react";
import { apiClient, ApiRequestError } from "@/lib/api/client";
import { archiveCopy } from "./copy";
import { SecCompanyGroups } from "./sec-company-groups";
import { SecCompanySearch } from "./sec-company-search";
import {
  importRequest,
  rejection,
  snapshot,
  type SecReceipt,
} from "./sec-confirmation";
import { SecSelectedDocuments } from "./sec-documents";
import { SecImportHistory } from "./sec-import-history";
import { SecImportProgress } from "./sec-import-progress";
import {
  confirmationIssue,
  documentSelection,
  type Draft,
  type Limits,
} from "./sec-selection";

const copy = archiveCopy.sec;
type Availability = "checking" | "error" | Limits | null;
const primary =
  "rounded-lg bg-accent-solid px-4 py-2 text-sm font-semibold text-on-accent hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:bg-disabled";
const secondary =
  "rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm font-semibold text-muted hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:cursor-wait disabled:opacity-50";

function ServiceStatus({ result }: { readonly result: Availability }) {
  if (result === "checking") return <p>{copy.checking}</p>;
  if (result === "error")
    return <p className="text-danger">{copy.unavailable}</p>;
  if (result === null)
    return (
      <>
        <p className="font-medium text-ink">{copy.disabled}</p>
        <p>{copy.alternative}</p>
      </>
    );
  if (result.availability === "browse_only") return <p>{copy.browseOnly}</p>;
  if (result.availability === "worker_unavailable")
    return <p>{copy.workerUnavailable}</p>;

  return null;
}

function ImportInfo({ result }: { readonly result: Limits }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  return (
    <div
      className="relative"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        aria-label={copy.importInfo}
        aria-describedby={open ? id : undefined}
        className="grid size-6 cursor-help place-items-center rounded-full text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-accent"
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)}
        onKeyDown={(event) => {
          if (event.key === "Escape" && open) {
            event.stopPropagation();
            event.preventDefault();
            setOpen(false);
          }
        }}
      >
        <svg
          aria-hidden="true"
          viewBox="0 0 24 24"
          className="size-4"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
        >
          <circle cx="12" cy="12" r="9.5" />
          <path d="M12 11v5M12 8h.01" />
        </svg>
      </button>
      {open && (
        <div
          role="tooltip"
          id={id}
          className="absolute -left-24 top-full z-30 w-80 max-w-[75vw] rounded-xl border border-line-strong bg-surface-raised p-4 text-sm text-muted shadow-xl"
        >
          <dl className="space-y-2 [&>div]:flex [&>div]:items-baseline [&>div]:justify-between [&>div]:gap-3">
            <div>
              <dt className="text-xs">{copy.formats}</dt>
              <dd className="font-medium text-ink">
                {result.enabled_formats.join(" · ").toUpperCase()}
              </dd>
            </div>
            <div>
              <dt className="text-xs">{copy.maxItems}</dt>
              <dd className="font-medium text-ink">{result.max_items}</dd>
            </div>
            {result.html_max_bytes != null && (
              <div>
                <dt className="text-xs">{copy.htmlLimit}</dt>
                <dd className="font-medium text-ink">
                  {result.html_max_bytes.toLocaleString("en-US")} bytes
                </dd>
              </div>
            )}
          </dl>
          {result.html_max_bytes != null && (
            <p className="mt-3 text-xs leading-5 text-muted">
              {copy.htmlImportNotice}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

export function SecWorkspace({
  receipt,
  onReceipt,
  onArchiveChanged,
}: {
  readonly receipt?: SecReceipt;
  readonly onReceipt: (receipt: SecReceipt | undefined) => void;
  readonly onArchiveChanged: () => void;
}) {
  const [selected, setSelected] = useState<Draft>([]);
  const [review, setReview] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<
    ReturnType<typeof rejection> | "checkFailed"
  >();
  const active = useRef<AbortController | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Availability>("checking");
  const pending = receipt?.kind === "pending" ? receipt : undefined;
  const items = pending?.items ?? selected;
  const limits = typeof result === "object" ? result : null;
  const delivery = {
    ready: limits?.availability === "ready",
    onUnavailable: refresh,
    onArchiveChanged,
  };
  const issue = confirmationIssue(items, limits);
  const reviewing = review || !!pending;
  const missingGroup = items.some((item) => !item.group?.name.trim());

  useEffect(() => () => active.current?.abort(), []);

  function refresh() {
    setResult("checking");
    setAttempt((current) => current + 1);
  }

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    apiClient.sec.limits(signal).then(
      (limits) => {
        if (!signal.aborted) setResult(limits);
      },
      () => {
        if (!signal.aborted) setResult("error");
      },
    );
    return () => controller.abort();
  }, [attempt]);

  async function confirm() {
    if (
      active.current ||
      !reviewing ||
      issue ||
      missingGroup ||
      receipt?.kind === "accepted"
    )
      return;
    const controller = new AbortController();
    const { signal } = controller;
    active.current = controller;
    setBusy(true);
    setProblem(undefined);
    let submitted = false;
    try {
      const current = await apiClient.sec.limits(signal);
      if (signal.aborted) return;
      setResult(current);
      if (confirmationIssue(items, current)) return;

      const command = pending ?? snapshot(items);
      // Record the key before sending. Closing the panel can abort the response
      // even after the server has committed the import.
      onReceipt(command);
      submitted = true;
      const accepted = await apiClient.sec.confirmImport(
        importRequest(command),
        signal,
      );
      if (signal.aborted) return;
      onReceipt({
        kind: "accepted",
        importId: accepted.import_id,
        count: items.length,
      });
      setSelected([]);
      setReview(false);
    } catch (error) {
      if (signal.aborted) return;
      if (!submitted) {
        setProblem("checkFailed");
        setResult("error");
        return;
      }
      const reason = rejection(error);
      // A refused replay alone cannot rule out a previous successful admission.
      if (reason && !pending) onReceipt(undefined);
      setProblem(reason);
      if (error instanceof ApiRequestError && error.status === 503) refresh();
    } finally {
      active.current = null;
      if (!signal.aborted) setBusy(false);
    }
  }

  return (
    <section
      aria-label={copy.heading}
      className="rounded-xl border border-line bg-canvas p-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-1">
          <h3 className="text-sm font-semibold text-ink">{copy.heading}</h3>
          {limits?.availability === "ready" && <ImportInfo result={limits} />}
        </div>
        <button
          type="button"
          className={secondary}
          disabled={busy || result === "checking"}
          onClick={() => {
            setProblem(undefined);
            refresh();
          }}
        >
          {result === "error" ? copy.retry : copy.refresh}
        </button>
      </div>
      <div
        role="status"
        aria-atomic="true"
        className="mt-3 text-sm leading-6 text-muted empty:hidden"
      >
        <ServiceStatus result={result} />
      </div>
      {(limits || historyOpen) && (
        <button
          type="button"
          className="mt-3 rounded text-xs font-semibold text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50"
          disabled={busy}
          aria-expanded={historyOpen}
          onClick={() => setHistoryOpen(!historyOpen)}
        >
          {historyOpen ? copy.history.back : copy.history.heading}
        </button>
      )}
      {historyOpen ? (
        <SecImportHistory {...delivery} />
      ) : receipt?.kind === "accepted" ? (
        <div className="mt-4 space-y-2 rounded-xl border border-line bg-surface p-4 text-sm">
          <div role="status" className="space-y-1">
            <p className="font-semibold text-ink">
              {copy.accepted} · {receipt.count}
            </p>
            <p className="break-all text-xs text-muted">
              {copy.importId} · <code>{receipt.importId}</code>
            </p>
          </div>
          <SecImportProgress
            key={receipt.importId}
            importId={receipt.importId}
            {...delivery}
          />
          <button
            type="button"
            className={secondary}
            onClick={() => onReceipt(undefined)}
          >
            {copy.another}
          </button>
        </div>
      ) : (
        items.length > 0 && (
          <>
            <SecSelectedDocuments
              items={items}
              onChange={reviewing ? undefined : setSelected}
            />
            <div className="mt-3 space-y-3 text-sm text-muted">
              {reviewing && (
                <SecCompanyGroups
                  items={items}
                  onChange={pending || busy ? undefined : setSelected}
                />
              )}
              {reviewing && !pending && !busy && <p>{copy.confirmHint}</p>}
              {pending && !busy && (
                <p role="alert" className="text-warning">
                  {copy.uncertain}
                </p>
              )}
              {problem && (
                <p role="alert" className="text-danger">
                  {copy[problem]}
                </p>
              )}
              {limits?.availability === "ready" && issue && (
                <p role="alert" className="text-warning">
                  {copy.limitsChanged} {copy[issue]}
                </p>
              )}
              <div className="flex flex-wrap justify-end gap-2">
                {reviewing && !pending && (
                  <button
                    type="button"
                    className={secondary}
                    disabled={busy}
                    onClick={() => {
                      setReview(false);
                      setProblem(undefined);
                    }}
                  >
                    {copy.editSelection}
                  </button>
                )}
                {reviewing ? (
                  <button
                    type="button"
                    className={primary}
                    disabled={busy || !!issue || missingGroup}
                    onClick={confirm}
                  >
                    {busy
                      ? copy.submitting
                      : pending
                        ? copy.retryConfirmation
                        : copy.confirm}
                  </button>
                ) : (
                  !issue && (
                    <button
                      type="button"
                      className={primary}
                      onClick={() => setReview(true)}
                    >
                      {copy.review}
                    </button>
                  )
                )}
              </div>
            </div>
          </>
        )
      )}
      {limits && (
        <div hidden={historyOpen || reviewing || !!receipt}>
          <SecCompanySearch
            key={receipt?.kind === "accepted" ? receipt.importId : "draft"}
            selection={documentSelection(selected, limits, setSelected)}
          />
        </div>
      )}
    </section>
  );
}
