import assert from "node:assert/strict";
import test from "node:test";

import { secImportCountKeys } from "../src/lib/api/client.ts";
import { monitorStatus } from "../src/features/archive/processing-state.ts";
import {
  archiveSnapshot,
  importProgress,
  nextImportCheck,
} from "../src/features/archive/sec-progress.ts";

function report(...items) {
  const counts = Object.fromEntries(
    Object.values(secImportCountKeys).map((key) => [key, 0]),
  );
  for (const item of items) counts[secImportCountKeys[item.status]]++;
  return { counts, items };
}

const stored = (processing_state) => ({ status: "CAPTURED", processing_state });
const present = { status: "ALREADY_PRESENT", processing_state: "SEARCHABLE" };
const failed = { status: "FAILED", processing_state: null };
const pending = { status: "PENDING", processing_state: null };
const now = Date.parse("2026-03-01T10:00:00Z");
const deferred = (ms) => ({
  status: "RETRY_WAIT",
  retry_at: new Date(now + ms).toISOString(),
});

test("only material changes to saved versions and processing states invalidate the catalog", () => {
  const archived = { ...present, document_id: "a", document_version_id: "v1" };
  const snapshot = (...items) => archiveSnapshot(report(...items));
  assert.equal(snapshot(pending, failed, deferred(1000)), "");
  assert.notEqual(snapshot(archived), "");
  assert.equal(
    snapshot(archived, pending),
    snapshot({ ...archived, attempts: 3 }, failed),
  );
  assert.notEqual(
    snapshot(archived),
    snapshot({ ...archived, processing_state: "INDEXING" }),
  );
  assert.notEqual(
    snapshot(archived),
    snapshot({ ...archived, document_version_id: "v2" }),
  );
  assert.notEqual(
    snapshot(archived),
    snapshot({ ...archived, document_id: "b" }),
  );
});

test("capture totals remain separate from searchable and processing failure counts", () => {
  const mixed = report(
    pending,
    stored("PARSING"),
    stored("FAILED"),
    present,
    failed,
    deferred(8000),
  );
  assert.deepEqual(importProgress(mixed), {
    total: 6,
    settled: 4,
    saved: 3,
    searchable: 1,
    processingFailed: 1,
  });
  assert.equal(nextImportCheck(mixed, now), 2000);
  assert.equal(nextImportCheck(report({ status: "RUNNING" })), 2000);
  assert.equal(
    nextImportCheck(report(stored("FAILED"), present, failed)),
    null,
  );
  assert.equal(nextImportCheck(report(failed)), null);
});

test("processing stays observable after a settled import until each version reaches a terminal state", () => {
  for (const state of ["CAPTURED", "PARSING", "LEXICAL_READY", "INDEXING"]) {
    for (const status of ["CAPTURED", "ALREADY_PRESENT"]) {
      const current = report(failed, { status, processing_state: state });
      assert.equal(importProgress(current).settled, 2);
      assert.equal(nextImportCheck(current), 2000);
    }
  }
  assert.equal(nextImportCheck(report(stored(null))), 10000);
  assert.equal(nextImportCheck(report(stored("SEARCHABLE"), present)), null);
});

test("wait for the earliest retry with bounded polling and keep active processing responsive", () => {
  assert.equal(nextImportCheck(report(deferred(90000)), now), 30000);
  assert.equal(nextImportCheck(report(deferred(-1000)), now), 2000);
  assert.equal(
    nextImportCheck(report(deferred(18000), deferred(7000)), now),
    7000,
  );
  assert.equal(
    nextImportCheck(report(stored(null), deferred(7000)), now),
    7000,
  );
  assert.equal(
    nextImportCheck(report(deferred(7000), stored("INDEXING")), now),
    2000,
  );
});

test("status monitor pauses on read failure and stops when the manual refresh reaches a terminal state", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const read = t.mock.fn(async () => {
    return report(present);
  });
  read.mock.mockImplementationOnce(async () => {
    throw new Error("offline");
  });
  const errors = [];
  const updates = [];
  const monitor = monitorStatus(
    read,
    nextImportCheck,
    (r) => updates.push(r),
    (error) => errors.push(error),
    () => {},
  );
  t.after(monitor.stop);
  t.mock.timers.tick(0);
  await Promise.resolve();
  assert.equal(errors.length, 1);
  t.mock.timers.tick(60000);
  assert.equal(read.mock.callCount(), 1);
  await monitor.refresh();
  t.mock.timers.tick(60000);
  assert.equal(read.mock.callCount(), 2);
  assert.deepEqual(updates, [report(present)]);
});

test("manual and scheduled status reads cannot overlap or publish after closing", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const job = Promise.withResolvers();
  let signal;
  const read = t.mock.fn((s) => {
    signal = s;
    return job.promise;
  });
  const updates = [];
  const monitor = monitorStatus(
    read,
    nextImportCheck,
    (r) => updates.push(r),
    assert.fail,
    () => {},
  );
  t.mock.timers.tick(0);
  await monitor.refresh();
  assert.equal(read.mock.callCount(), 1);
  monitor.stop();
  assert.equal(signal.aborted, true);
  job.resolve(report(pending));
  await job.promise;
  t.mock.timers.tick(60000);
  assert.deepEqual(updates, []);
  assert.equal(read.mock.callCount(), 1);
});
