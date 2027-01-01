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

// Bound the number of location words so an all-caps run stays cheap to scan.
const dateline =
  /(?<=\s)[A-Z][A-Z.'-]+(?: [A-Z][A-Z.'-]+){0,4}, (?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}\b/;
const maxSegments = 256;

// All offsets are into the unchanged reading unit, just like findText.
// Breaks are presentation boundaries, never replacement whitespace.
export function textSegments(text: string): Segment[] {
  const parts: Segment[] = [];
  let start = 0;
  let style: Segment["style"] = "plain";
  function finishPart(end: number) {
    if (start === end) return;
    if (end - start >= 700) {
      const part = text.slice(start, end);
      let offset = 0;
      if (style !== "plain") {
        const date = dateline.exec(part);
        if (date && part.slice(1, date.index).trim()) {
          parts.push({ start, end: start + date.index, style });
          offset = date.index;
          style = "plain";
        }
      }
      for (const match of part.matchAll(/[.!?]["'”’)]?(\s+)/g)) {
        if (parts.length >= maxSegments) break;
        if (match.index < offset) continue;
        const cut = match.index + match[0].length;
        if (
          style === "plain" &&
          (cut - offset < 300 || part.length - cut < 120)
        )
          continue;
        const stop = cut - match[1].length;
        if (abbreviation.test(part.slice(Math.max(0, stop - 20), stop)))
          continue;
        // A list without a dateline ends at its first complete sentence.
        // Keep separator spaces on the preceding segment in either case.
        parts.push({ start: start + offset, end: start + cut, style });
        offset = cut;
        style = "plain";
      }
      start += offset;
    }
    if (start < end) parts.push({ start, end, style });
    start = end;
  }
  const fallback: Segment[] = [{ start: 0, end: text.length, style: "plain" }];
  if (text.includes("•")) {
    for (const match of text.matchAll(/•|(?<= )o (?=[A-Z0-9>$])/g)) {
      // Dense runs of markers can otherwise produce a DOM node for every character.
      finishPart(match.index);
      if (parts.length >= maxSegments) return fallback;
      style = match[0] === "•" ? "bullet" : "nested";
    }
  }
  finishPart(text.length);
  return parts.length > maxSegments ? fallback : parts;
}

type Style = "heading" | "page" | "compact" | "paragraph" | "item" | "slide";
export type ReadingItem =
  | { kind: "text"; unit: Unit; style: Style; parts: Segment[] }
  | { kind: "table"; table: ReadingTable }
  | { kind: "gap"; size: number };

function headingCandidate(text: string, exhibitTitle: boolean) {
  return (
    text.length <= (exhibitTitle ? 240 : 90) &&
    /^\p{Lu}/u.test(text) &&
    /[\p{L}\d]$/u.test(text) &&
    !/[@•\r\n]|https?:|www\.|\d[\d ().+-]{5,}\d/i.test(text) &&
    (exhibitTitle || !/[,;:$%]/.test(text)) &&
    (exhibitTitle || !/\b(?:ltd|inc|llc|plc|corp)\b/i.test(text)) &&
    !/\b(?:contacts?|investor relations|media|press inquiries|telephone|phone|tel|fax|email|e-mail|address|street|avenue|suite|floor|road|boulevard|drive|lane|building|p\.?o\.? box|page|signed|signatures?|chairman|ceo|cfo|attn|mobile|ir)\b/i.test(
      text,
    ) &&
    !/\b(?:and|a|an|in|by|of|the|as|from|or|for|to|is|was|will|are|has|have|this|that|at|it|its|but|our|we|be|on|were|there|with|such|these|which|shall|not|does|including|any|per|may|officer|director|president|manager)$/i.test(
      text,
    ) &&
    (exhibitTitle ||
      !/\b\d{3,}\b/.test(text.replace(/\b(?:19|20)\d{2}\b/g, "")))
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
  const exhibitTitle =
    !!previous &&
    !previous.block.cell &&
    !unit.gap &&
    /^exhibit\s+99\.\d+$/i.test(previous.text.trim());
  if (
    (exhibitTitle ||
      (next &&
        !next.gap &&
        (dataTable ||
          (next.block.kind === "PARAGRAPH" && next.text.length >= 160)))) &&
    headingCandidate(text, exhibitTitle)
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
  const neighbor = (index: number) =>
    units[index] && visible(units[index]) ? units[index] : undefined;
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
          neighbor(start - 2),
          unit,
          true,
          false,
        );
      }
      items.push({ kind: "table", table: layout });
      continue;
    }
    const style = proseStyle(
      unit,
      neighbor(i - 1),
      neighbor(i + 1),
      false,
      slides,
    );
    items.push({ kind: "text", unit, style, parts: textSegments(unit.text) });
    i++;
  }
  return items;
}
