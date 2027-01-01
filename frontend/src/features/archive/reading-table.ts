import type { Unit } from "./reading-text.ts";

// Only physical cell addresses survive extraction. Never use a cell number as
// a financial column. Even a group of signs and a value keeps its source units.
export type ReadingRow = {
  cells: Unit[];
  label?: Unit;
  values: Unit[][];
  placement: "wide" | "heading" | "data";
};
export type ReadingTable = {
  number: number;
  columns: number;
  rows: ReadingRow[];
};

const prefix = /^[$(]+$/;
const suffix = /^[%)]+$/;
const number = /^[(+$−–-]*\d[\d,.]*%?\)?$/;
const year = /^(?:19|20)\d{2}$/;

function inspectRow(cells: Unit[], incomplete: boolean) {
  const label = cells[0].block.cell![2] === 1 ? cells[0] : undefined;
  const values: Unit[][] = [];
  let pending: Unit[] = [];
  let ambiguous = incomplete;
  for (const cell of cells) {
    if (cell.gap) ambiguous = true;
    if (cell === label) continue;
    const token = cell.text.trim();
    if (prefix.test(token)) {
      pending.push(cell);
    } else if (suffix.test(token)) {
      if (pending.length || !values.length) ambiguous = true;
      else values[values.length - 1].push(cell);
    } else {
      values.push([...pending, cell]);
      pending = [];
    }
  }
  const tokens = values.map((group) =>
    group
      .map((cell) => cell.text)
      .join("")
      .replace(/\s/g, ""),
  );
  const numeric = tokens.filter((value) => number.test(value));
  const years =
    numeric.length > 0 && numeric.every((value) => year.test(value));
  const complete = !ambiguous && !pending.length;
  const row: ReadingRow = { cells, label, values, placement: "wide" };
  return {
    row,
    complete,
    years,
    numeric: numeric.length,
    data: complete && !years && numeric.length >= 2,
  };
}

// A single, unambiguous mode is necessary, but it does not prove that the
// printed headers apply. Only the reader uses this layout.
export function readingTable(
  units: Unit[],
  openStart = false,
  openEnd = false,
): ReadingTable {
  const rows: ReturnType<typeof inspectRow>[] = [];
  const counts = new Map<number, number>();
  let total = 0;
  for (let i = 0; i < units.length;) {
    const start = i;
    const row = units[i].block.cell![1];
    while (i < units.length && units[i].block.cell![1] === row) i++;
    // A missing block between two rows can belong to either of them.
    const incomplete =
      (start === 0 && openStart) ||
      (i === units.length ? openEnd : units[i].gap > 0);
    const info = inspectRow(units.slice(start, i), incomplete);
    rows.push(info);
    if (info.data) {
      const width = info.row.values.length;
      counts.set(width, (counts.get(width) ?? 0) + 1);
      total++;
    }
  }
  let columns = 0,
    highest = 0;
  for (const [width, count] of counts) {
    if (count > highest) {
      columns = width;
      highest = count;
    } else if (count === highest) columns = 0;
  }
  // HTML caps colspan at 1000, including the row label.
  if (total < 2 || columns >= 1000) columns = 0;
  if (columns) {
    let beforeData = true;
    for (const { row, complete, years, data, numeric } of rows) {
      if (complete && row.values.length === columns) {
        row.placement = years || (beforeData && !numeric) ? "heading" : "data";
      }
      if (data) beforeData = false;
    }
  }
  return {
    number: units[0].block.cell![0],
    columns,
    rows: rows.map((info) => info.row),
  };
}
