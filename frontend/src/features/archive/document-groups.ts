import type { CompanySummary, DocumentCatalogEntry } from "@/lib/api/client";

import { archiveCopy } from "./copy.ts";
import { formatSourceAttribution } from "./source-attribution.ts";

export const OTHER_DOCUMENT_GROUP = "other";

export function groupCatalogDocuments(
  documents: readonly DocumentCatalogEntry[],
  activeCompanies: readonly CompanySummary[] = [],
) {
  const activeIds = new Set(
    activeCompanies.map((company) => company.company_id),
  );
  const groups = new Map<
    string,
    { key: string; label: string; documents: DocumentCatalogEntry[] }
  >();

  function append(key: string, label: string, document: DocumentCatalogEntry) {
    const group = groups.get(key);
    if (group === undefined) {
      groups.set(key, { key, label, documents: [document] });
    } else {
      group.documents.push(document);
      if (
        key.startsWith("username:") &&
        group.label.startsWith("@") &&
        document.author_name
      ) {
        group.label = label;
      }
    }
  }

  for (const document of documents) {
    const companies = document.companies ?? [];
    if (companies.length > 0) {
      // A shared document must not recreate a deselected company group.
      const matching = companies.filter((company) =>
        activeIds.has(company.company_id),
      );
      for (const company of matching.length ? matching : companies) {
        const label = company.ticker
          ? `${company.name} (${company.ticker})`
          : company.name;
        append(`company:${company.company_id}`, label, document);
      }
    } else {
      const label = formatSourceAttribution(document);
      const key = document.username
        ? `username:${document.username.replace(/^@/, "").toLowerCase()}`
        : document.author_name
          ? `author:${document.author_name.toLowerCase()}`
          : OTHER_DOCUMENT_GROUP;
      append(key, label ?? archiveCopy.catalog.otherSources, document);
    }
  }

  const other = groups.get(OTHER_DOCUMENT_GROUP);
  groups.delete(OTHER_DOCUMENT_GROUP);
  const named = [...groups.values()].sort((first, second) =>
    first.label.localeCompare(second.label, "en", { sensitivity: "base" }),
  );
  return other === undefined ? named : [...named, other];
}
