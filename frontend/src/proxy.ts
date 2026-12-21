import type { NextRequest } from "next/server";

const loopback = ["localhost", "127.0.0.1", "[::1]"];

// Check the direct authority before Next.js replaces Host for the API rewrite.
// Neither the reconstructed request URL nor forwarded headers prove the caller's origin.
export function proxy(request: NextRequest) {
  const port = process.env.INVESTMENT_RESEARCH_WEB_PORT ?? "3000";
  const host = request.headers.get("host")?.toLowerCase();
  const origin = request.headers.get("origin")?.toLowerCase();
  const suffix = port === "80" ? "" : `:${port}`;

  if (
    !/^[1-9]\d{0,4}$/.test(port) ||
    Number(port) > 65535 ||
    !loopback.some((name) => host === name + suffix) ||
    (origin !== undefined && origin !== `http://${host}`)
  ) {
    return new Response("Forbidden", {
      status: 403,
      headers: { "Cache-Control": "no-store" },
    });
  }
}
