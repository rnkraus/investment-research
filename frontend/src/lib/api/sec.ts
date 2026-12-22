import type { components } from "./generated/sec-schema";
import { isUuid } from "./response-guards.ts";
import {
  isLimits,
  isArchiveCompanies,
  isGroupChoice,
  isResolution,
  isFilingPage,
  isDocuments,
  isSelection,
  isAccepted,
  isImportStatus,
  isRecent,
} from "./sec-guards.ts";
import {
  ApiProtocolError,
  ApiRequestError,
  requestJson,
  type FetchImplementation,
} from "./transport.ts";

export type SecSchema = components["schemas"];

function importPath(id: string) {
  if (!isUuid(id)) throw new ApiProtocolError("Invalid SEC import ID.");
  return "/imports/" + id;
}

function reference({
  cik,
  accession_number,
  filing_date,
}: SecSchema["SecFilingReference"]) {
  return { cik, accession_number, filing_date };
}

// Only the reviewed company identity may accompany the six source fields.
function manifest({
  request_id,
  selections,
  company_groups,
}: SecSchema["SecImportRequest"]) {
  if (
    !isUuid(request_id) ||
    !Array.isArray(selections) ||
    !selections.length ||
    selections.length > 100
  )
    throw new ApiProtocolError("Invalid SEC import request.");
  const selected = new Set(selections.map((item) => item?.cik));
  if (
    company_groups !== undefined &&
    (!Array.isArray(company_groups) ||
      !company_groups.every(
        (g) => isGroupChoice(g) && selected.delete(g.cik),
      ) ||
      selected.size)
  )
    throw new ApiProtocolError("Invalid SEC company groups.");
  const dates = new Map<string, string>();
  const sequences = new Set<string>();
  const names = new Set<string>();
  return {
    request_id,
    ...(company_groups && {
      company_groups: company_groups.map(
        ({ cik, company_id, name, ticker }) => ({
          cik,
          company_id,
          name,
          ticker,
        }),
      ),
    }),
    selections: selections.map((item) => {
      if (!isSelection(item))
        throw new ApiProtocolError("Invalid SEC document.");
      const key = item.cik + "/" + item.accession_number + "/";
      if (
        (dates.has(key) && dates.get(key) !== item.filing_date) ||
        sequences.has(key + item.sequence) ||
        names.has(key + item.filename)
      )
        throw new ApiProtocolError("Conflicting SEC selection.");
      dates.set(key, item.filing_date);
      sequences.add(key + item.sequence);
      names.add(key + item.filename);
      const { sequence, document_type, filename } = item;
      return { ...reference(item), sequence, document_type, filename };
    }),
  };
}

export function secApi(send: FetchImplementation) {
  async function request<T>(
    path: string,
    guard: (value: unknown) => value is T,
    signal?: AbortSignal,
    body?: object,
  ) {
    signal?.throwIfAborted();
    const result = await requestJson(send, "/api/v1/sec" + path, guard, {
      signal,
      cache: "no-store",
      mode: "same-origin",
      ...(body === undefined
        ? { method: "GET" }
        : {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify(body),
          }),
    });
    signal?.throwIfAborted();
    return result;
  }

  return {
    async limits(signal?: AbortSignal) {
      try {
        return await request("/limits", isLimits, signal);
      } catch (error) {
        if (error instanceof ApiRequestError && error.status === 404)
          return null;
        throw error;
      }
    },
    searchCompanies(
      { term, limit }: SecSchema["SecCompanyQuery"],
      signal?: AbortSignal,
    ) {
      return request(
        "/companies/search",
        (value) => isArchiveCompanies(value, limit),
        signal,
        { term, limit },
      );
    },
    resolveCompany(
      { term, limit }: SecSchema["SecCompanyQuery"],
      signal?: AbortSignal,
    ) {
      return request(
        "/companies/resolve",
        (value) => isResolution(value, limit),
        signal,
        { term, limit },
      );
    },
    async searchFilings(
      query: SecSchema["SecFilingQuery"],
      signal?: AbortSignal,
    ) {
      const {
        cik,
        forms,
        filed_from,
        filed_to,
        limit,
        after,
        continuation_cursor,
      } = query;
      if (after && continuation_cursor)
        throw new ApiProtocolError("Choose one SEC cursor.");
      const filters = {
        cik,
        forms: [...forms],
        filed_from,
        filed_to,
        limit,
        after: after && {
          ...reference(after),
          version: after.version,
          filter_fingerprint: after.filter_fingerprint,
        },
        continuation_cursor,
      };
      return request(
        "/filings/search",
        (value) => isFilingPage(value, filters),
        signal,
        filters,
      );
    },
    filingDocuments(
      filing: SecSchema["SecFilingReference"],
      signal?: AbortSignal,
    ) {
      const parent = reference(filing);
      return request(
        "/filings/documents",
        (value) => isDocuments(value, parent),
        signal,
        parent,
      );
    },
    async confirmImport(
      input: SecSchema["SecImportRequest"],
      signal?: AbortSignal,
    ) {
      return request("/imports", isAccepted, signal, manifest(input));
    },
    recentImports(signal?: AbortSignal) {
      return request("/imports", isRecent, signal);
    },
    async importStatus(id: string, signal?: AbortSignal) {
      return request(
        importPath(id),
        (value) => isImportStatus(value, id),
        signal,
      );
    },
    async retryImport(
      id: string,
      { positions }: SecSchema["SecImportRetry"],
      signal?: AbortSignal,
    ) {
      if (
        !Array.isArray(positions) ||
        !positions.length ||
        positions.length > 100 ||
        positions.some((p) => !Number.isInteger(p) || p < 0 || p >= 100) ||
        new Set(positions).size !== positions.length
      )
        throw new ApiProtocolError("Invalid SEC retry positions.");
      const result = await request(
        importPath(id) + "/retry",
        isAccepted,
        signal,
        { positions },
      );
      if (result.import_id !== id) throw new ApiProtocolError();
      return result;
    },
  };
}
