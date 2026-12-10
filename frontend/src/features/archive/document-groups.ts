import type { DocumentCatalogEntry } from "@/lib/api/client";

import { archiveCopy } from "./copy";
import { formatSourceAttribution } from "./source-attribution";

export const OTHER_DOCUMENT_GROUP = "other";

export function groupCatalogDocuments(
  documents: readonly DocumentCatalogEntry[],
) {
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
      for (const company of companies) {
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
