import type { ReactNode } from "react";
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

export function WarningCard({
  reason,
  text,
  children,
}: {
  reason?: string;
  text: string;
  children: ReactNode;
}) {
  return (
    <aside
      className="rounded-xl border border-warning-line bg-warning-tint px-4 py-3 text-ink"
      aria-label="Unverified statement"
    >
      <h4 className="text-sm font-semibold text-warning">
        Unverified statement
      </h4>
      <p className="mt-1 text-sm leading-5 text-warning">{reason}</p>
      <p className="mt-3 whitespace-pre-wrap break-words leading-7">{text}</p>
      {children}
    </aside>
  );
}
