import type { DocumentCatalogEntry } from "@/lib/api/client";

import { PdfCostPreview } from "./pdf-cost-preview";

type Comparison = NonNullable<DocumentCatalogEntry["processing_versions"]>;
type Profile = Comparison["target"];
type Stage = Comparison["changed_stages"][number];

export const versionLabels = {
  CURRENT: "Up to date",
  OUTDATED: "Update available",
  REVIEW_REQUIRED: "Review required",
  NO_ACTIVE: "No active version",
} satisfies Record<Comparison["status"], string>;

const reasons = {
  protected_sec_review:
    "The active SEC text uses notice review. The target would remove that review.",
  unknown_embedding:
    "The active embedding configuration is unknown. Its model and dimensions cannot be confirmed.",
  inconsistent_layout:
    "The active chunks and their processing record disagree.",
} satisfies Record<NonNullable<Comparison["review_reason"]>, string>;

const stages = [
  ["parser", "Parser"],
  ["chunking", "Chunking"],
  ["embedding", "Embedding"],
  ["lexical_index", "Lexical index"],
  ["dense_index", "Dense index"],
] as const;

function settings(profile: Profile, stage: Stage) {
  switch (stage) {
    case "parser":
      return [profile.parser_version, profile.parser_config_version];
    case "chunking":
      return [profile.chunker_version, profile.chunking_config_version];
    case "embedding":
      return [
        profile.embedding_model
          ? `${profile.embedding_model} · ${profile.embedding_dimensions} dimensions`
          : "No model specified",
        profile.embedding_config_version,
      ];
    case "lexical_index":
      return [profile.lexical_config_version];
    case "dense_index":
      return [profile.dense_index_config_version];
  }
}

export function ProcessingVersions({
  comparison,
  pdfVersion,
}: {
  readonly pdfVersion?: string;
  readonly comparison: DocumentCatalogEntry["processing_versions"];
}) {
  if (comparison === undefined) return null;
  if (!comparison)
    return (
      <p className="text-muted">
        Refresh documents to see the latest processing versions.
      </p>
    );
  const { active, target, status, review_reason, changed_stages } = comparison;
  return (
    <details className="rounded-xl border border-line p-4 text-muted">
      <summary className="cursor-pointer font-semibold text-accent focus-visible:outline-2 focus-visible:outline-accent">
        Processing versions
        <span
          className={`ml-2 inline-block rounded-md bg-surface-raised px-2 py-1 text-xs ${status === "CURRENT" ? "text-success" : "text-ink"}`}
        >
          {versionLabels[status]}
        </span>
      </summary>
      <p className="mt-3 text-xs leading-5">
        {review_reason
          ? reasons[review_reason]
          : active
            ? "Compare the active output with the settings for new processing runs."
            : "No active output yet. Only the target settings are available."}
      </p>
      <dl className="mt-3 divide-y divide-line">
        {stages.map(([stage, label]) => {
          const changed = changed_stages.includes(stage);
          const current = active && settings(active, stage);
          const next = settings(target, stage);
          return (
            <div key={stage} className="py-3">
              <dt className="flex flex-wrap items-center gap-2 font-semibold text-ink">
                {label}
                {changed && (
                  <span className="text-xs text-accent">Changed</span>
                )}
              </dt>
              {(["Active", "Target"] as const).map((name) => {
                const values = name === "Active" ? current : next;
                return (
                  <dd
                    key={name}
                    className="mt-2 grid grid-cols-[4rem_1fr] gap-1 text-xs"
                  >
                    <span className="text-subtle">{name}</span>
                    <span className="min-w-0 font-mono wrap-anywhere">
                      {values
                        ? values.map((value, i) => (
                            <span
                              key={i}
                              className={`block ${changed && current?.[i] !== next[i] ? "text-accent" : ""}`}
                            >
                              {value}
                            </span>
                          ))
                        : "—"}
                    </span>
                  </dd>
                );
              })}
            </div>
          );
        })}
      </dl>
      {pdfVersion &&
        comparison.active_run_id &&
        comparison.active_state === "SEARCHABLE" &&
        !review_reason && (
          <PdfCostPreview
            key={`${pdfVersion}:${comparison.active_run_id}`}
            version={pdfVersion}
            run={comparison.active_run_id}
          />
        )}
      <p className="border-t border-line pt-3 text-xs">
        OCR and table extraction are not configured.
      </p>
    </details>
  );
}
