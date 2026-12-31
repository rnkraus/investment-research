import { useId, useState, type ReactNode } from "react";
import type {
  DocumentCatalogEntry,
  ResearchRejectionDiagnostic,
  RetrievalContextSource,
} from "@/lib/api/client";

import { archiveCopy } from "./copy";

interface RejectionDiagnosticProps {
  readonly diagnostic: ResearchRejectionDiagnostic;
  readonly sources: readonly RetrievalContextSource[];
  readonly documents?: readonly DocumentCatalogEntry[];
}

export function RejectionDiagnostic({
  diagnostic,
  sources,
  documents = [],
}: RejectionDiagnosticProps) {
  const copy = archiveCopy.rejectionDiagnostic;
  return (
    <details
      open
      className="mt-4 rounded-xl border border-warning-line bg-warning-tint p-4 text-ink"
    >
      <summary className="cursor-pointer font-semibold">{copy.heading}</summary>
      <p className="mt-3 text-sm leading-6">{copy.warning}</p>
      <p className="mt-2 text-xs">
        {copy.answerModel}: {diagnostic.answer_model} · {copy.supportModel}:{" "}
        {diagnostic.support_model}
      </p>
      {diagnostic.statements.length === 0 ? (
        <p className="mt-3 text-sm">{copy.empty}</p>
      ) : null}
      <ol className="mt-4 space-y-5">
        {diagnostic.statements.map((statement) => (
          <li
            key={statement.ordinal}
            className="rounded-lg border border-warning-line bg-surface p-4"
          >
            <h4 className="text-sm font-semibold">
              {copy.statement} {statement.ordinal + 1}
            </h4>
            <p className="mt-2 whitespace-pre-wrap break-words text-sm leading-6">
              {statement.text}
            </p>
            {diagnostic.findings
              .filter(
                (finding) =>
                  finding.statement_ordinal === statement.ordinal &&
                  finding.support_reason != null,
              )
              .map((finding) => (
                <div key={finding.rule} className="mt-3 text-sm leading-6">
                  <p className="font-semibold">{copy.supportReason}</p>
                  <p className="whitespace-pre-wrap break-words">
                    {finding.support_reason}
                  </p>
                </div>
              ))}
            <ReviewedPassages
              statement={statement}
              sources={sources}
              documents={documents}
            />
          </li>
        ))}
      </ol>
      <h4 className="mt-4 text-sm font-semibold">{copy.rules}</h4>
      <ul className="mt-2 space-y-2 text-sm">
        {diagnostic.findings.map((finding, index) => (
          <li key={index}>
            <span className="font-mono text-xs">{finding.rule}</span>
            {finding.statement_ordinal !== null
              ? ` · ${copy.statement} ${finding.statement_ordinal + 1}`
              : ""}
            : {finding.reason}
          </li>
        ))}
      </ul>
    </details>
  );
}

type Statement = ResearchRejectionDiagnostic["statements"][number];

function ReviewedPassages({
  statement,
  sources,
  documents = [],
}: Omit<RejectionDiagnosticProps, "diagnostic"> & { statement: Statement }) {
  const copy = archiveCopy.rejectionDiagnostic;
  return (
    <>
      {statement.evidence.length === 0 ? (
        <p className="mt-3 text-sm">{copy.missingEvidence}</p>
      ) : null}
      {statement.evidence.map((range, index) => {
        const source = sources.find(
          (item) =>
            item.retrieval_candidate_id === range.retrieval_candidate_id,
        );
        if (source === undefined) return null;
        const title =
          documents.find((item) => item.document_id === source.document_id)
            ?.title ?? source.document_id;
        const quote = Array.from(source.text)
          .slice(range.start_character, range.end_character)
          .join("");
        return (
          <WarningQuote
            key={index}
            index={index}
            title={title}
            page={source.page_number}
            text={quote}
          />
        );
      })}
    </>
  );
}

export function StatementWarning({
  statement,
  diagnostic,
  sources,
  documents,
}: RejectionDiagnosticProps & { statement: Statement }) {
  const finding = diagnostic.findings.find(
    (f) =>
      f.rule === "STATEMENT_SUPPORT" &&
      f.statement_ordinal === statement.ordinal,
  );
  return (
    <WarningCard
      reason={finding?.support_reason ?? finding?.reason}
      text={statement.text}
    >
      <ReviewedPassages
        statement={statement}
        sources={sources}
        documents={documents}
      />
    </WarningCard>
  );
}

export function WarningQuote({
  index,
  title,
  page,
  text,
}: {
  index: number;
  title: string;
  page?: number | null;
  text: string;
}) {
  const copy = archiveCopy.rejectionDiagnostic;
  return (
    <div className="mt-3">
      <p className="text-xs font-semibold">
        {copy.evidence} {index + 1}: {title}
        {page != null ? ` · ${copy.page} ${page}` : ""}
      </p>
      <blockquote className="mt-2 whitespace-pre-wrap break-words border-l-2 border-warning pl-3 text-sm leading-6">
        {text}
      </blockquote>
    </div>
  );
}

/** Mark the claim itself and keep the reason and the reviewed passages one click away. */
export function WarningCard({
  reason,
  text,
  children,
}: {
  reason?: string;
  text: string;
  children: ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
  return (
    <div role="group" aria-label="Unverified statement">
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={detailsId}
        onClick={() => setExpanded(!expanded)}
        className="inline-flex items-center gap-1.5 rounded-lg py-1 text-xs font-medium text-warning hover:underline focus-visible:outline-2 focus-visible:outline-accent"
      >
        <svg
          aria-hidden="true"
          width="14"
          height="14"
          viewBox="0 0 16 16"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <path d="M8 2 14.5 13.5h-13z" />
          <path d="M8 6.5v3M8 11.5v.01" />
        </svg>
        Unverified statement
        <svg
          className={expanded ? "rotate-180" : ""}
          aria-hidden="true"
          width="14"
          height="14"
          viewBox="0 0 16 16"
        >
          <path
            d="m4 6 4 4 4-4"
            stroke="currentColor"
            fill="none"
            strokeWidth="1.5"
          />
        </svg>
      </button>
      <p className="whitespace-pre-wrap break-words text-base leading-7 text-ink">
        {text}
      </p>
      <div
        id={detailsId}
        hidden={!expanded}
        className="mt-1 border-l-2 border-warning-line pl-3 text-sm leading-6"
      >
        <p className="whitespace-pre-wrap break-words text-warning">{reason}</p>
        {children}
      </div>
    </div>
  );
}
