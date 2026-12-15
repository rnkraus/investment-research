import type { EvidenceSpanResult } from "@/lib/api/client";
import type { ResearchCitation } from "./research-session";

type Adjacency = NonNullable<EvidenceSpanResult["adjacency"]>;

interface LocatedCitation {
  readonly citation: ResearchCitation;
  readonly source: EvidenceSpanResult;
  readonly adjacency: Adjacency;
}

export interface CitationGroup {
  readonly first: ResearchCitation;
  readonly following: ResearchCitation[];
  displayOrder: number;
  text: string;
}

function separatorBetween(left: LocatedCitation, right: LocatedCitation) {
  if (left.adjacency.block_ordinal === right.adjacency.block_ordinal) {
    const gap = right.source.start_character - left.source.end_character;
    const whitespace = Array.from(left.adjacency.following_whitespace);
    return gap >= 0 && gap <= whitespace.length
      ? whitespace.slice(0, gap).join("")
      : undefined;
  }
  if (
    right.adjacency.block_ordinal === left.adjacency.block_ordinal + 1 &&
    left.adjacency.ends_block &&
    right.adjacency.starts_block
  ) {
    return " ";
  }
}

export function groupAdjacentCitations(
  citations: readonly ResearchCitation[],
): readonly CitationGroup[] {
  const groups: CitationGroup[] = [];
  const locations = new Map<string, LocatedCitation[]>();

  for (const citation of citations) {
    const source = citation.source;
    const adjacency = source?.adjacency;
    if (source === undefined || adjacency == null) {
      groups.push({
        first: citation,
        following: [],
        displayOrder: citation.displayOrder,
        text: source?.exact_text ?? "",
      });
      continue;
    }

    const key = JSON.stringify([
      citation.relationship,
      source.document_id,
      source.document_version_id,
      adjacency.processing_run_id,
      source.locator.kind,
      source.locator.kind === "PDF_PAGE" ? source.locator.page : null,
    ]);
    const entry = { citation, source, adjacency };
    const entries = locations.get(key);
    if (entries) {
      entries.push(entry);
    } else {
      locations.set(key, [entry]);
    }
  }

  for (const entries of locations.values()) {
    entries.sort(
      (left, right) =>
        left.adjacency.block_ordinal - right.adjacency.block_ordinal ||
        left.source.start_character - right.source.start_character,
    );
    let active: CitationGroup | undefined;
    let previous: LocatedCitation | undefined;
    for (const entry of entries) {
      const separator = previous && separatorBetween(previous, entry);
      if (active && separator !== undefined) {
        active.following.push(entry.citation);
        active.text += separator + entry.source.exact_text;
        active.displayOrder = Math.min(
          active.displayOrder,
          entry.citation.displayOrder,
        );
      } else {
        active = {
          first: entry.citation,
          following: [],
          displayOrder: entry.citation.displayOrder,
          text: entry.source.exact_text,
        };
        groups.push(active);
      }
      previous = entry;
    }
  }

  return groups.sort((left, right) => left.displayOrder - right.displayOrder);
}
