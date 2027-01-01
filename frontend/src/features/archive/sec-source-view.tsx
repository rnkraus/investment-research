import { SecReader } from "./sec-reader";
import type { VerifiedSecSource } from "./sec-source";

function Passage({ block }: { block: VerifiedSecSource["before"] }) {
  if (!block) return null;
  return (
    <div className="text-muted">
      {block.kind === "TABLE" && (
        <span className="block text-xs text-subtle">Table cell</span>
      )}
      <p className="whitespace-pre-wrap">{block.text}</p>
    </div>
  );
}

function TableLabels({
  cell,
}: {
  cell: NonNullable<VerifiedSecSource["table_cell"]>;
}) {
  const labels = [
    ["Table", cell.title],
    ["Section", cell.section],
    ["Row", cell.row],
    ["Column", cell.columns.join(" · ")],
    ["Value", cell.value],
    ["Unit", cell.unit],
  ].filter((entry): entry is [string, string] => !!entry[1]);
  return (
    <section aria-label="Table labels" className="text-sm leading-6">
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        {labels.map(([name, text]) => (
          <div key={name} className="contents">
            <dt className="text-subtle">{name}</dt>
            <dd className="whitespace-pre-line text-ink">{text}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-2 text-xs text-subtle">
        Labels read from the layout of the original table.
      </p>
    </section>
  );
}

function PeriodLine({ line }: { line: string }) {
  return (
    <section aria-label="Period" className="text-sm leading-6">
      <p>
        <span className="mr-4 text-subtle">Period</span>
        <span className="text-ink">{line}</span>
      </p>
      <p className="mt-2 text-xs text-subtle">
        From the nearest line above this passage that names a period.
      </p>
    </section>
  );
}

export function SecSourceView({
  view,
  embedded,
}: {
  view: VerifiedSecSource;
  embedded: boolean;
}) {
  const { anchor, omitted_images: images, withheld_blocks: withheld } = view;
  const gap = (
    <p className="border-l-2 border-warning pl-3 text-xs text-warning">
      Text omitted here
    </p>
  );
  return (
    <article
      aria-label="SEC filing excerpt"
      className="mx-auto max-w-4xl overflow-hidden rounded-xl border border-line bg-canvas text-base leading-7 wrap-anywhere"
    >
      <header className="space-y-2 border-b border-line p-4">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="rounded bg-accent-tint px-2 py-1 font-semibold text-accent">
            SEC · {view.document_type}
          </span>
          <span
            className={
              view.is_current_version
                ? "text-subtle"
                : "font-medium text-warning"
            }
          >
            {view.is_current_version ? "Version" : "Historical version"}{" "}
            {view.version_number}
          </span>
        </div>
        {!embedded && (
          <h2 className="text-lg font-semibold text-ink">
            {view.citation.document_title}
          </h2>
        )}
        <p className="text-xs text-subtle">
          Accession <span className="font-mono">{view.accession_number}</span>
        </p>
        <SecReader
          version={view.citation.document_version_id}
          title={view.citation.document_title}
          view={view}
        />
      </header>
      <div className="space-y-4 p-4">
        {view.gap_before && gap}
        <Passage block={view.before} />
        <div className="border-l-2 border-accent pl-3 text-ink">
          <p className="mb-1 text-xs font-medium text-accent">
            {view.block.kind === "TABLE" ? "Cited table cell" : "Cited passage"}
          </p>
          <blockquote className="whitespace-pre-wrap">
            {anchor.before}
            <mark
              data-testid="source-highlight"
              className="rounded-sm bg-amber-300 px-0.5 text-slate-950"
            >
              {anchor.exact}
            </mark>
            {anchor.after}
          </blockquote>
        </div>
        {view.table_cell && <TableLabels cell={view.table_cell} />}
        {view.period_line && <PeriodLine line={view.period_line} />}
        {view.gap_after && gap}
        <Passage block={view.after} />
      </div>
      {(images > 0 || withheld > 0) && (
        <footer className="border-t border-line bg-warning-tint px-4 py-3 text-xs text-warning">
          Omitted from this document:{" "}
          {[
            images ? images + (images === 1 ? " image" : " images") : null,
            withheld
              ? withheld + (withheld === 1 ? " text block" : " text blocks")
              : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        </footer>
      )}
    </article>
  );
}
