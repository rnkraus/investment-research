"use client";

import { useEffect, useRef, useState } from "react";
import {
  ApiRequestError,
  apiClient,
  COMPANY_ASSIGNMENT_LIMIT,
  type DocumentCatalogEntry,
} from "@/lib/api/client";
import { CompanyChip, CompanyFields } from "./document-company-editor";
import { useCompanySelection } from "./document-issuer-picker";
import { DOCUMENT_SELECTION_LIMIT } from "./document-selection";

type Props = {
  documents: readonly DocumentCatalogEntry[];
  disabled: boolean;
  onSaved: (changed: number) => void;
};

export function BulkCompanyEditor({ documents, disabled, onSaved }: Props) {
  const [snapshot, setSnapshot] = useState<readonly DocumentCatalogEntry[]>();
  const tooMany = documents.length > DOCUMENT_SELECTION_LIMIT;
  const label = tooMany
    ? "Select up to " + DOCUMENT_SELECTION_LIMIT + " documents"
    : "Edit companies for selected documents";
  return (
    <>
      <button
        type="button"
        aria-label={label}
        title={label}
        className="grid size-8 place-items-center rounded-lg text-muted hover:bg-surface-raised hover:text-ink focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-40"
        disabled={
          disabled ||
          tooMany ||
          documents.length === 0 ||
          documents.some((d) => d.company_revision === undefined)
        }
        onClick={() => setSnapshot(documents)}
      >
        <svg
          width="17"
          height="17"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <path d="M15 5l4 4M4 16L17 3a2.8 2.8 0 014 4L8 20l-5 1z" />
        </svg>
      </button>
      {snapshot && (
        <CompanyDialog
          documents={snapshot}
          onClose={() => setSnapshot(undefined)}
          onSaved={onSaved}
        />
      )}
    </>
  );
}

function CompanyDialog({
  documents,
  onClose,
  onSaved,
}: Omit<Props, "disabled"> & { onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set());
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const draft = useCompanySelection();
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  const options = new Map(
    documents.flatMap((d) =>
      (d.companies ?? []).map((c) => [c.company_id, c] as const),
    ),
  );
  const additions = [...draft.selected, ...draft.groups];
  const addedIds = new Set(additions.map((c) => c.company_id));
  const existing = [...options.values()].filter(
    (c) => !removed.has(c.company_id) && !addedIds.has(c.company_id),
  );
  const removals = [...removed].filter((id) => !addedIds.has(id));
  const counts = documents.map((d) => {
    const ids = new Set(
      d.companies?.map((c) => c.company_id).filter((id) => !removed.has(id)),
    );
    for (const c of additions) if (c.company_id) ids.add(c.company_id);
    return ids.size + additions.filter((c) => !c.company_id).length;
  });
  const empty = counts.filter((n) => !n).length;
  const overLimit = counts.some((n) => n > COMPANY_ASSIGNMENT_LIMIT);
  const changed =
    removals.length > 0 ||
    additions.some(
      (c) =>
        !c.company_id ||
        documents.some(
          (d) => !d.companies?.some((item) => item.company_id === c.company_id),
        ),
    );
  const locked = pending || draft.busy;
  const blocked =
    locked ||
    !!error ||
    draft.reviewing ||
    !!empty ||
    overLimit ||
    !changed ||
    removals.length > 500;
  async function save() {
    if (blocked) return;
    setPending(true);
    try {
      const result = await apiClient.editDocumentCompanies({
        ...draft.payload,
        ...(removals.length ? { remove_company_ids: removals } : {}),
        targets: documents.map((d) => ({
          document_id: d.document_id,
          expected_document_version_id: d.document_version_id,
          expected_revision: d.company_revision!,
        })),
      });
      onSaved(result.changed);
      onClose();
    } catch (reason) {
      setError(
        reason instanceof ApiRequestError &&
          [404, 409, 422].includes(reason.status)
          ? "No documents changed. Refresh documents and review the selection before trying again."
          : "Could not confirm the changes. Refresh documents to check the saved assignments before retrying.",
      );
    } finally {
      setPending(false);
    }
  }
  return (
    <dialog
      ref={ref}
      aria-label="Edit companies"
      onCancel={(event) => {
        event.preventDefault();
        if (!locked) onClose();
      }}
      className="m-auto max-h-[85dvh] w-[min(30rem,94vw)] overflow-y-auto rounded-2xl border border-line bg-surface p-5 text-sm text-ink shadow-xl backdrop:bg-black/50"
    >
      <div className="mb-4 flex items-center justify-between">
        <h2 className="text-lg font-semibold">Edit companies</h2>
        <span className="text-xs text-muted">{documents.length} selected</span>
      </div>
      <fieldset className="min-w-0 space-y-4" disabled={pending || !!error}>
        {existing.length > 0 && (
          <ul aria-label="Current companies" className="space-y-1">
            {existing.map((company) => {
              const count = documents.filter((d) =>
                d.companies?.some((c) => c.company_id === company.company_id),
              ).length;
              return (
                <CompanyChip
                  key={company.company_id}
                  company={company}
                  detail={
                    documents.length > 1
                      ? count + " of " + documents.length
                      : undefined
                  }
                  onRemove={() =>
                    setRemoved((current) =>
                      new Set(current).add(company.company_id),
                    )
                  }
                />
              );
            })}
          </ul>
        )}
        {removed.size > 0 && (
          <button
            type="button"
            className="text-xs underline"
            onClick={() => setRemoved(new Set())}
          >
            Undo removals
          </button>
        )}
        <CompanyFields draft={draft} required />
        <p className="text-xs text-muted">
          New companies apply to all selected documents. Other links stay
          unchanged.
        </p>
        {!!empty && (
          <p role="status">
            {empty} of {documents.length} documents would have no company.
            Select at least one company per document.
          </p>
        )}
        {removals.length > 500 && (
          <p role="alert">Remove up to 500 company links at a time.</p>
        )}
        <details className="rounded-lg border border-line p-2">
          <summary className="cursor-pointer font-semibold">
            Documents in this edit · {documents.length}
          </summary>
          <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto text-xs">
            {documents.map((d) => (
              <li key={d.document_id} className="break-words">
                {d.title}
              </li>
            ))}
          </ul>
        </details>
      </fieldset>

      {overLimit && (
        <p role="alert">
          A document would exceed the limit of {COMPANY_ASSIGNMENT_LIMIT}{" "}
          companies.
        </p>
      )}
      {error && (
        <p role="alert" className="mt-3 text-danger">
          {error}
        </p>
      )}
      <div className="mt-5 flex justify-end gap-3">
        <button type="button" disabled={locked} onClick={onClose}>
          {error ? "Close" : "Cancel"}
        </button>
        <button
          type="button"
          disabled={blocked}
          onClick={() => void save()}
          className="rounded-lg bg-accent-solid px-3 py-2 font-semibold text-on-accent disabled:opacity-50"
        >
          {pending ? "Saving…" : "Save changes"}
        </button>
      </div>
    </dialog>
  );
}
