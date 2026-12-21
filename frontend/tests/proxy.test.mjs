import assert from "node:assert/strict";
import test from "node:test";

import { proxy } from "../src/proxy.ts";

function configurePort(t, port) {
  const original = process.env.INVESTMENT_RESEARCH_WEB_PORT;
  function set(value) {
    if (value === undefined) delete process.env.INVESTMENT_RESEARCH_WEB_PORT;
    else process.env.INVESTMENT_RESEARCH_WEB_PORT = value;
  }
  t.after(() => set(original));
  set(port);
}

function check(headers) {
  return proxy({ headers: new Headers(headers) });
}

test("local pages and matching browser origins pass without changing headers", (t) => {
  configurePort(t, undefined);
  for (const host of ["LOCALHOST:3000", "127.0.0.1:3000", "[::1]:3000"]) {
    assert.equal(check({ host }), undefined);
    const headers = new Headers({
      host,
      origin: "http://" + host.toLowerCase(),
    });
    const before = [...headers];
    assert.equal(proxy({ headers }), undefined);
    assert.deepEqual([...headers], before);
  }
});

test("foreign, missing and ambiguous authorities fail before the rewrite", async (t) => {
  configurePort(t, "53001");
  const host = "127.0.0.1:53001";
  assert.equal(check({ host, origin: "http://" + host }), undefined);
  for (const headers of [
    {},
    { host: "127.0.0.1:3000" },
    { host: "web:3000" },
    { host: "localhost.invalid:53001" },
    {
      host: "foreign.invalid",
      "x-forwarded-host": host,
      forwarded: "host=" + host,
    },
    { host, origin: "" },
    { host, origin: "null" },
    { host, origin: "http://localhost:53001" },
    { host, origin: "https://" + host },
    { host, origin: "http://" + host + "/" },
    [
      ["host", host],
      ["host", host],
    ],
    [
      ["host", host],
      ["origin", "http://" + host],
      ["origin", "http://" + host],
    ],
  ]) {
    const response = check(headers);
    assert.equal(response.status, 403);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.equal(await response.text(), "Forbidden");
  }
});

test("the default HTTP port is implicit and invalid configuration fails closed", (t) => {
  configurePort(t, "80");
  assert.equal(
    check({ host: "localhost", origin: "http://localhost" }),
    undefined,
  );
  for (const port of ["", "0", "03000", "65536", "3000/path"]) {
    process.env.INVESTMENT_RESEARCH_WEB_PORT = port;
    assert.equal(check({ host: "localhost:" + port }).status, 403);
  }
});
