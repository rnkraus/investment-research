import type { components } from "./generated/sec-schema";
import {
  isRecord,
  isNonEmptyString,
  isNonNegativeInteger,
  isTimestamp,
  isProcessingState,
  isUuid,
} from "./response-guards.ts";

type Schema = components["schemas"];
type Resolution =
  | Schema["ResolvedIssuer"]
  | Schema["AmbiguousIssuer"]
  | Schema["UnknownIssuer"];
const forms = new Set(["10-K", "10-Q", "8-K", "20-F", "6-K"]);

function positive(value: unknown): value is number {
  return (
    isNonNegativeInteger(value) && Number.isSafeInteger(value) && value > 0
  );
}

export function isLimits(value: unknown): value is Schema["SecImportLimits"] {
  if (
    !isRecord(value) ||
    !positive(value.max_items) ||
    value.max_items > 100 ||
    !positive(value.max_manifest_bytes) ||
    value.max_manifest_bytes > 131072 ||
    !Array.isArray(value.enabled_formats)
  )
    return false;
  const {
    availability,
    enabled_formats: formats,
    html_max_bytes: html,
  } = value;
  if (availability === "browse_only" || availability === "worker_unavailable")
    return formats.length === 0 && html == null;
  if (availability !== "ready" || formats[0] !== "pdf") return false;
  return html == null
    ? formats.length === 1
    : positive(html) &&
        html <= 4194304 &&
        formats.length === 2 &&
        formats[1] === "html";
}

function cik(value: unknown) {
  return (
    typeof value === "string" &&
    /^\d{10}$/.test(value) &&
    value !== "0000000000"
  );
}

function date(value: unknown): value is string {
  return (
    typeof value === "string" &&
    /^\d{4}-\d\d-\d\d$/.test(value) &&
    Number.isFinite(Date.parse(value)) &&
    new Date(value).toISOString().startsWith(value)
  );
}

function company(value: unknown): value is Schema["SecCompany"] {
  return (
    isRecord(value) &&
    cik(value.cik) &&
    isNonEmptyString(value.name) &&
    Array.isArray(value.listings) &&
    value.listings.length > 0 &&
    value.listings.every(
      (item) =>
        isRecord(item) &&
        isNonEmptyString(item.ticker) &&
        (item.exchange === null || isNonEmptyString(item.exchange)),
    )
  );
}

export function isCompanyPage(
  value: unknown,
  limit: number,
): value is Schema["SecCompanyPage"] {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.length <= limit &&
    isNonNegativeInteger(value.total) &&
    value.total >= value.items.length &&
    value.items.every(company) &&
    new Set(value.items.map((item) => item.cik)).size === value.items.length
  );
}

export function isGroupChoice(
  value: unknown,
): value is Schema["SecGroupChoice"] {
  return (
    isRecord(value) &&
    cik(value.cik) &&
    (value.company_id === null || isUuid(value.company_id)) &&
    isNonEmptyString(value.name) &&
    value.name.length <= 200 &&
    (value.ticker === null ||
      (typeof value.ticker === "string" &&
        /^[A-Z0-9][A-Z0-9.-]{0,19}$/.test(value.ticker)))
  );
}

export function isArchiveCompanies(
  value: unknown,
  limit: number,
): value is Schema["SecArchiveCompanies"] {
  return (
    isCompanyPage(value, limit) &&
    value.items.every((item) => {
      if (!("suggestions" in item) || !("saved_group" in item)) return false;
      const valid = (g: unknown) =>
        isGroupChoice(g) && g.company_id !== null && g.cik === item.cik;
      return (
        Array.isArray(item.suggestions) &&
        item.suggestions.every(valid) &&
        (item.saved_group === null ||
          (valid(item.saved_group) && !item.suggestions.length))
      );
    })
  );
}

export function isResolution(
  value: unknown,
  limit: number,
): value is Resolution {
  return (
    isRecord(value) &&
    (value.status === "NOT_FOUND" ||
      (value.status === "RESOLVED" && company(value.company)) ||
      (value.status === "AMBIGUOUS" &&
        isCompanyPage(value.candidates, limit) &&
        value.candidates.total > 1))
  );
}

function reference(value: Record<string, unknown>) {
  return (
    cik(value.cik) &&
    typeof value.accession_number === "string" &&
    /^\d{10}-\d{2}-\d{6}$/.test(value.accession_number) &&
    date(value.filing_date)
  );
}

function filename(value: unknown) {
  return (
    typeof value === "string" &&
    value.length <= 255 &&
    /^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$/.test(value)
  );
}

function documentType(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length <= 64 &&
    (forms.has(value) ||
      /^EX-\d+([.-][A-Za-z0-9]+)*(\.?(\([A-Za-z0-9]+\))+)?$/.test(value))
  );
}

