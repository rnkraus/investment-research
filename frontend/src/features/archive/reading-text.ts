import { readingTable, type ReadingTable } from "./reading-table.ts";
import type { ReadingPage } from "../../lib/api/sec-reading.ts";

type Block = ReadingPage["blocks"][number];
export type Unit = {
  block: Block;
  text: string;
  gap: number;
  citationOffset?: number;
};

// Historical citations can target content omitted by a newer search layout.
export function isStandardSection(unit: Unit) {
  return (
    unit.block.standard_section === true && unit.citationOffset === undefined
  );
}

export function readingUnits(pages: readonly ReadingPage[], citation?: number) {
  const units: Unit[] = [];
  for (const page of pages) {
    let previous = page.previous_ordinal;
    for (const block of page.blocks) {
      const gap = block.ordinal - previous - 1;
      const last = units.at(-1);
      if (last && block.continues_paragraph && !gap) {
        if (block.ordinal === citation)
          last.citationOffset = last.text.length + 1;
        last.text += " " + block.text;
      } else {
        units.push({
          block,
          text: block.text,
          gap,
          citationOffset: block.ordinal === citation ? 0 : undefined,
        });
      }
      previous = block.ordinal;
    }
  }
  return units;
}

// Literal Unicode search, never interpolating an unescaped expression. Count
// occurrences without allocating one result object per character in a filing.
export function findText(units: Unit[], term: string, index: number) {
  let count = 0;
  let selected: { ordinal: number; start: number; end: number } | undefined;
  if (term) {
    const pattern = new RegExp(
      term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"),
      "giu",
    );
    for (const unit of units) {
      let match;
      while ((match = pattern.exec(unit.text)) !== null) {
        if (count === index)
          selected = {
            ordinal: unit.block.ordinal,
            start: match.index,
            end: pattern.lastIndex,
          };
        count++;
      }
    }
  }
  return { count, selected };
}

export type TextRange = { start: number; end: number };
type Segment = TextRange & { style: "plain" | "bullet" | "nested" };

export function intersectRange(segment: TextRange, match?: TextRange) {
  if (!match) return;
  const start = Math.max(segment.start, match.start);
  const end = Math.min(segment.end, match.end);
  if (start < end) return { start, end };
}

const abbreviation =
  /(?:\b(?:inc|corp|ltd|co|no|nos|fig|mr|mrs|ms|dr|vs|etc|jr|sr|approx|dept|est|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)|\b[A-Z]|\b[A-Z]\.[A-Z])\.$/i;

