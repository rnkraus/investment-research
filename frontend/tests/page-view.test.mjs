import assert from "node:assert/strict";
import test from "node:test";

import { waitForMarkedPage } from "../src/features/archive/page-view.ts";
import { ApiProtocolError, createApiClient } from "../src/lib/api/client.ts";

const SPAN = "10000000-0000-4000-8000-000000000001";
const OTHER = "10000000-0000-4000-8000-000000000002";
const REGION = { left: 0.1, top: 0.2, right: 0.5, bottom: 0.25 };
const IMAGE = {
  page: 2,
  width: 100,
  height: 200,
  passage: "LOCATED",
  regions: [REGION],
  png_base64: "iVBORw0KGgoAAA==",
};
const PENDING = { evidence_span_id: SPAN, state: "PENDING", image: null };
const READY = { evidence_span_id: SPAN, state: "READY", image: IMAGE };

function clientReturning(payload) {
  return createApiClient(async (path, init) => {
    assert.equal(path, `/api/v1/evidence-spans/${SPAN}/page-view`);
    assert.equal(init.method, "POST");
    return new Response(JSON.stringify(payload));
  });
}

test("page view responses are accepted only for the requested citation", async () => {
  for (const payload of [
    PENDING,
    READY,
    { ...PENDING, state: "UNAVAILABLE" },
    { ...READY, image: { ...IMAGE, passage: "NOT_FOUND", regions: [] } },
  ]) {
    assert.deepEqual(
      await clientReturning(payload).requestPageView(SPAN),
      payload,
    );
  }
  for (const payload of [
    { ...READY, evidence_span_id: OTHER },
    { ...READY, image: null },
    { ...PENDING, image: IMAGE },
    { ...PENDING, state: "DONE" },
    ...[
      { page: 0 },
      { regions: [] },
      { passage: "AMBIGUOUS" },
      { regions: [{ ...REGION, right: 1.1 }] },
      { regions: [{ ...REGION, bottom: 0.2 }] },
      { png_base64: "PHN2Zz4=" },
      { png_base64: 'iVBORw0KGgo"onerror' },
    ].map((change) => ({ ...READY, image: { ...IMAGE, ...change } })),
  ]) {
    await assert.rejects(
      clientReturning(payload).requestPageView(SPAN),
      ApiProtocolError,
    );
  }
});

function wait(results, signal = new AbortController().signal) {
  const pending = [...results];
  const request = async () => {
    const result = pending.length > 1 ? pending.shift() : pending[0];
    request.calls += 1;
    return result;
  };
  request.calls = 0;
  return { request, done: waitForMarkedPage(request, 2, signal, 0) };
}

test("waiting ends with a marked page", async () => {
  const { request, done } = wait([PENDING, PENDING, READY]);
  assert.equal(await done, IMAGE);
  assert.equal(request.calls, 3);
});

test("unmarked, wrong or unavailable pages keep the original", async () => {
  for (const result of [
    { ...PENDING, state: "UNAVAILABLE" },
    { ...READY, image: { ...IMAGE, passage: "AMBIGUOUS", regions: [] } },
    { ...READY, image: { ...IMAGE, page: 3 } },
  ]) {
    const { request, done } = wait([result]);
    assert.equal(await done, undefined);
    assert.equal(request.calls, 1);
  }
});

test("waiting is bounded and stops when the reader leaves", async () => {
  const endless = wait([PENDING]);
  assert.equal(await endless.done, undefined);
  assert.equal(endless.request.calls, 40);

  const controller = new AbortController();
  let calls = 0;
  const done = waitForMarkedPage(
    async () => {
      calls += 1;
      queueMicrotask(() => controller.abort());
      return PENDING;
    },
    2,
    controller.signal,
    60_000,
  );
  assert.equal(await done, undefined);
  assert.equal(calls, 1);
});
