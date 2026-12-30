"use client";

import { useId, useState } from "react";

import {
  apiClient,
  ApiRequestError,
  COMPANY_ALIAS_LIMIT,
  type CompanySummary,
} from "@/lib/api/client";

const inputClass =
  "mt-1 w-full rounded-lg border border-line-strong bg-canvas px-2 py-1.5 text-sm text-ink focus-visible:outline-2 focus-visible:outline-accent";

/** One name per line, because a registered name can contain a comma. */
function readNames(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim().replace(/\s+/gu, " "))
    .filter(Boolean);
}

/** Edit the name, the ticker and the further names of one company. */
export function CompanyDetailsForm({
  company,
  onSaved,
  onCancel,
}: {
  readonly company: CompanySummary;
  readonly onSaved: (company: CompanySummary) => void;
  readonly onCancel: () => void;
}) {
  const id = useId();
  const known = company.also_known_as ?? [];
  const [name, setName] = useState(company.name);
  const [ticker, setTicker] = useState(company.ticker ?? "");
  const [names, setNames] = useState(known.join("\n"));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    const nextName = name.trim();
    const nextTicker = ticker.trim() || null;
    const nextNames = readNames(names);
    if (!nextName || saving) return;
    if (nextNames.length > COMPANY_ALIAS_LIMIT) {
      setError(`Enter up to ${COMPANY_ALIAS_LIMIT} further names.`);
      return;
    }
    const changes = {
      ...(nextName === company.name ? {} : { name: nextName }),
      ...(nextTicker === (company.ticker ?? null)
        ? {}
        : { ticker: nextTicker }),
      ...(nextNames.join("\n") === known.join("\n")
        ? {}
        : { also_known_as: nextNames }),
    };
    if (Object.keys(changes).length === 0) {
      onCancel();
      return;
    }
    setError(null);
    setSaving(true);
    try {
      onSaved(
        await apiClient.updateCompanyDetails(company.company_id, changes),
      );
    } catch (failure) {
      const status = failure instanceof ApiRequestError ? failure.status : 0;
      setError(
        status === 409
          ? "One of these names or tickers already belongs to another company. If it has no documents, delete it under “Unused companies” below the document list."
          : status === 422
            ? "Enter a valid company name and ticker. Further names need at least two characters and a letter."
            : "Could not save the company. Refresh the documents to check its current details.",
      );
      setSaving(false);
    }
  }

  return (
    <form
      className="space-y-3 text-sm"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <fieldset className="min-w-0 space-y-3" disabled={saving}>
        <div>
          <label className="font-semibold" htmlFor={`${id}-name`}>
            Company name
          </label>
          <input
            id={`${id}-name`}
            className={inputClass}
            // HTML counts UTF-16 units. Allow every 200-code-point name accepted by the API.
            maxLength={400}
            required
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </div>
        <div>
          <label className="font-semibold" htmlFor={`${id}-ticker`}>
            Company ticker
          </label>
          <input
            id={`${id}-ticker`}
            className={inputClass}
            maxLength={20}
            value={ticker}
            onChange={(event) => setTicker(event.target.value)}
          />
        </div>
        <div>
          <label className="font-semibold" htmlFor={`${id}-names`}>
            Also known as
          </label>
          <textarea
            id={`${id}-names`}
            aria-describedby={`${id}-help`}
            className={inputClass}
            rows={3}
            placeholder={"TSMC\nGoogle"}
            value={names}
            onChange={(event) => setNames(event.target.value)}
          />
          <p id={`${id}-help`} className="text-xs leading-5 text-subtle">
            Further tickers, names or products, one per line. They help to find
            this company in your questions. An entry in capitals such as TSMC is
            only found in capitals.
          </p>
        </div>
        {error && (
          <p role="alert" className="text-danger">
            {error}
          </p>
        )}
        <div className="flex flex-wrap justify-end gap-2">
          <button
            type="button"
            className="rounded-lg px-3 py-2 text-muted"
            onClick={onCancel}
          >
            Cancel
          </button>
          <button
            type="submit"
            className="rounded-lg bg-accent-solid px-4 py-2 font-semibold text-on-accent hover:bg-accent-solid-hover disabled:opacity-50"
          >
            {saving ? "Saving…" : "Save company details"}
          </button>
        </div>
      </fieldset>
    </form>
  );
}
