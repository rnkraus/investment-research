import assert from "node:assert/strict";
import test from "node:test";

import {
  canResearchProcessingRun,
  monitorProcessingRun,
  shouldPollProcessing,
} from "../src/features/archive/processing-state.ts";

test("non-terminal processing states keep polling and block research", () => {
  for (const state of [
    undefined,
    "CAPTURED",
    "PARSING",
    "LEXICAL_READY",
    "INDEXING",
  ]) {
    assert.equal(shouldPollProcessing(state), true);
    assert.equal(canResearchProcessingRun(state), false);
  }
});

test("SEARCHABLE stops polling and enables research", () => {
  assert.equal(shouldPollProcessing("SEARCHABLE"), false);
  assert.equal(canResearchProcessingRun("SEARCHABLE"), true);
});

test("FAILED stops polling without enabling research", () => {
  assert.equal(shouldPollProcessing("FAILED"), false);
  assert.equal(canResearchProcessingRun("FAILED"), false);
});

const upload = {
  processing_run_id: "run-a",
  document_version_id: "version-a",
  processing_status_url: "/api/v1/processing-runs/run-a",
};

const ready = {
  processing_run_id: upload.processing_run_id,
  document_version_id: upload.document_version_id,
  state: "SEARCHABLE",
  error_summary: null,
};

for (const outcome of ["success", "failure"]) {
  test(`replacing an upload ignores a late manual refresh ${outcome}`, async () => {
    const pending = Promise.withResolvers();
    const updates = [];
    let requestSignal;
    const monitor = monitorProcessingRun(
      upload,
      (url, signal) => {
        assert.equal(url, upload.processing_status_url);
        requestSignal = signal;
        return pending.promise;
      },
      (status) => updates.push(status),
      (error) => updates.push(error),
      (checking) => updates.push(checking),
    );
    const refresh = monitor.refresh();
    monitor.stop();
    assert.equal(requestSignal.aborted, true);
    if (outcome === "success") pending.resolve(ready);
    else pending.reject(new Error("Late network failure"));
    await refresh;
    assert.deepEqual(updates, [true]);
  });
}

test("manual refresh and automatic polling share one in-flight request", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const pending = Promise.withResolvers();
  const read = t.mock.fn(() => pending.promise);
  const results = [];
  const monitor = monitorProcessingRun(
    upload,
    read,
    (status) => results.push(status),
    assert.fail,
    () => {},
  );
  t.after(monitor.stop);
  t.mock.timers.tick(2_000);
  await monitor.refresh();
  assert.equal(read.mock.callCount(), 1);
  pending.resolve(ready);
  await pending.promise;
  t.mock.timers.tick(4_000);
  assert.deepEqual(results, [ready]);
  assert.equal(read.mock.callCount(), 1);
});

test("a mismatched run or version is rejected and manual retry still works", async (t) => {
  const responses = [
    { ...ready, processing_run_id: "run-b" },
    { ...ready, document_version_id: "version-b" },
    ready,
  ];
  const results = [];
  const errors = [];
  const monitor = monitorProcessingRun(
    upload,
    async () => responses.shift(),
    (status) => results.push(status),
    (error) => errors.push(error),
    () => {},
  );
  t.after(monitor.stop);
  await monitor.refresh();
  await monitor.refresh();
  assert.equal(errors.length, 2);
  assert.deepEqual(results, []);
  await monitor.refresh();
  assert.deepEqual(results, [ready]);
});
