import type { DocumentCatalogEntry } from "@/lib/api/client";
import { archiveCopy } from "./copy.ts";

const eastern = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

function acceptanceTime(value: string) {
  const parts = Object.fromEntries(
    eastern
      .formatToParts(new Date(value))
      .map(({ type, value }) => [type, value]),
  );
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute} ET`;
}

function utcDay(value: string) {
  return new Date(value).toISOString().slice(0, 10);
}

export function documentDates(document: DocumentCatalogEntry) {
  const copy = archiveCopy.catalog;
  const sec = document.sec_dates;
  const published = {
    label: copy.published,
    value: document.published_at ? utcDay(document.published_at) : null,
  };
  const captured = {
    label: copy.captured,
    value: utcDay(document.captured_at),
  };
  const available = {
    label: copy.available,
    value: document.available_at ? utcDay(document.available_at) : null,
  };
  if (!sec && document.media_type !== "text/html") {
    return [published, captured, available];
  }

  // A filing date is a calendar day. Converting midnight to ET could move it back a day.
  return [
    { label: copy.filedWithSec, value: sec?.filing_date },
    {
      label: copy.acceptedBySec,
      value: sec?.acceptance_datetime
        ? acceptanceTime(sec.acceptance_datetime)
        : null,
    },
    captured,
    published,
    available,
  ].filter(({ value }) => value != null);
}
