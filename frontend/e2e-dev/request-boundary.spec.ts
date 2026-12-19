import { once } from "node:events";
import { createServer } from "node:http";
import { expect, test } from "@playwright/test";

test("next dev checks the external authority before forwarding to the local API", async ({
  request,
  baseURL,
}) => {
  const path = "/api/v1/boundary-fixture";
  const calls: string[] = [];
  const api = createServer((req, res) => {
    calls.push(req.url ?? "");
    res.end("fixture");
  });
  api.listen(53102, "127.0.0.1");
  await once(api, "listening");
  try {
    expect((await request.get("/")).status()).toBe(200);
    const invalid: Record<string, string>[] = [
      { Host: "foreign.invalid", "X-Forwarded-Host": "127.0.0.1:53101" },
      { Origin: "http://127.0.0.1:53103" },
    ];
    for (const headers of invalid) {
      const denied = await request.get(path, { headers, maxRedirects: 0 });
      expect(denied.status()).toBe(403);
    }
    expect(calls).toEqual([]);
    const accepted = await request.get(path, {
      headers: { Origin: new URL(baseURL!).origin },
    });
    expect(accepted.status()).toBe(200);
    expect(await accepted.text()).toBe("fixture");
    expect(calls).toEqual([path]);
  } finally {
    api.close();
    api.closeAllConnections();
    await once(api, "close");
  }
});
