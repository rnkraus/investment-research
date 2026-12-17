import type {
  ArchiveFilters,
  SourceAttributionChoice,
} from "../../lib/api/client.ts";

export const FILTER_LIMIT = 20;

export function selectionFilters(
  ids: readonly string[],
  attributions: readonly SourceAttributionChoice[],
): ArchiveFilters {
  const values = (kind: SourceAttributionChoice["kind"]) =>
    attributions
      .filter((item) => item.kind === kind)
      .map((item) => item.value)
      .sort();
  const authors = values("author");
  const handles = values("handle");
  return {
    ...(ids.length > 1
      ? { company_ids: [...ids].sort() }
      : { company_id: ids[0] }),
    ...(attributions.length > 1
      ? {
          source_authors: authors.length ? authors : undefined,
          source_handles: handles.length ? handles : undefined,
        }
      : {
          source_attribution: attributions[0]?.value,
          source_attribution_kind: attributions[0]?.kind,
        }),
  };
}

export function restoredAttributions(
  filters: ArchiveFilters,
): SourceAttributionChoice[] {
  if (filters.source_attribution && filters.source_attribution_kind) {
    return [
      {
        kind: filters.source_attribution_kind,
        value: filters.source_attribution,
      },
    ];
  }
  return [
    ...(filters.source_authors ?? []).map((value) => ({
      kind: "author" as const,
      value,
    })),
    ...(filters.source_handles ?? []).map((value) => ({
      kind: "handle" as const,
      value,
    })),
  ];
}