// All offsets are into the unchanged reading unit, just like findText.
// Breaks are presentation boundaries, never replacement whitespace.
export function textSegments(text: string): Segment[] {
  const parts: Segment[] = [];
  let start = 0;
  let style: Segment["style"] = "plain";
  const finish = (end: number) => {
    if (start < end) parts.push({ start, end, style });
    start = end;
  };
  if (text.includes("•")) {
    for (const match of text.matchAll(/•|(?<= )o (?=[A-Z0-9>$])/g)) {
      // Dense runs of markers can otherwise produce a DOM node for every character.
      if (parts.length >= 256)
        return [{ start: 0, end: text.length, style: "plain" }];
      finish(match.index);
      style = match[0] === "•" ? "bullet" : "nested";
    }
  } else if (text.length >= 700) {
    for (const match of text.matchAll(/[.!?]["'”’)]?(?=\s)/g)) {
      const end = match.index + match[0].length;
      if (end - start < 300 || text.length - end < 120) continue;
      if (abbreviation.test(text.slice(Math.max(0, end - 20), end))) continue;
      finish(end);
    }
  }
  finish(text.length);
  return parts;
}

type Style = "heading" | "page" | "compact" | "paragraph" | "item" | "slide";
export type ReadingItem =
  | { kind: "text"; unit: Unit; style: Style; parts: Segment[] }
  | { kind: "table"; table: ReadingTable }
  | { kind: "gap"; size: number };

function headingCandidate(text: string) {
  return (
    text.length <= 90 &&
    /^\p{Lu}/u.test(text) &&
    /[\p{L}\d]$/u.test(text) &&
    !/[,@:;•$%]|https?:|www\.|\d[\d ().+-]{5,}\d/i.test(text) &&
    !/\b(?:contacts?|investor relations|media|press inquiries|telephone|phone|tel|fax|email|e-mail|address|street|avenue|suite|floor|road|boulevard|drive|lane|building|p\.?o\.? box|page|signed|signatures?|ltd|inc|llc|plc|corp|chairman|ceo|cfo|attn|mobile|ir)\b/i.test(
      text,
    ) &&
    !/\b(?:and|a|an|in|by|of|the|as|from|or|for|to|is|was|will|are|has|have|this|that|at|it|its|but|our|we|be|on|were|there|with|such|these|which|shall|not|does|including|any|per|may|officer|director|president|manager)$/i.test(
      text,
    ) &&
    !/\b\d{3,}\b/.test(text.replace(/\b(?:19|20)\d{2}\b/g, ""))
  );
}

function shortLine(unit?: Unit) {
  return unit?.block.kind === "PARAGRAPH" && unit.text.length <= 90;
}

function proseStyle(
  unit: Unit,
  previous: Unit | undefined,
  next: Unit | undefined,
  dataTable: boolean,
  slides: boolean,
): Style {
  if (unit.block.kind === "HEADING") return "heading";
  if (unit.block.kind === "LIST_ITEM")
    return unit.text.includes("•") ? "paragraph" : "item";
  const text = unit.text.trim();
  if (/^(?:page\s+)?\d{1,4}(?:\s+of\s+\d{1,4})?$/i.test(text)) return "page";
  if (slides) return "slide";
  if (
    next &&
    !next.gap &&
    (dataTable ||
      (next.block.kind === "PARAGRAPH" && next.text.length >= 160)) &&
    headingCandidate(text)
  )
    return "heading";
  if (
    shortLine(unit) &&
    ((!unit.gap && shortLine(previous)) || (!next?.gap && shortLine(next)))
  )
    return "compact";
  return "paragraph";
}

// Classify only after joining pages. Hidden sections break adjacency even
// when they contribute nothing visible. Their gap notices must survive.
export function readingLayout(
  units: Unit[],
  includeStandard: boolean,
  earlier = false,
  openEnd = false,
) {
  const items: ReadingItem[] = [];
  const visible = (unit: Unit) => includeStandard || !isStandardSection(unit);
  const slides =
    !earlier &&
    !openEnd &&
    units.length >= 2 &&
    units.length <= 60 &&
    units.every((unit) => !unit.block.cell && unit.text.length >= 700);
  for (let i = 0; i < units.length;) {
    const unit = units[i];
    if (!visible(unit)) {
      if (unit.gap) items.push({ kind: "gap", size: unit.gap });
      i++;
      continue;
    }
    const table = unit.block.cell?.[0];
    if (table !== undefined) {
      const start = i;
      while (
        i < units.length &&
        units[i].block.cell?.[0] === table &&
        visible(units[i])
      )
        i++;
      const openStart =
        start === 0 ? earlier : units[start - 1].block.cell?.[0] === table;
      const incomplete =
        i === units.length
          ? openEnd
          : !!units[i].gap || units[i].block.cell?.[0] === table;
      const layout = readingTable(units.slice(start, i), openStart, incomplete);
      const prior = items.at(-1);
      if (
        layout.columns &&
        prior?.kind === "text" &&
        prior.unit === units[start - 1]
      ) {
        prior.style = proseStyle(
          prior.unit,
          units[start - 2],
          unit,
          true,
          false,
        );
      }
      items.push({ kind: "table", table: layout });
      continue;
    }
    const next = units[i + 1];
    const style = proseStyle(
      unit,
      units[i - 1],
      next && visible(next) ? next : undefined,
      false,
      slides,
    );
    items.push({ kind: "text", unit, style, parts: textSegments(unit.text) });
    i++;
  }
  return items;
}
