/** Literal highlights only. The query never supplies regular-expression syntax. */
export function highlightPattern(query: string) {
  const terms = new Set<string>();
  for (const match of query.matchAll(/"([^"]+)"|[^\s"]+/gu)) {
    const term = (match[1] ?? match[0]).trim();
    if (term) terms.add(term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  }
  if (!terms.size) return undefined;
  const alternatives = [...terms].sort((a, b) => b.length - a.length).join("|");
  return new RegExp("(" + alternatives + ")", "iu");
}

/** Bound both long paragraphs and tables with many short rows. */
export function passagePreview(text: string) {
  const lines = text.split("\n", 5).join("\n");
  const characters = Array.from(lines);
  if (characters.length <= 340 && lines === text) return text;
  return characters.slice(0, 340).join("").trimEnd() + "…";
}
