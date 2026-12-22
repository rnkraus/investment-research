import { ApiRequestError, type SecSchema } from "../../lib/api/client.ts";

export type Company = SecSchema["SecArchiveIssuer"];
export type Filing = SecSchema["SecFilingView"];
export type Page = SecSchema["SecFilingPageView"];
export type Filters = Pick<
  SecSchema["SecFilingQuery"],
  "forms" | "filed_from" | "filed_to"
>;
export const defaultFilters: Filters = { forms: [] };
export const formTypes = [
  "10-K",
  "10-Q",
  "8-K",
  "20-F",
  "6-K",
] as const satisfies readonly Filing["form"][];

export function filingQuery(
  cik: string,
  filters: Filters,
  previous?: Page,
): SecSchema["SecFilingQuery"] {
  const base = { cik, limit: 25, ...filters };
  if (!previous) return base;
  if (previous.status === "more_available" && previous.next_cursor)
    return { ...base, after: previous.next_cursor };
  if (previous.status === "incomplete" && previous.continuation_cursor)
    return { ...base, continuation_cursor: previous.continuation_cursor };
  throw new Error("No further filing page");
}

// A history checkpoint may return an empty prefix. It still has to advance,
// and its first subsequent filing must follow the last already displayed row.
export function appendPage(
  previous: Page | undefined,
  page: Page,
): Page | null {
  if (!previous) return page;
  if (
    previous.continuation_cursor &&
    page.continuation_cursor === previous.continuation_cursor
  )
    return null;
  const last = previous.items.at(-1);
  const first = page.items[0];
  if (
    first &&
    last &&
    (last.cik !== first.cik ||
      last.filing_date < first.filing_date ||
      (last.filing_date === first.filing_date &&
        last.accession_number <= first.accession_number))
  )
    return null;
  const items = [...previous.items, ...page.items];
  if (new Set(items.map((item) => item.accession_number)).size !== items.length)
    return null;
  return { ...page, items };
}

export function searchError(error: unknown) {
  if (error instanceof ApiRequestError) {
    if (error.status === 409) return "expired";
    if (error.status === 429) return "throttled";
    if (error.status === 422) return "invalid";
  }
  return "failed";
}
