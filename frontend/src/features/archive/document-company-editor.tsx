"use client";

import { useEffect, useId, useState } from "react";

import {
  apiClient,
  ApiRequestError,
  COMPANY_ASSIGNMENT_LIMIT,
  type CompanyCatalogPage,
  type CompanySummary,
  type DocumentCompanyAssignment,
} from "@/lib/api/client";

import {
  DocumentIssuerPicker,
  useCompanySelection,
  type CompanyDraft,
} from "./document-issuer-picker";

const buttonClass =
  "rounded-lg border border-line-strong bg-surface px-2 py-1.5 text-xs font-semibold text-muted hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50";
const inputClass =
  "w-full rounded-lg border border-line-strong bg-surface px-2 py-1.5 text-sm text-ink focus-visible:outline-2 focus-visible:outline-accent";
// HTML counts UTF-16 units. Allow every 200-code-point name accepted by the API.
const nameInputMaxLength = 400;
const tickerMaxLength = 20;

function companyLabel(company: CompanySummary): string {
  return company.ticker ? `${company.name} (${company.ticker})` : company.name;
}

export function CompanyChip({
  company,
  detail,
  onRemove,
}: {
  company: CompanySummary;
  detail?: string;
  onRemove: () => void;
}) {
  return (
    <li className="flex items-center justify-between gap-2 rounded-lg bg-surface-raised px-3 py-2">
      <span className="min-w-0 break-words">
        {companyLabel(company)}
        {detail && <span className="ml-2 text-xs text-muted">{detail}</span>}
      </span>
      <button
        type="button"
        className="px-1 text-lg text-muted hover:text-ink"
        aria-label={`Remove ${company.name}`}
        onClick={onRemove}
      >
        ×
      </button>
    </li>
  );
}

export function DocumentCompanyEditor({
  documentId,
  documentTitle,
  panelId,
  onAssignmentsSaved,
  onCompanyUpdated,
}: {
  readonly documentId: string;
  readonly documentTitle: string;
  readonly panelId: string;
  readonly onAssignmentsSaved?: (
    companies: readonly CompanySummary[],
    revision: number,
  ) => void;
  readonly onCompanyUpdated?: (company: CompanySummary) => void;
}) {
  const [snapshot, setSnapshot] = useState<DocumentCompanyAssignment | null>(
    null,
  );
  const draft = useCompanySelection();
  const { selected, setSelected, setGroups, setIssuer } = draft;
  const [pending, setPending] = useState<"load" | "save" | null>("load");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [needsReload, setNeedsReload] = useState(false);
  const [reloadCount, setReloadCount] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const current = await apiClient.getDocumentCompanies(
          documentId,
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setSnapshot(current);
          setSelected(current.companies);
          setGroups([]);
          setIssuer(undefined);
          setNeedsReload(false);
        }
      } catch {
        if (!controller.signal.aborted)
          setError("Could not load company assignments.");
      } finally {
        if (!controller.signal.aborted) setPending(null);
      }
    }
    void load();
    return () => controller.abort();
  }, [documentId, reloadCount, setSelected, setGroups, setIssuer]);

  const isBusy = pending !== null;

  const changed =
    snapshot !== null &&
    (draft.groups.length > 0 ||
      snapshot.companies.length !== selected.length ||
      snapshot.companies.some(
        (company) =>
          !selected.some((item) => item.company_id === company.company_id),
      ));

  async function save() {
    if (snapshot === null || !draft.count || isBusy || needsReload || !changed)
      return;
    setError(null);
    setNotice(null);
    setPending("save");
    try {
      const saved = await apiClient.replaceDocumentCompanies(documentId, {
        expected_document_version_id: snapshot.document_version_id,
        expected_revision: snapshot.revision,
        ...draft.payload,
      });
      setSnapshot(saved);
      draft.reset(saved.companies);
      setNotice("Company assignments saved.");
      onAssignmentsSaved?.(saved.companies, saved.revision);
    } catch (failure) {
      setNeedsReload(true);
      setError(
        failure instanceof ApiRequestError && failure.status === 409
          ? "Company assignments changed elsewhere. Reload before saving again."
          : "Could not confirm your changes. Reload assignments before retrying.",
      );
    } finally {
      setPending(null);
    }
  }

  return (
    <section
      id={panelId}
      aria-label={`Companies for ${documentTitle}`}
      className="mt-3 space-y-3 rounded-xl border border-line bg-canvas p-3 text-xs"
    >
      {pending === "load" && <p role="status">Loading company assignments…</p>}
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="text-accent">
          {notice}
        </p>
      )}
      {(needsReload || snapshot === null) && pending !== "load" && (
        <button
          type="button"
          className={buttonClass}
          disabled={isBusy}
          onClick={() => {
            setError(null);
            setNotice(null);
            setPending("load");
            setReloadCount((current) => current + 1);
          }}
        >
          Reload assignments
        </button>
      )}
      {snapshot !== null && (
        <fieldset
          disabled={isBusy || needsReload}
          className="min-w-0 space-y-3"
        >
          <legend className="mb-2 font-semibold text-ink">
            Selected companies
          </legend>
          <CompanyFields
            draft={draft}
            onCompanyUpdated={onCompanyUpdated}
            editor
          />
          <button
            type="button"
            className="rounded-lg bg-accent-solid px-3 py-2 font-semibold text-on-accent hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50"
            disabled={!changed || !draft.count || draft.busy || draft.reviewing}
            onClick={() => void save()}
          >
            {pending === "save" ? "Saving…" : "Save companies"}
          </button>
        </fieldset>
      )}
    </section>
  );
}