function filing(value: unknown): value is Schema["SecFilingView"] {
  return (
    isRecord(value) &&
    reference(value) &&
    isNonEmptyString(value.form) &&
    forms.has(value.form) &&
    (value.report_date == null || date(value.report_date)) &&
    (value.acceptance_datetime == null ||
      isTimestamp(value.acceptance_datetime)) &&
    (value.primary_document_description == null ||
      isNonEmptyString(value.primary_document_description)) &&
    (value.primary_document === null || filename(value.primary_document)) &&
    value.is_selectable_for_discovery === (value.primary_document !== null)
  );
}

export function isFilingPage(
  value: unknown,
  query: Schema["SecFilingQuery"],
): value is Schema["SecFilingPageView"] {
  if (
    !isRecord(value) ||
    !Array.isArray(value.items) ||
    value.items.length > query.limit ||
    !value.items.every(filing)
  )
    return false;
  const {
    items,
    next_cursor: next,
    continuation_cursor: token,
    incomplete_reason: reason,
  } = value;
  let previous: Schema["SecFilingReference"] | null | undefined = query.after;
  for (const item of items) {
    if (
      item.cik !== query.cik ||
      (query.forms.length && !query.forms.includes(item.form)) ||
      (query.filed_from && item.filing_date < query.filed_from) ||
      (query.filed_to && item.filing_date > query.filed_to) ||
      (previous &&
        (item.filing_date > previous.filing_date ||
          (item.filing_date === previous.filing_date &&
            item.accession_number >= previous.accession_number)))
    )
      return false;
    previous = item;
  }
  if (value.status === "incomplete") {
    return (
      next == null &&
      (reason === "request_budget" || reason === "time_budget") &&
      typeof token === "string" &&
      /^[0-7][a-f0-9]{64}$/.test(token)
    );
  }
  if (reason != null || token != null) return false;
  if (value.status === "complete") return next == null;
  const last = items.at(-1);
  return (
    value.status === "more_available" &&
    !!last &&
    isRecord(next) &&
    next.version === "sec-filings-v1" &&
    next.cik === query.cik &&
    next.accession_number === last.accession_number &&
    next.filing_date === last.filing_date &&
    typeof next.filter_fingerprint === "string" &&
    /^[a-f0-9]{64}$/.test(next.filter_fingerprint) &&
    (!query.after || query.after.filter_fingerprint === next.filter_fingerprint)
  );
}

export function isSelection(
  value: unknown,
): value is Schema["SecDocumentSelection"] {
  return (
    isRecord(value) &&
    reference(value) &&
    positive(value.sequence) &&
    filename(value.filename) &&
    documentType(value.document_type)
  );
}

export function isDocuments(
  value: unknown,
  parent: Schema["SecFilingReference"],
): value is readonly Schema["SecDocumentView"][] {
  return (
    Array.isArray(value) &&
    value.every(
      (item) =>
        isRecord(item) &&
        item.cik === parent.cik &&
        item.accession_number === parent.accession_number &&
        cik(item.archive_cik) &&
        positive(item.sequence) &&
        filename(item.filename) &&
        documentType(item.document_type) &&
        item.primary === forms.has(item.document_type) &&
        typeof item.importable === "boolean" &&
        (item.archive_status === null ||
          item.archive_status === "ARCHIVED" ||
          item.archive_status === "PROCESSING_FAILED") &&
        (item.description == null || isNonEmptyString(item.description)) &&
        (item.size_bytes == null || isNonNegativeInteger(item.size_bytes)),
    ) &&
    new Set(value.map((item) => item.sequence)).size === value.length
  );
}

export function isAccepted(
  value: unknown,
): value is Schema["SecImportAccepted"] {
  return isRecord(value) && isUuid(value.import_id);
}

function label(value: unknown) {
  return (
    value === null ||
    (isRecord(value) &&
      reference(value) &&
      documentType(value.document_type) &&
      typeof value.sequence === "string" &&
      /^[1-9]\d{0,18}$/.test(value.sequence))
  );
}

export const countKeys = Object.freeze({
  PENDING: "pending",
  RUNNING: "running",
  RETRY_WAIT: "retry_wait",
  CAPTURED: "captured",
  ALREADY_PRESENT: "already_present",
  FAILED: "failed",
} as const satisfies Record<
  Schema["SecImportItemStatus"],
  keyof Schema["SecImportProgress"]
>);

function progress(
  counts: unknown,
  status: unknown,
): counts is Schema["SecImportProgress"] {
  if (!isRecord(counts)) return false;
  let total = 0;
  for (const key of Object.values(countKeys)) {
    const count = counts[key];
    if (!isNonNegativeInteger(count)) return false;
    total += count;
  }
  if (total < 1 || total > 100) return false;
  if (counts.pending === total) return status === "PENDING";
  if (counts.running || counts.pending) return status === "RUNNING";
  if (counts.retry_wait) return status === "RETRY_WAIT";
  if (counts.failed === total) return status === "FAILED";
  return status === (counts.failed ? "PARTIAL" : "COMPLETED");
}

