import type { SecSchema } from "../../lib/api/client.ts";
import type { Company, Filing } from "./sec-discovery.ts";

export type Limits = SecSchema["SecImportLimits"];
export type FilingDocument = SecSchema["SecDocumentView"];
type Source = SecSchema["SecDocumentSelection"];

export interface SelectedDocument {
  readonly source: Source;
  readonly company: Company;
  readonly group: Group | null;
  readonly form: Filing["form"];
  readonly sizeBytes: FilingDocument["size_bytes"];
}

export type Draft = readonly SelectedDocument[];
export type Group = SecSchema["SecGroupChoice"];

export function newGroup(company: Company): Group {
  return {
    cik: company.cik,
    name: company.name,
    ticker: company.listings[0].ticker,
    company_id: null,
  };
}

export function initialGroup(company: Company) {
  return (
    company.saved_group ??
    (company.suggestions.length > 1
      ? null
      : (company.suggestions[0] ?? newGroup(company)))
  );
}

export function directEditGroup(company: Company): Group | null {
  if (company.saved_group) return company.saved_group;
  const tickers = new Set(company.listings.map(({ ticker }) => ticker));
  return tickers.size === 1 ? initialGroup(company) : null;
}

export function issuers(items: Draft) {
  return [...new Map(items.map((item) => [item.source.cik, item])).values()];
}

export function groups(items: Draft) {
  return issuers(items).flatMap(({ group }) => (group ? [group] : []));
}

function sameFiling(a: Source, b: Filing) {
  return a.cik === b.cik && a.accession_number === b.accession_number;
}

// Reserve the fixed-width UUID without issuing a confirmation key or a request.
const encoder = new TextEncoder();
const jsonBytes = (value: unknown) =>
  encoder.encode(JSON.stringify(value)).length;

function manifestBytes(items: Draft) {
  return jsonBytes({
    request_id: "00000000-0000-4000-8000-000000000000",
    selections: items.map(({ source }) => source),
    company_groups: groups(items),
  });
}

function formatIssue(
  filename: string,
  size: FilingDocument["size_bytes"],
  limits: Limits,
) {
  if (/\.html?$/i.test(filename)) {
    if (!limits.html_max_bytes) return "formatDisabled";
    if (size == null) return "unknownSize";
    if (size > limits.html_max_bytes) return "tooLarge";
  } else if (!/\.pdf$/i.test(filename)) return "formatDisabled";
  if (size === 0) return "notImportable";
}

// Only server-approved rows enter the draft. Recheck mutable limits before POST.
export function confirmationIssue(items: Draft, limits: Limits | null) {
  if (!items.length || limits?.availability !== "ready") return "readOnly";
  if (items.length > limits.max_items) return "itemLimit";
  if (manifestBytes(items) > limits.max_manifest_bytes) return "manifestLimit";
  for (const { source, sizeBytes } of items) {
    const issue = formatIssue(source.filename, sizeBytes, limits);
    if (issue) return issue;
  }
}

export function documentSelection(
  items: Draft,
  limits: Limits,
  onChange: (items: Draft) => void,
) {
  function choice(filing: Filing, doc: FilingDocument, company: Company) {
    const { cik, accession_number, filing_date, form } = filing;
    const { sequence, document_type, filename } = doc;
    const source = {
      cik,
      accession_number,
      filing_date,
      sequence,
      document_type,
      filename,
    };
    const selected = items.find(
      ({ source: s }) =>
        sameFiling(s, filing) &&
        s.filing_date === filing_date &&
        s.sequence === sequence &&
        s.filename === filename &&
        s.document_type === document_type,
    );

    const previous = items.find((item) => item.source.cik === cik);
    const candidate = {
      source,
      company: previous?.company ?? company,
      form,
      sizeBytes: doc.size_bytes,
      group: previous ? previous.group : initialGroup(company),
    };
    function blocked() {
      if (selected) return;
      if (limits.availability !== "ready") return "readOnly";
      if (
        company.cik !== cik ||
        doc.cik !== cik ||
        doc.accession_number !== accession_number ||
        !filing.is_selectable_for_discovery ||
        (doc.primary &&
          (document_type !== form || filename !== filing.primary_document))
      )
        return "indexChanged";
      const issue = formatIssue(filename, doc.size_bytes, limits);
      if (issue) return issue;
      if (!doc.importable) return "notImportable";
      if (
        items.some(
          ({ source: s }) =>
            sameFiling(s, filing) &&
            (s.filing_date !== filing_date ||
              s.sequence === sequence ||
              s.filename === filename),
        )
      )
        return "indexChanged";
      if (items.length >= limits.max_items) return "itemLimit";
      if (manifestBytes([...items, candidate]) > limits.max_manifest_bytes)
        return "manifestLimit";
    }

    const reason = blocked();
    return {
      checked: !!selected,
      reason,
      toggle() {
        if (reason) return;
        onChange(
          selected
            ? items.filter((item) => item !== selected)
            : [...items, candidate],
        );
      },
    } as const;
  }

  return {
    choice,
    count: (filing: Filing) =>
      items.filter(({ source }) => sameFiling(source, filing)).length,
  };
}

export type DocumentSelection = ReturnType<typeof documentSelection>;
