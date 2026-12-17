import test from "node:test";
import assert from "node:assert/strict";
import {
  highlightPattern,
  passagePreview,
} from "../src/features/archive/archive-match-text.ts";

test("highlight quoted phrases and literal punctuation without changing the source", () => {
  const text = "FY2025 revenue reached $3.4B (est.) with C++ and AI.";
  const fragments = text.split(
    highlightPattern('"fy2025 revenue" $3.4B (est.) C++ AI .*'),
  );
  assert.equal(fragments.join(""), text);
  assert.deepEqual(
    fragments.filter((_, i) => i % 2),
    ["FY2025 revenue", "$3.4B", "(est.)", "C++", "AI"],
  );
  assert.equal(highlightPattern('""  '), undefined);
});

test("passage previews limit long paragraphs and tables without splitting Unicode characters", () => {
  assert.equal(passagePreview("Short text"), "Short text");
  assert.equal(passagePreview("🔎".repeat(341)), "🔎".repeat(340) + "…");
  assert.equal(passagePreview("1\n2\n3\n4\n5\n6"), "1\n2\n3\n4\n5…");
});