export function isRecent(
  value: unknown,
): value is readonly Schema["SecImportSummary"][] {
  return (
    Array.isArray(value) &&
    value.length <= 20 &&
    value.every(
      (item) =>
        isRecord(item) &&
        isUuid(item.import_id) &&
        isTimestamp(item.created_at) &&
        label(item.label) &&
        progress(item.counts, item.status),
    ) &&
    new Set(value.map((item) => item.import_id)).size === value.length
  );
}

const deferred = new Set([
  "SOURCE_BUSY",
  "RATE_LIMITED",
  "DEPENDENCY_UNAVAILABLE",
  "DOWNLOAD_TIMEOUT",
  "METADATA_BUDGET",
]);
const failures = new Set([
  ...deferred,
  "SELECTION_INVALID",
  "UNSUPPORTED_FORMAT",
  "INVALID_ORIGINAL",
  "SIZE_LIMIT",
  "IMPORT_BUDGET",
  "SOURCE_CONFLICT",
  "SOURCE_UNAVAILABLE",
  "ACCESS_DENIED",
  "ATTEMPTS_EXHAUSTED",
]);

function statusItem(item: unknown): item is Schema["SecImportStatusItem"] {
  if (
    !isRecord(item) ||
    !isNonNegativeInteger(item.position) ||
    item.position >= 100 ||
    !isNonNegativeInteger(item.attempts) ||
    !isNonNegativeInteger(item.manual_recoveries) ||
    item.manual_recoveries > 1 ||
    item.attempts > 3 + item.manual_recoveries ||
    !label(item.label) ||
    (item.error === "SOURCE_UNAVAILABLE" && item.label !== null) ||
    typeof item.can_retry !== "boolean" ||
    typeof item.status !== "string" ||
    !Object.hasOwn(countKeys, item.status)
  )
    return false;
  if (
    item.can_retry &&
    (item.status !== "FAILED" ||
      item.error !== "ATTEMPTS_EXHAUSTED" ||
      item.manual_recoveries !== 0)
  )
    return false;
  const captured =
    item.status === "CAPTURED" || item.status === "ALREADY_PRESENT";
  if (
    captured
      ? !isUuid(item.document_id) ||
        !isUuid(item.document_version_id) ||
        (item.processing_state !== null &&
          !isProcessingState(item.processing_state))
      : item.document_id != null ||
        item.document_version_id != null ||
        item.processing_state !== null
  )
    return false;
  if (item.status === "RETRY_WAIT")
    return (
      isTimestamp(item.retry_at) &&
      isNonEmptyString(item.error) &&
      deferred.has(item.error)
    );
  return (
    item.retry_at === null &&
    (item.status === "FAILED"
      ? isNonEmptyString(item.error) && failures.has(item.error)
      : item.error == null)
  );
}

export function isImportStatus(
  value: unknown,
  id: string,
): value is Schema["SecImportStatusView"] {
  if (
    !isRecord(value) ||
    value.import_id !== id ||
    !progress(value.counts, value.status) ||
    !Array.isArray(value.items) ||
    value.items.length > 100
  )
    return false;
  const remaining = { ...value.counts };
  let previous = -1;
  for (const item of value.items) {
    if (!statusItem(item) || item.position <= previous) return false;
    previous = item.position;
    remaining[countKeys[item.status]]--;
  }
  return Object.values(countKeys).every((key) => remaining[key] === 0);
}

export function isUpgradePreview(
  value: unknown,
  version: string,
): value is Schema["HtmlUpgradePreview"] {
  if (
    !isRecord(value) ||
    value.document_version_id !== version ||
    !isUuid(value.active_run_id) ||
    !(
      value.pending_run_id === null ||
      (isUuid(value.pending_run_id) &&
        value.pending_run_id !== value.active_run_id)
    ) ||
    !isNonEmptyString(value.current_parser) ||
    !isNonEmptyString(value.target_parser) ||
    (value.layout_change !== undefined &&
      typeof value.layout_change !== "boolean") ||
    value.upgrade_available !==
      (value.current_parser !== value.target_parser ||
        value.layout_change === true) ||
    value.preview_cost_micro_usd !== 0 ||
    !positive(value.original_bytes) ||
    !positive(value.published_blocks) ||
    !isNonNegativeInteger(value.withheld_blocks) ||
    !isNonNegativeInteger(value.monthly_limit_micro_usd) ||
    !isNonNegativeInteger(value.remaining_micro_usd) ||
    !Number.isSafeInteger(value.monthly_limit_micro_usd) ||
    value.remaining_micro_usd > value.monthly_limit_micro_usd
  )
    return false;
  return (
    value.can_submit ===
    (value.upgrade_available &&
      value.pending_run_id === null &&
      value.remaining_micro_usd > 0)
  );
}
