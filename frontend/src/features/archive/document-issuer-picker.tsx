"use client";

import { useEffect, useRef, useState } from "react";
import {
  apiClient,
  COMPANY_ASSIGNMENT_LIMIT,
  type CompanySummary,
} from "@/lib/api/client";
import { Issuer } from "./sec-company-search";
import { IssuerGroup } from "./sec-company-groups";
import type { Company } from "./sec-discovery";
import { directEditGroup, initialGroup, type Group } from "./sec-selection";

export function useCompanySelection() {
  const [selected, setSelected] = useState<readonly CompanySummary[]>([]);
  const [groups, setGroups] = useState<readonly Group[]>([]);
  const [issuer, setIssuer] = useState<Company>();
  const [pending, setPending] = useState<"search" | "create" | "edit" | null>(
    null,
  );
  const count = selected.length + groups.length;
  const atLimit = count >= COMPANY_ASSIGNMENT_LIMIT;
  function choose(company: CompanySummary | Group) {
    if (atLimit) return;
    const retained = selected.filter(
      (c) => c.company_id !== company.company_id,
    );
    if ("cik" in company) {
      setSelected(retained);
      setGroups([
        ...groups,
        {
          ...company,
          name: company.name.trim().normalize("NFC").replace(/\s+/gu, " "),
        },
      ]);
    } else {
      setSelected([...retained, company]);
    }
  }
  function reset(companies: readonly CompanySummary[] = []) {
    setSelected(companies);
    setGroups([]);
    setIssuer(undefined);
  }
  return {
    selected,
    setSelected,
    atLimit,
    choose,
    groups,
    setGroups,
    issuer,
    setIssuer,
    reviewing: issuer !== undefined,
    pending,
    setPending,
    busy: pending !== null,
    reset,
    count,
    payload: {
      company_ids: selected.map((c) => c.company_id),
      ...(groups.length ? { sec_groups: groups } : {}),
    },
  };
}

export type CompanyDraft = ReturnType<typeof useCompanySelection>;
const button =
  "shrink-0 rounded-lg border border-line-strong px-3 py-2 text-xs font-semibold hover:border-accent-deep disabled:opacity-50";

export function DocumentIssuerPicker({
  draft,
  editing,
}: {
  draft: CompanyDraft;
  editing: boolean;
}) {
  const { groups, setGroups, issuer, setIssuer, atLimit } = draft;
  const [term, setTerm] = useState("");
  const [results, setResults] = useState<readonly Company[]>();
  const [choice, setChoice] = useState<Group | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  function clear(value = "") {
    active.current?.abort();
    setResults(undefined);
    setError(false);
    setLoading(false);
    setTerm(value);
    setIssuer(undefined);
    setChoice(null);
  }
  async function search() {
    if (!term.trim() || loading) return;
    clear(term);
    const controller = new AbortController();
    active.current = controller;
    setLoading(true);
    try {
      const page = await apiClient.sec.searchCompanies(
        { term: term.trim(), limit: 20 },
        controller.signal,
      );
      if (!controller.signal.aborted) setResults(page.items);
    } catch {
      if (!controller.signal.aborted) setError(true);
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }
  function duplicate(g: Group) {
    return groups.some(
      (item) =>
        item.cik === g.cik ||
        (g.company_id
          ? item.company_id === g.company_id
          : item.name.toLowerCase() === g.name.trim().toLowerCase()),
    );
  }
  function add(g: Group) {
    if (duplicate(g) || atLimit) return;
    draft.choose(g);
    clear();
  }
  return (
    <div className="min-w-0 space-y-2 text-sm text-ink">
      {groups.map((g) => (
        <div
          key={g.cik}
          className="flex items-center justify-between gap-2 rounded-lg bg-surface-raised px-3 py-2"
        >
          <span className="min-w-0 break-words">
            {g.name}
            {g.ticker && " (" + g.ticker + ")"}{" "}
            <span className="text-xs text-muted">· CIK {g.cik}</span>
          </span>
          <button
            type="button"
            className="px-1 text-lg text-muted hover:text-ink"
            aria-label={"Remove " + g.name}
            onClick={() =>
              setGroups(groups.filter((item) => item.cik !== g.cik))
            }
          >
            ×
          </button>
        </div>
      ))}
      {issuer ? (
        <div className="space-y-2 rounded-lg border border-line p-3">
          <IssuerGroup company={issuer} group={choice} change={setChoice} />
          <div className="flex gap-2">
            <button
              className={button}
              type="button"
              disabled={!choice?.name.trim() || duplicate(choice) || atLimit}
              onClick={() => choice && add(choice)}
            >
              Add company
            </button>
            <button type="button" className={button} onClick={() => clear()}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        !atLimit && (
          <>
            <div className="flex gap-2">
              <input
                aria-label="SEC company name or ticker"
                autoComplete="off"
                maxLength={200}
                value={term}
                className="min-w-0 flex-1 rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm focus-visible:outline-accent"
                placeholder="Search company name or ticker…"
                onChange={(event) => clear(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.preventDefault();
                    void search();
                  }
                }}
              />
              <button
                className={button}
                type="button"
                disabled={!term.trim() || loading}
                onClick={() => void search()}
              >
                {loading ? "Searching…" : "Search SEC"}
              </button>
            </div>
            {error && (
              <p role="alert" className="text-xs text-warning">
                SEC search is unavailable. Use a local company or continue
                without one.
              </p>
            )}
            {results?.length === 0 && (
              <p role="status" className="text-xs text-muted">
                No SEC companies found. Try a ticker or use a local company.
              </p>
            )}
            {!!results?.length && (
              <div className="max-h-52 overflow-y-auto rounded-lg border border-line">
                {results.map((company) => (
                  <button
                    type="button"
                    key={company.cik}
                    className="block w-full border-b border-line p-2 text-left last:border-none hover:bg-surface-raised disabled:opacity-50"
                    disabled={
                      groups.some((g) => g.cik === company.cik) ||
                      !!(company.saved_group && duplicate(company.saved_group))
                    }
                    onClick={() => {
                      const direct = editing
                        ? directEditGroup(company)
                        : company.saved_group;
                      if (direct && !duplicate(direct)) {
                        add(direct);
                        return;
                      }
                      setIssuer(company);
                      setChoice(initialGroup(company));
                    }}
                  >
                    <Issuer company={company} />
                  </button>
                ))}
              </div>
            )}
          </>
        )
      )}
    </div>
  );
}
