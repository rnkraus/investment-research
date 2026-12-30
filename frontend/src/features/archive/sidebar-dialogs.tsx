"use client";

import {
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
  type SyntheticEvent,
} from "react";

import {
  apiClient,
  ApiRequestError,
  type CompanySummary,
  type DocumentCatalogEntry,
} from "@/lib/api/client";

import { CompanyDetailsForm } from "./company-details-form";

function SidebarDialog({
  title,
  onClose,
  children,
}: {
  readonly title: string;
  readonly onClose: () => void;
  readonly children: ReactNode;
}) {
  const headingId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  return (
    <dialog
      ref={dialog}
      aria-labelledby={headingId}
      className="m-auto w-[min(92vw,30rem)] rounded-2xl border border-line-strong bg-surface p-6 text-ink shadow-2xl backdrop:bg-black/60"
      onCancel={(event: SyntheticEvent) => {
        event.preventDefault();
        onClose();
      }}
    >
      <h2 id={headingId} className="mb-4 text-lg font-semibold">
        {title}
      </h2>
      {children}
    </dialog>
  );
}

export function CompanyDetailsDialog({
  company,
  onSaved,
  onClose,
}: {
  readonly company: CompanySummary;
  readonly onSaved: (company: CompanySummary) => void;
  readonly onClose: () => void;
}) {
  return (
    <SidebarDialog title="Edit company details" onClose={onClose}>
      <CompanyDetailsForm
        company={company}
        onSaved={(updated) => {
          onSaved(updated);
          onClose();
        }}
        onCancel={onClose}
      />
    </SidebarDialog>
  );
}

/** Change the shown name of one document. Its original file and title stay stored. */
export function RenameDocumentDialog({
  document,
  onRenamed,
  onClose,
}: {
  readonly document: DocumentCatalogEntry;
  readonly onRenamed: (title: string, restored: boolean) => void;
  readonly onClose: () => void;
}) {
  const [title, setTitle] = useState(document.title);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(next: string | null) {
    if (saving) return;
    setError(null);
    setSaving(true);
    try {
      const saved = await apiClient.renameDocument(document.document_id, next);
      onRenamed(saved.title, next === null);
      onClose();
    } catch (failure) {
      setError(
        failure instanceof ApiRequestError && failure.status === 422
          ? "Enter a name of up to 300 characters."
          : "Could not rename the document. Refresh the documents and try again.",
      );
      setSaving(false);
    }
  }

  return (
    <SidebarDialog title="Rename document" onClose={onClose}>
      <form
        className="text-sm"
        onSubmit={(event) => {
          event.preventDefault();
          const next = title.trim();
          if (!next) return;
          if (next === document.title) onClose();
          else void save(next);
        }}
      >
        <fieldset className="min-w-0 space-y-3" disabled={saving}>
          <input
            aria-label="Document name"
            className="w-full rounded-lg border border-line-strong bg-canvas p-3 text-ink"
            maxLength={300}
            pattern=".*\S.*"
            required
            value={title}
            onChange={(event) => setTitle(event.target.value)}
          />
          <p className="text-xs leading-5 text-subtle">
            Only the shown name changes. The original file and its title stay
            stored.
          </p>
          {error && (
            <p role="alert" className="text-danger">
              {error}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="mr-auto rounded-lg py-2 text-accent underline underline-offset-4"
              onClick={() => void save(null)}
            >
              Use original title
            </button>
            <button
              type="button"
              className="rounded-lg px-3 py-2 text-muted"
              onClick={onClose}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="rounded-lg bg-accent-solid px-4 py-2 font-semibold text-on-accent hover:bg-accent-solid-hover disabled:opacity-50"
            >
              {saving ? "Saving…" : "Save name"}
            </button>
          </div>
        </fieldset>
      </form>
    </SidebarDialog>
  );
}

/** List companies that no document uses, and delete them one by one after a second click. */
export function UnusedCompaniesDialog({
  onDeleted,
  onClose,
}: {
  readonly onDeleted: (companyId: string) => void;
  readonly onClose: () => void;
}) {
  const [companies, setCompanies] = useState<readonly CompanySummary[]>();
  const [hasMore, setHasMore] = useState(false);
  const [confirming, setConfirming] = useState<string>();
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    apiClient
      .listUnusedCompanies(controller.signal)
      .then((page) => {
        if (controller.signal.aborted) return;
        setCompanies(page.items);
        setHasMore(page.has_more);
      })
      .catch(() => {
        if (!controller.signal.aborted)
          setError("Could not load unused companies.");
      });
    return () => controller.abort();
  }, []);

  async function remove(company: CompanySummary) {
    if (deleting) return;
    if (confirming !== company.company_id) {
      setConfirming(company.company_id);
      return;
    }
    setError(null);
    setDeleting(true);
    try {
      await apiClient.deleteCompany(company.company_id);
      setCompanies((current) =>
        current?.filter((item) => item.company_id !== company.company_id),
      );
      onDeleted(company.company_id);
    } catch (failure) {
      setError(
        failure instanceof ApiRequestError && failure.status === 409
          ? `${company.name} has documents now and was not deleted.`
          : `Could not delete ${company.name}. Close this window and open it again to check.`,
      );
    } finally {
      setConfirming(undefined);
      setDeleting(false);
    }
  }

  return (
    <SidebarDialog title="Unused companies" onClose={onClose}>
      <div className="space-y-3 text-sm">
        <p className="leading-6 text-muted">
          These companies have no documents. They can still block a name or
          ticker for another company. Deleting one cannot be undone.
        </p>
        {error && (
          <p role="alert" className="text-danger">
            {error}
          </p>
        )}
        {companies === undefined && !error && <p role="status">Loading…</p>}
        {companies?.length === 0 && (
          <p role="status">There are no unused companies.</p>
        )}
        {companies !== undefined && companies.length > 0 && (
          <ul className="max-h-[50dvh] divide-y divide-line overflow-y-auto overscroll-contain rounded-lg border border-line">
            {companies.map((company) => (
              <li
                key={company.company_id}
                className="flex items-center gap-3 px-3 py-2"
              >
                <span className="min-w-0 flex-1 wrap-anywhere">
                  {company.name}
                  <span className="ml-2 text-xs text-subtle">
                    {company.ticker ?? "No ticker"}
                  </span>
                </span>
                <button
                  type="button"
                  aria-label={`${confirming === company.company_id ? "Confirm deletion of" : "Delete"} ${company.name}`}
                  className={`shrink-0 rounded-lg px-3 py-1.5 font-semibold disabled:opacity-50 ${confirming === company.company_id ? "bg-danger text-canvas" : "text-danger hover:bg-surface-raised"}`}
                  disabled={deleting}
                  onClick={() => void remove(company)}
                >
                  {confirming === company.company_id
                    ? "Confirm delete"
                    : "Delete"}
                </button>
              </li>
            ))}
          </ul>
        )}
        {hasMore && (
          <p className="text-xs text-subtle">
            Only the first 100 are shown. Open this window again for more.
          </p>
        )}
        <div className="flex justify-end">
          <button
            type="button"
            className="rounded-lg px-3 py-2 text-muted"
            onClick={onClose}
          >
            Close
          </button>
        </div>
      </div>
    </SidebarDialog>
  );
}
