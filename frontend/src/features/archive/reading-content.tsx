import type { ReadingTable } from "./reading-table";
import {
  intersectRange,
  type ReadingItem,
  type TextRange,
  type Unit,
} from "./reading-text";

type Selection = (unit: Unit) => TextRange | undefined;

export function Gap({ size }: { size: number }) {
  return (
    <p className="mx-auto my-3 max-w-[42rem] rounded-lg border-l-2 border-warning bg-warning-tint px-3 py-2 text-xs text-warning">
      {size} text {size === 1 ? "block" : "blocks"} omitted here
    </p>
  );
}

function Passage({
  text,
  start = 0,
  end = text.length,
  match,
}: {
  text: string;
  start?: number;
  end?: number;
  match?: TextRange;
}) {
  const part = intersectRange({ start, end }, match);
  if (!part) return text.slice(start, end);
  return (
    <>
      {text.slice(start, part.start)}
      <mark className="rounded-sm bg-amber-300 text-slate-950">
        {text.slice(part.start, part.end)}
      </mark>
      {text.slice(part.end, end)}
    </>
  );
}

const prose = {
  heading: "mt-7 mb-2 text-lg font-semibold tracking-tight text-ink first:mt-0",
  compact: "my-0.5",
  paragraph: "my-3",
  page: "my-5 text-center text-xs tabular-nums text-subtle",
  item: "my-2 list-item list-inside list-disc",
  slide: "border-t border-line pt-6 mb-6 first:border-none first:pt-0",
};
const partStyle = {
  plain: "block not-first:mt-3",
  bullet: "block pl-5 -indent-4 not-first:mt-1",
  nested: "block pl-10 -indent-4",
};

function Prose({
  item,
  selection,
}: {
  item: Extract<ReadingItem, { kind: "text" }>;
  selection: Selection;
}) {
  const { unit, style, parts } = item;
  const Tag = style === "heading" ? "h3" : "p";
  const match = selection(unit);
  return (
    <>
      {unit.gap > 0 && <Gap size={unit.gap} />}
      <Tag
        data-reader-unit={unit.block.ordinal}
        className={prose[style] + " mx-auto max-w-[42rem] whitespace-pre-wrap"}
      >
        {parts.map((part) => (
          <span
            key={part.start}
            className={
              style === "item" && parts.length === 1
                ? undefined
                : partStyle[part.style]
            }
          >
            <Passage
              text={unit.text}
              start={part.start}
              end={part.end}
              match={match}
            />
          </span>
        ))}
      </Tag>
    </>
  );
}

function Cell({ unit, selection }: { unit: Unit; selection: Selection }) {
  const [table, row, cell] = unit.block.cell!;
  return (
    <span
      data-reader-unit={unit.block.ordinal}
      title={`Table ${table} · Row ${row} · Cell ${cell}`}
    >
      <Passage text={unit.text} match={selection(unit)} />
    </span>
  );
}

function LooseCells({
  cells,
  selection,
  grid,
}: {
  cells: Unit[];
  selection: Selection;
  grid: boolean;
}) {
  return (
    <div
      className={
        "flex flex-wrap items-baseline gap-y-1 whitespace-pre-wrap " +
        (grid ? "divide-x divide-line-strong" : "gap-x-3")
      }
    >
      {cells.map((unit) => (
        <div
          key={unit.block.ordinal}
          className={grid ? "px-3 first:pl-0" : undefined}
        >
          {unit.gap > 0 && <Gap size={unit.gap} />}
          <Cell unit={unit} selection={selection} />
        </div>
      ))}
    </div>
  );
}

function Table({
  table,
  selection,
}: {
  table: ReadingTable;
  selection: Selection;
}) {
  const { number, columns, rows } = table;
  if (!columns)
    return (
      <div className="mx-auto my-3 max-w-[42rem] space-y-1">
        {rows.map((row) => (
          <LooseCells
            key={row.cells[0].block.ordinal}
            cells={row.cells}
            selection={selection}
            grid={false}
          />
        ))}
      </div>
    );

  return (
    <div
      role="region"
      aria-label={`Table ${number}`}
      tabIndex={0}
      className="mx-auto my-4 w-fit max-w-full min-w-[min(100%,42rem)] overflow-x-auto rounded-xl border border-line focus-visible:outline-2 focus-visible:outline-accent"
    >
      <table
        aria-label={`Table ${number}`}
        className="w-full border-collapse text-sm leading-5 tabular-nums"
      >
        <tbody className="divide-y divide-line">
          {rows.map((row) => {
            const key = row.cells[0].block.ordinal;
            if (row.placement === "wide")
              return (
                <tr key={key}>
                  <td
                    colSpan={columns + 1}
                    className="bg-surface px-4 py-2.5 text-muted"
                  >
                    <LooseCells cells={row.cells} selection={selection} grid />
                  </td>
                </tr>
              );
            const heading = row.placement === "heading";
            const Tag = heading ? "th" : "td";
            const scope = heading ? "col" : undefined;
            return (
              <tr
                key={key}
                className={
                  heading
                    ? "bg-surface-raised text-ink"
                    : "even:bg-surface/50 hover:bg-surface-raised/60"
                }
              >
                <Tag
                  scope={scope}
                  className="min-w-40 max-w-sm px-4 py-2.5 text-left whitespace-pre-wrap text-ink"
                >
                  {row.label && <Cell unit={row.label} selection={selection} />}
                </Tag>
                {row.values.map((group) => (
                  <Tag
                    key={group[0].block.ordinal}
                    scope={scope}
                    className="min-w-24 max-w-64 px-4 py-2.5 text-right whitespace-pre-wrap"
                  >
                    {group.map((unit) => (
                      <Cell
                        key={unit.block.ordinal}
                        unit={unit}
                        selection={selection}
                      />
                    ))}
                  </Tag>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function ReadingContent({
  items,
  selection,
}: {
  items: ReadingItem[];
  selection: Selection;
}) {
  return items.map((item, i) => {
    if (item.kind === "gap") return <Gap key={"gap-" + i} size={item.size} />;
    if (item.kind === "table")
      return (
        <Table
          key={item.table.rows[0].cells[0].block.ordinal}
          table={item.table}
          selection={selection}
        />
      );
    return (
      <Prose key={item.unit.block.ordinal} item={item} selection={selection} />
    );
  });
}