export function CompanyFields({
  draft,
  onCompanyUpdated,
  editor = false,
  required = false,
}: {
  draft: CompanyDraft;
  onCompanyUpdated?: (company: CompanySummary) => void;
  editor?: boolean;
  required?: boolean;
}) {
  const { selected, setSelected, groups } = draft;
  const { atLimit } = draft;
  const { pending, setPending, busy: isBusy } = draft;
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const searchId = useId();
  const nameId = useId();
  const tickerId = useId();
  const [searchText, setSearchText] = useState("");
  const [results, setResults] = useState<{
    query: string;
    page: CompanyCatalogPage;
    assignedOnly: boolean;
  } | null>(null);
  const [newName, setNewName] = useState("");
  const [newTicker, setNewTicker] = useState("");
  const [companyEdit, setCompanyEdit] = useState<{
    company: CompanySummary;
    name: string;
    ticker: string;
  } | null>(null);
  async function search(query: string, cursor?: string, assignedOnly = true) {
    if (isBusy) return;
    setCompanyEdit(null);
    setError(null);
    setNotice(null);
    setPending("search");
    try {
      setResults({
        query,
        assignedOnly,
        page: await apiClient.listCompanies(query, cursor, assignedOnly),
      });
    } catch {
      setError(
        "Could not search companies. Run the search again to start from the first page.",
      );
    } finally {
      setPending(null);
    }
  }

  function selectCompany(company: CompanySummary) {
    setNotice(null);
    setSearchText("");
    setResults(null);
    if (
      !groups.some((g) => g.company_id === company.company_id) &&
      !selected.some((c) => c.company_id === company.company_id)
    )
      draft.choose(company);
  }

  async function create() {
    const name = newName.trim();
    if (!name || isBusy || atLimit) return;
    setError(null);
    setNotice(null);
    setPending("create");
    try {
      selectCompany(
        await apiClient.createCompany(name, newTicker.trim() || undefined),
      );
      setNewName("");
      setNewTicker("");
      setNotice("Company created and selected.");
    } catch (failure) {
      if (failure instanceof ApiRequestError && failure.status === 409) {
        setSearchText(name);
        await search(name, undefined, false);
        setNotice(
          "That name is already in use. Choose the existing company above, including groups without documents.",
        );
      } else if (failure instanceof ApiRequestError && failure.status === 422) {
        setError(
          "Enter a valid company name and a ticker of up to 20 letters, numbers, dots or hyphens.",
        );
      } else {
        setError(
          "Could not confirm company creation. Search for the name before retrying.",
        );
      }
    } finally {
      setPending(null);
    }
  }

  async function saveCompany() {
    if (companyEdit === null || isBusy) return;
    const { company } = companyEdit;
    const name = companyEdit.name.trim();
    const ticker = companyEdit.ticker.trim() || null;
    if (!name) return;
    const changes = {
      ...(name === company.name ? {} : { name }),
      ...(ticker === (company.ticker ?? null) ? {} : { ticker }),
    };
    if (Object.keys(changes).length === 0) {
      setCompanyEdit(null);
      return;
    }
    setError(null);
    setNotice(null);
    setPending("edit");
    try {
      const updated = await apiClient.updateCompanyDetails(
        company.company_id,
        changes,
      );
      onCompanyUpdated?.(updated);
      setSelected((current) =>
        current.map((company) =>
          company.company_id === updated.company_id ? updated : company,
        ),
      );
      setCompanyEdit(null);
      // Restart the applied search because the edited company may no longer match.
      if (results !== null) {
        setResults(null);
        await search(results.query);
      }
      setNotice("Company details saved.");
    } catch (failure) {
      if (failure instanceof ApiRequestError && failure.status === 409) {
        setError("That company name already exists.");
      } else if (failure instanceof ApiRequestError && failure.status === 422) {
        setError("Enter a valid company name and ticker.");
      } else {
        setError(
          "Could not save the company. Search again to check its current details.",
        );
      }
    } finally {
      setPending(null);
    }
  }

  const local = (
    <div className="space-y-3 text-xs">
      <div
        className="space-y-1.5"
        onKeyDown={(event) => {
          if (
            event.key === "Enter" &&
            event.target instanceof HTMLInputElement
          ) {
            event.preventDefault();
            void search(searchText.trim());
          }
        }}
      >
        <label htmlFor={searchId} className="font-semibold">
          Search companies
        </label>
        <div className="flex gap-2">
          <input
            id={searchId}
            className={inputClass}
            maxLength={nameInputMaxLength}
            placeholder="Name or ticker"
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
          />
          <button
            type="button"
            onClick={() => void search(searchText.trim())}
            className={buttonClass}
          >
            {pending === "search" ? "Searching…" : "Search"}
          </button>
        </div>
      </div>
      {results && (
        <div className="space-y-2" aria-label="Company search results">
          {results.page.items.length === 0 ? (
            <p>No matching companies.</p>
          ) : (
            <ul className="space-y-1">
              {results.page.items.map((company) => {
                const isSelected =
                  groups.some((g) => g.company_id === company.company_id) ||
                  selected.some(
                    (item) => item.company_id === company.company_id,
                  );
                return (
                  <li key={company.company_id} className="space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="min-w-0 break-words">
                        {companyLabel(company)}
                      </span>
                      <button
                        type="button"
                        className={buttonClass}
                        disabled={isSelected || atLimit}
                        aria-label={`${isSelected ? "Selected" : "Select"} ${company.name}`}
                        onClick={() => selectCompany(company)}
                      >
                        {isSelected ? "Selected" : "Select"}
                      </button>
                    </div>
                    {editor &&
                      (companyEdit?.company.company_id ===
                      company.company_id ? (
                        <form
                          className="space-y-1"
                          onSubmit={(event) => {
                            event.preventDefault();
                            void saveCompany();
                          }}
                        >
                          <label
                            className="block font-semibold"
                            htmlFor={`${nameId}-edit`}
                          >
                            Company name
                          </label>
                          <input
                            id={`${nameId}-edit`}
                            className={inputClass}
                            maxLength={nameInputMaxLength}
                            required
                            value={companyEdit.name}
                            onChange={(event) =>
                              setCompanyEdit({
                                ...companyEdit,
                                name: event.target.value,
                              })
                            }
                          />
                          <label
                            className="block font-semibold"
                            htmlFor={`${tickerId}-edit`}
                          >
                            Company ticker
                          </label>
                          <input
                            id={`${tickerId}-edit`}
                            className={inputClass}
                            maxLength={tickerMaxLength}
                            value={companyEdit.ticker}
                            onChange={(event) =>
                              setCompanyEdit({
                                ...companyEdit,
                                ticker: event.target.value,
                              })
                            }
                          />
                          <div className="flex flex-wrap gap-2">
                            <button type="submit" className={buttonClass}>
                              Save company details
                            </button>
                            <button
                              type="button"
                              className={buttonClass}
                              onClick={() => setCompanyEdit(null)}
                            >
                              Cancel
                            </button>
                          </div>
                        </form>
                      ) : (
                        <button
                          type="button"
                          className="font-semibold text-accent underline focus-visible:outline-2"
                          aria-label={`Edit company details for ${company.name}`}
                          onClick={() =>
                            setCompanyEdit({
                              company,
                              name: company.name,
                              ticker: company.ticker ?? "",
                            })
                          }
                        >
                          Edit company details
                        </button>
                      ))}
                  </li>
                );
              })}
            </ul>
          )}
          {results.page.next_cursor != null && (
            <button
              type="button"
              className={buttonClass}
              onClick={() =>
                void search(
                  results.query,
                  results.page.next_cursor ?? undefined,
                  results.assignedOnly,
                )
              }
            >
              Next company page
            </button>
          )}
        </div>
      )}
      <div
        className="space-y-1.5"
        onKeyDown={(event) => {
          if (
            event.key === "Enter" &&
            event.target instanceof HTMLInputElement
          ) {
            event.preventDefault();
            void create();
          }
        }}
      >
        <label htmlFor={nameId} className="font-semibold">
          New company name
        </label>
        <input
          id={nameId}
          className={inputClass}
          maxLength={nameInputMaxLength}
          value={newName}
          onChange={(event) => setNewName(event.target.value)}
        />
        <label htmlFor={tickerId} className="block font-semibold">
          Ticker (optional)
        </label>
        <input
          id={tickerId}
          className={inputClass}
          maxLength={tickerMaxLength}
          placeholder="e.g. NVDA"
          value={newTicker}
          onChange={(event) => setNewTicker(event.target.value)}
        />
        <button
          type="button"
          onClick={() => void create()}
          className={buttonClass}
          disabled={!newName.trim() || atLimit}
        >
          {pending === "create" ? "Creating…" : "Create and select"}
        </button>
      </div>
    </div>
  );
  return (
    <fieldset className="min-w-0 space-y-2" disabled={isBusy}>
      {!editor && (
        <legend className="mb-2 text-sm font-semibold text-ink">
          Company{" "}
          {!required && (
            <span className="font-normal text-muted">(optional)</span>
          )}
        </legend>
      )}
      {!editor && selected.length === 0 ? null : draft.count === 0 ? (
        <p className="text-muted">Select at least one company to save.</p>
      ) : (
        <ul className="space-y-1">
          {selected.map((company) => (
            <CompanyChip
              key={company.company_id}
              company={company}
              onRemove={() => {
                setNotice(null);
                setSelected((current) =>
                  current.filter(
                    (item) => item.company_id !== company.company_id,
                  ),
                );
              }}
            />
          ))}
        </ul>
      )}
      {atLimit && (
        <p className="text-muted">
          You can link up to {COMPANY_ASSIGNMENT_LIMIT} companies.
        </p>
      )}

      <DocumentIssuerPicker draft={draft} />
      {error && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="text-sm text-accent">
          {notice}
        </p>
      )}
      {editor ? (
        local
      ) : (
        <details className="text-sm">
          <summary className="mb-2 cursor-pointer text-xs font-medium text-muted">
            Find or create a local company
          </summary>
          {local}
        </details>
      )}
    </fieldset>
  );
}
