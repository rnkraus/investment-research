import assert from "node:assert/strict";
import test from "node:test";

import { ApiRequestError } from "../src/lib/api/client.ts";
import {
  eligiblePositions,
  retrySelection,
} from "../src/features/archive/sec-recovery.ts";

const id = "10000000-0000-4000-8000-000000000001";
const signal = new AbortController().signal;
const status = {
  items: [
    { position: 0, can_retry: false },
    { position: 4, can_retry: true },
    { position: 7, can_retry: false },
    { position: 9, can_retry: true },
  ],
};

function service(overrides = {}) {
  const calls = [];
  const api = {
    limits: async () => ({ availability: "ready" }),
    importStatus: async () => status,
    retryImport: async (...args) => {
      calls.push(args);
    },
    ...overrides,
  };
  return { api, calls };
}

test("retry uses only selected original positions after purge and checks the same job first", async () => {
  const { api, calls } = service({
    importStatus: async (...args) => {
      assert.deepEqual(args, [id, signal]);
      assert.equal(calls.length, 0);
      return status;
    },
  });
  assert.deepEqual(eligiblePositions(status), [4, 9]);
  assert.equal(await retrySelection(api, id, [9], signal), "accepted");
  assert.deepEqual(calls, [[id, { positions: [9] }, signal]]);
});

test("ineligible, purged, empty and duplicate selections never cause a partial retry", async () => {
  const { api, calls } = service();
  for (const positions of [[0, 4], [4, 7], [4, 5], [], [4, 4]]) {
    assert.equal(await retrySelection(api, id, positions, signal), "changed");
  }
  assert.deepEqual(calls, []);
});

test("unavailable delivery or failed status rechecks do not dispatch a retry", async () => {
  for (const limits of [
    null,
    { availability: "worker_unavailable" },
    { availability: "browse_only" },
  ]) {
    const { api, calls } = service({ limits: async () => limits });
    assert.equal(await retrySelection(api, id, [4], signal), "unavailable");
    assert.deepEqual(calls, []);
  }
  const { api, calls } = service({
    importStatus: async () => {
      throw new Error("offline");
    },
  });
  assert.equal(await retrySelection(api, id, [4], signal), "checkFailed");
  assert.deepEqual(calls, []);
});

test("cancelling while checking eligibility prevents writes even if the late read succeeds", async () => {
  const controller = new AbortController();
  const { api, calls } = service({
    importStatus: async () => {
      controller.abort();
      return status;
    },
  });
  await assert.rejects(retrySelection(api, id, [4, 9], controller.signal), {
    name: "AbortError",
  });
  assert.deepEqual(calls, []);
});

test("rejections and lost retry responses are distinguished without automatically replaying", async () => {
  for (const [code, outcome] of [
    [404, "changed"],
    [409, "changed"],
    [429, "capacity"],
    [503, "unavailable"],
    [422, "rejected"],
    [500, "uncertain"],
    [null, "uncertain"],
  ]) {
    let writes = 0;
    const { api } = service({
      retryImport: async () => {
        writes++;
        if (code === null) throw new Error("offline");
        throw new ApiRequestError("rejected", { status: code });
      },
    });
    assert.equal(await retrySelection(api, id, [4, 9], signal), outcome);
    assert.equal(writes, 1);
  }
});
