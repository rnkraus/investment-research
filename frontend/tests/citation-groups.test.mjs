import assert from "node:assert/strict";
import test from "node:test";

import { groupAdjacentCitations } from "../src/features/archive/citation-groups.ts";

function citation(
  order,
  start,
  text,
  {
    page = 3,
    version = "version",
    run = "run",
    block = 1,
    starts = false,
    ends = false,
    whitespace = "",
    relationship = "SUPPORTS",
  } = {},
) {
  return {
    evidenceSpanId: `span-${order}`,
    relationship,
    displayOrder: order,
    source: {
      document_id: "document",
      document_version_id: version,
      locator: { kind: "PDF_PAGE", page },
      exact_text: text,
      start_character: start,
      end_character: start + Array.from(text).length,
      adjacency: {
        processing_run_id: run,
        block_ordinal: block,
        starts_block: starts,
        ends_block: ends,
        following_whitespace: whitespace,
      },
    },
  };
}

test("groups adjacent citations in original order with their exact whitespace", () => {
  const second = citation(0, 8, "Then.");
  const first = citation(2, 0, "Start.", { whitespace: "\n " });
  const otherSource = citation(1, 0, "Another page.", { page: 4 });

  const [combined, single] = groupAdjacentCitations([
    second,
    otherSource,
    first,
  ]);

  assert.equal(combined.first, first);
  assert.deepEqual(combined.following, [second]);
  assert.equal(combined.text, "Start.\n Then.");
  assert.equal(single.first, otherSource);
});

test("joins consecutive blocks only at their visible boundaries", () => {
  const first = citation(0, 12, "Start.", { block: 1, ends: true });
  const second = citation(1, 0, "Then.", { block: 2, starts: true });
  assert.equal(groupAdjacentCitations([first, second])[0].text, "Start. Then.");

  for (const options of [
    { block: 3 },
    { version: "older" },
    { run: "older" },
    { page: 4 },
    { starts: false },
    { relationship: "CONFLICTS" },
  ]) {
    const separate = citation(1, 0, "Then.", {
      block: 2,
      starts: true,
      ...options,
    });
    assert.equal(groupAdjacentCitations([first, separate]).length, 2);
  }
});

test("preserves separate cards for uncited intervening text or older responses", () => {
  const first = citation(0, 0, "Start.", { whitespace: " " });
  const afterText = citation(1, 18, "Then.");
  assert.equal(groupAdjacentCitations([first, afterText]).length, 2);
  const adjacent = citation(1, 7, "Then.");
  delete adjacent.source.adjacency;
  assert.equal(groupAdjacentCitations([first, adjacent]).length, 2);
});
