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
