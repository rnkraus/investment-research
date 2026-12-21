import type { SecSchema } from "../../lib/api/client.ts";
import type { Filing } from "./sec-discovery.ts";

export type Limits = SecSchema["SecImportLimits"];
export type FilingDocument = SecSchema["SecDocumentView"];
type Source = SecSchema["SecDocumentSelection"];

export interface SelectedDocument {
  readonly source: Source;
  readonly company: string;
  readonly form: Filing["form"];
}

export type Draft = readonly SelectedDocument[];

function sameFiling(a: Source, b: Filing) {
  return a.cik === b.cik && a.accession_number === b.accession_number;
}

// Reserve the fixed-width UUID without issuing a confirmation key or a request.
const encoder = new TextEncoder();
const jsonBytes = (value: unknown) =>
  encoder.encode(JSON.stringify(value)).length;

export function documentSelection(
  items: Draft,
  limits: Limits,
  onChange: (items: Draft) => void,
) {
  const bytes = jsonBytes({
    request_id: "00000000-0000-4000-8000-000000000000",
    selections: items.map(({ source }) => source),
  });

  function choice(filing: Filing, doc: FilingDocument, company: string) {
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

    function blocked() {
      if (selected) return;
      if (limits.availability !== "ready") return "readOnly";
      if (
        doc.cik !== cik ||
        doc.accession_number !== accession_number ||
        !filing.is_selectable_for_discovery ||
        (doc.primary &&
          (document_type !== form || filename !== filing.primary_document))
      )
        return "indexChanged";
      if (/\.html?$/i.test(filename)) {
        if (!limits.html_max_bytes) return "formatDisabled";
        if (doc.size_bytes == null) return "unknownSize";
        if (doc.size_bytes > limits.html_max_bytes) return "tooLarge";
      } else if (!/\.pdf$/i.test(filename)) return "formatDisabled";
      if (!doc.importable || doc.size_bytes === 0) return "notImportable";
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
      if (
        bytes + jsonBytes(source) + (items.length ? 1 : 0) >
        limits.max_manifest_bytes
      )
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
            : [...items, { source, company, form }],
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
