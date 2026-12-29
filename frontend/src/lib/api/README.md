# Frontend API Boundary

This directory owns the frontend side of the FastAPI contract. It combines generated declarations
with a small application-owned HTTP client and explicit runtime checks at the network boundary.

## Contents

| Path                     | Responsibility                                                           |
| ------------------------ | ------------------------------------------------------------------------ |
| `generated/openapi.json` | Deterministic snapshot exported from the FastAPI application.            |
| `generated/schema.d.ts`  | Readonly TypeScript declarations generated from that snapshot.           |
| `client.ts`              | Public entry point for endpoint methods, types, errors, and path checks. |
| `contracts.ts`           | Derives payload types from OpenAPI and defines shared client limits.     |
| `response-guards.ts`     | Validates JSON payloads and shared fields used by research events.       |
| `transport.ts`           | Handles JSON requests, safe errors, and same-origin path validation.     |
| `research-stream.ts`     | Decodes SSE frames and validates event names, payloads, and diagnostics. |

Feature code imports from `client.ts`. Internal runtime imports use explicit `.ts` extensions so
the Node test runner can load the same modules directly. TypeScript checks these imports with
`allowImportingTsExtensions` and `noEmit`.

## Contract lifecycle

The optional SEC snapshot and declarations live next to the default contract as
`generated/sec-openapi.json` and `generated/sec-schema.d.ts`. Use `apiClient.sec` and the
`SecSchema` type from `client.ts`. The client in `sec.ts` uses the same request protection,
timeout and cancellation path as the archive. Only a 404 from `limits()` means disabled.
`sec-guards.ts` checks the active formats, filing identity, page versus interrupted history
cursors, and import progress including sparse original positions. Selection order and the
caller-owned request ID survive explicit replay. No method resubmits automatically.

```mermaid
flowchart LR
    MODELS[Backend Pydantic models] --> OPENAPI[FastAPI OpenAPI]
    OPENAPI --> SNAPSHOT[openapi.json]
    SNAPSHOT --> TYPES[schema.d.ts]
    TYPES --> CLIENT[Typed frontend client]
    CLIENT --> RUNTIME[Runtime response checks]
    RUNTIME --> UI[Feature UI]
```

Files under `generated/` must never be edited manually. Backend tests verify that `openapi.json` matches the application; the frontend contract check verifies that `schema.d.ts` matches `openapi.json`. Together they make contract drift fail automated checks.

Generation and verification commands are documented in the [development guide](../../../../docs/development.md#update-api-contracts). API payload types must be imported from the generated schema rather than redefined by hand.

## Request path

```mermaid
flowchart LR
    UI[Browser feature] --> CLIENT[client.ts]
    CLIENT --> SAME[/api/v1 path]
    SAME --> PROXY[Next.js same-origin rewrite]
    PROXY --> API[FastAPI]
```

The browser receives only relative `/api/v1/` paths. `next.config.ts` reads the server-only
`INVESTMENT_RESEARCH_API_ORIGIN` setting. Host mode accepts credential-free HTTP or HTTPS loopback
origins. Container mode accepts only `http://api:8000`. This avoids exposing an internal target in
a `NEXT_PUBLIC_` variable and avoids a permissive CORS policy.

The local M1 rewrite has a 120-second proxy timeout because one synchronous research request can
include multiple bounded provider calls before FastAPI emits its validated answer events. This
limit prevents the observed 30-second disconnect but does not guarantee that every slow request
will finish within the proxy window. A disconnected browser does not prove that the backend stopped;
repeating the question can create another paid provider operation.

Browser deadlines cover both the initial request and reading the response body. An earlier
caller cancellation or a shorter feature deadline still takes precedence.

| Operation                                                             | Browser deadline                                                      |
| --------------------------------------------------------------------- | --------------------------------------------------------------------- |
| Standard JSON requests, including model options and processing status | 30 seconds                                                            |
| PDF and text capture, original downloads, and archive search          | 120 seconds                                                           |
| Research stream                                                       | 120 seconds without data or 10 minutes overall, whichever comes first |

Stream chunks, including the API's keep-alive comments, reset only the idle timer. The client
never resubmits a timed-out request automatically. After a capture timeout, refresh the catalog
to check whether the document was saved before submitting it again.

Successful JSON responses are checked for the fields used by the application instead of being
trusted solely because TypeScript compiled. Server-sent events are buffered across arbitrary network
chunks, decoded by their `event` discriminator, and rejected if their runtime shape does not match the
generated union. PDF capture uses the multipart endpoint; pasted-text capture uses its bounded JSON
endpoint. Both return the same `DocumentAccepted` contract and enter the same status flow.
The client validates research-model options against the approved identifiers and rejects malformed
or inconsistent availability data. The API advertises GPT-6.2 Sol as the default in provider mode,
alongside GPT-5.6 Terra and GPT-6 Luna. The UI waits for the options before submitting research
and sends the selected identifiers in the typed request body. Provider credentials stay server-side.
Processing status URLs must stay under `/api/v1/`. The client checks viewer paths
against the requested evidence ID. Regular citations require `PDF_PAGE`,
`PDF_IMAGE_REGION` or `TEXT_PASSAGE`.
An `HTML_BLOCK` citation requires the separate SEC response with a retained answer ID or
an owner-bound temporary reference. HTML context hits cannot carry a page number.
Unknown locator kinds fail before display.

`listDocuments` requests 20 current documents at a time, with both continuation fields copied
unchanged from the server cursor. Requests bypass the browser cache. Runtime checks reject
oversized or duplicate pages, invalid metadata, mismatched processing versions, and original URLs
that are not the exact relative route for that document/version. A continuation cursor must match
the last row and advance rather than repeat. The UI constructs its own same-origin original-view
route from validated IDs; it never navigates to an unchecked provider or storage URL.

The workspace requests `include_processing_versions=true` on every catalog page.
The optional `version_status` filter stays in the catalog query and never goes into a
research request. Missing comparisons are supported. Invalid profiles, unrecognized
stages and contradictory review states fail response validation.

Catalog and citation viewers share `openOriginal`. The API reauthorizes the document/version and
verifies stored-original integrity; the client accepts only PDF or plain text. Original reads also
bypass the browser cache. Catalog metadata does not authorize retrieval or replace citation checks.

`deleteDocuments` accepts only 1–100 distinct explicit UUIDs with the actual boolean
`confirm_permanent: true`. Empty/all-source scope and implicit confirmation never reach the
network. It checks ordered response IDs, unique failed-publication IDs belonging to pending
receipts, and the content-free receipt shape. `getDocumentDeletion` constructs its scoped path
from a validated ID and checks the returned ID, exact relative status route, timezone-aware dates,
and consistent `PENDING`/`COMPLETED` timestamps. Neither call accepts provider/storage locators.
Both bypass the browser cache and accept cancellation. Receipt availability is not proof of
completion; the feature distinguishes acceptance, uncertain responses, and confirmed cleanup.

Known API error codes retain their safe public messages and request IDs. An unstructured HTTP
failure instead reports its status and a possible web-to-API timeout without displaying its raw
body. Connection and stream failures also use fixed safe messages; transport exception text and
unknown error-code messages never reach the UI.
