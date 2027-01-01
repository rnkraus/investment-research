import type { CompanySummary, DocumentCatalogEntry } from "@/lib/api/client";

import { archiveCopy } from "./copy.ts";
import { formatSourceAttribution } from "./source-attribution.ts";

export const OTHER_DOCUMENT_GROUP = "other";

function companyName(name: string) {
  const clean = name.trim().replace(/\s+/gu, " ");
  return (
    clean.replace(
      /(?:[,\s]+(?:incorporated|inc|corp(?:oration)?|limited|ltd|p\.?l\.?c|l\.?l\.?c|n\.?v|s\.?a|ag|se|gmbh)\.?)+$/iu,
      "",
    ) || clean
  );
}

// Resolve ticker-only labels for display. Never merge two named issuers by ticker.
function companyLabels(catalog: readonly DocumentCatalogEntry[]) {
  const named = new Map<string, CompanySummary | null>();
  for (const document of catalog) {
    for (const company of document.companies ?? []) {
      const ticker = company.ticker?.toUpperCase();
      if (!ticker || companyName(company.name).toUpperCase() === ticker)
        continue;
      const previous = named.get(ticker);
      named.set(
        ticker,
        previous === undefined || previous?.company_id === company.company_id
          ? company
          : null,
      );
    }
  }
  return (company: CompanySummary) => {
    const short = companyName(company.name);
    const symbol = company.ticker?.toUpperCase();
    const alias = symbol
      ? short.toUpperCase() === symbol
      : short === short.toUpperCase();
    const issuer = (alias && named.get(short.toUpperCase())) || company;
    const ticker = issuer.ticker?.toUpperCase() || null;
    // Keep alias matching independent of how the legal suffix is displayed.
    const base = companyName(issuer.name);
    const suffix =
      issuer.name.trim().match(/,?\s+(?:limited|ltd)\.?$/iu)?.[0] ?? "";
    const formatted =
      base.toUpperCase() === ticker
        ? ticker
        : base
            .toLowerCase()
            .replace(/(^|[\s-])\p{L}/gu, (part) => part.toUpperCase());
    const name = formatted + suffix;
    const key = "company:" + issuer.company_id;
    return {
      key,
      name,
      label: ticker && name !== ticker ? name + " (" + ticker + ")" : name,
      ticker,
    };
  };
}

export function groupCatalogDocuments(
  documents: readonly DocumentCatalogEntry[],
  activeCompanies: readonly CompanySummary[] = [],
  catalog: readonly DocumentCatalogEntry[] = documents,
) {
  const describe = companyLabels(catalog);
  const activeIds = new Set(
    activeCompanies.map((company) => company.company_id),
  );
  const groups = new Map<
    string,
    {
      key: string;
      name: string;
      label: string;
      ticker: string | null;
      companyIds: Set<string>;
      companies: CompanySummary[];
      documents: DocumentCatalogEntry[];
    }
  >();

  function append(
    key: string,
    label: string,
    document: DocumentCatalogEntry,
    ticker: string | null = null,
    company?: CompanySummary,
    name = label,
  ) {
    const group = groups.get(key);
    if (group === undefined) {
      groups.set(key, {
        key,
        name,
        label,
        ticker,
        companyIds: new Set(company ? [company.company_id] : []),
        companies: company ? [company] : [],
        documents: [document],
      });
    } else {
      if (company && !group.companyIds.has(company.company_id)) {
        group.companyIds.add(company.company_id);
        group.companies.push(company);
      }
      if (group.documents.at(-1)?.document_id !== document.document_id)
        group.documents.push(document);
      if (
        key.startsWith("username:") &&
        group.label.startsWith("@") &&
        document.author_name
      ) {
        group.name = name;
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
        const { key, name, label, ticker } = describe(company);
        append(key, label, document, ticker, company, name);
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
