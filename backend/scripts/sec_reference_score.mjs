// Pure matching and browser partition controls shared by both diagnostics.
import assert from "node:assert/strict";
export const normalize = (s) => s.replace(/[ \t\r\n\f\u00a0]+/gu, " ").replace(/^ | $/gu, "");
const count = (s) => [...s.replace(/\s/gu, "")].length;

export function score(reference, blocks) {
  const regions = reference.map(normalize);
  let region = 0, offset = 0, matched = 0, extra = 0;
  for (const raw of blocks) {
    const text = normalize(raw);
    assert.ok(text);
    let found = false;
    for (let i = region; i < regions.length; i++) {
      const start = regions[i].indexOf(text, i === region ? offset : 0);
      if (start < 0) continue;
      region = i;
      offset = start + text.length;
      matched += count(text);
      found = true;
      break;
    }
    if (!found) extra++;
  }
  const total = regions.reduce((n, s) => n + count(s), 0);
  return { total, matched, missing: total - matched, extra,
    pass: total > 0 && !extra && 100 * matched >= 95 * total };
}

assert.equal(score(["a".repeat(100)], ["a".repeat(95)]).pass, true);
assert.equal(score(["a".repeat(10000)], ["a".repeat(9499)]).pass, false);
assert.equal(score([""], []).pass, false);
assert.equal(score(["x"], ["x", "x"]).extra, 1);
assert.equal(score(["A", "B"], ["AB"]).extra, 1);
assert.equal(score(["A B"], ["B", "A"]).extra, 1);
assert.equal(score(["€🚀"], ["€🚀"]).matched, 2);

// Inserting markers can change layout. In that case use only unmodified
// browser text and require a unique ordered placement for every table.
export function partitionOriginal(original, tables) {
  const text = normalize(original);
  const cells = tables.map(normalize).filter(Boolean);
  assert.ok(cells.length <= 256);
  let end = 0;
  const offsets = cells.map(cell => {
    const start = text.indexOf(cell, end);
    assert.ok(start >= 0);
    end = start + cell.length;
    return start;
  });
  end = text.length;
  for (let i = cells.length - 1; i >= 0; i--) {
    assert.equal(text.lastIndexOf(cells[i], end - cells[i].length), offsets[i]);
    end = offsets[i];
  }
  const parts = [];
  end = 0;
  for (const [i, start] of offsets.entries()) {
    parts.push(text.slice(end, start), cells[i]);
    end = start + cells[i].length;
  }
  parts.push(text.slice(end));
  assert.equal(parts.join(""), text);
  return parts;
}

assert.deepEqual(partitionOriginal("A12B34", ["12", "34"]), ["A", "12", "B", "34", ""]);
assert.throws(() => partitionOriginal("A12B12", ["12"]));
assert.throws(() => partitionOriginal("A12B", ["13"]));

export async function reference(page) {
  const marker = "\uE000";
  const { original, partition, tables } = await page.evaluate((separator) => {
    const original = document.body.innerText;
    const roots = [...document.querySelectorAll("table")].filter(
      table => !table.parentElement.closest("table") && table.getClientRects().length
    );
    const tables = roots.map(table => table.innerText);
    for (const table of roots) {
      table.before(separator);
      table.after(separator);
    }
    return { original, partition: document.body.innerText.split(separator), tables };
  }, marker);
  if (original.includes(marker) || partition.length !== 2 * tables.length + 1 ||
      normalize(partition.join(" ")) !== normalize(original)) {
    return partitionOriginal(original, tables);
  }
  return partition;
}
