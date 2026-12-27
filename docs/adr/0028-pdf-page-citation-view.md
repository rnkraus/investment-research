# ADR-0028 — Marked PDF citations on a page image

**Status:** Proposed on 2026-12-27. The owner approved building the delivery path through
the worker and Redis on the same day. It is off by default. The source viewer
shows the result if the API delivers one. Activation needs separate approval.

## Context

A PDF citation opens the original at the cited page and shows the exact text beside it.
The reader must find the passage on the page. Text sources already show a mark.
[ADR-0027](./0027-pdfium-as-single-pdf-library.md) proposes PDFium, which can render a
page and return character positions.

Stored PDF evidence has a page number and exact text but no coordinates. Existing spans
came from pypdf, whose spacing differs from PDFium.
[ADR-0006](./0006-credential-free-parser-runtime.md) allows only the worker to call the
parser, so the API cannot request an image directly.

## Decision drivers

- never mark a wrong or partial passage;
- unchanged stored evidence and historical citations;
- no new route from the API to untrusted native parsing;
- immediate denial after deletion and no lasting copy of page images;
- the original PDF stays available when an image is missing.

## Matching rule

The parser compares visible characters and ignores whitespace. A match must begin and
end at whitespace or the page edge. "500" therefore does not match inside "1,500" or
"(500)". The parser returns regions only if the passage occurs exactly once and every
character has a visible position. Otherwise it returns the page without a mark and
reports `NOT_FOUND` or `AMBIGUOUS`.

An offline check used the saved pypdf blocks and PDFium text of 124 PDFs. It covers all
possible citation units, not only those cited in answers.

| Rule | Found once | Repeated | Not found |
|---|---:|---:|---:|
| Same words, any whitespace | 25,493 (78.7%) | 2,205 (6.8%) | 4,680 (14.5%) |
| Same visible characters | 28,849 (89.1%) | 2,426 (7.5%) | 1,103 (3.4%) |
| Same visible characters, free edges | 29,204 (90.2%) | 2,008 (6.2%) | 1,166 (3.6%) |

Most repeated units have fewer than 30 characters. Text next to the passage resolved
about 3 percentage points more under the second rule. It is not used, to keep the
request small and the rule simple.

In the archive sample, all four misses were pypdf passages that include a slide footer
or page number in another reading order. Passages stored from PDFium text would not
have this difference.

A mark shows where the stored words appear. It is not evidence and does not validate
a claim.

## Delivery options

1. **Worker renders on demand, with a short-lived copy in Redis.** Proposed. The API
   authorizes the span and queues an ID-only job. The worker authorizes it again, reads
   the original, calls the parser and stores the result with an expiry. It needs no
   migration and leaves no permanent copy.
2. **Worker renders on demand, with a derived object in S3.** It survives a restart and
   has no tight size limit. It needs a manifest, retention and extra steps in
   [permanent deletion](./0019-permanent-local-document-deletion.md).
3. **Render every page during ingestion.** Rejected. Most of the images would never
   be opened, and existing documents would need reprocessing.
4. **Render in the browser with pdf.js.** Rejected for now. It adds a second PDF engine
   and a frontend dependency. The worker would still have to deliver the positions.
5. **Connect the API to the parser.** Rejected because it contradicts ADR-0006.

## Proposed decision

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as API
    participant R as Redis
    participant W as Worker
    participant P as Isolated parser
    B->>A: Open citation
    A-->>B: Original PDF and exact text, as today
    B->>A: Request page view
    A->>A: Authorize span
    A->>R: Queue IDs only
    W->>W: Authorize again, read original
    W->>P: Passage, page and PDF bytes
    P-->>W: PNG and regions
    W->>R: Store with expiry
    B->>A: Poll
    A->>A: Authorize span again
    A-->>B: Image and regions, or keep the PDF
```

- Show the existing PDF view at once. Replace it only when a valid image with a mark
  arrives, and not while the reader works in the PDF. Keep a control that switches
  between both. A page without a mark keeps the PDF, which can be searched and zoomed.
- Bind the stored result to workspace, version, span and renderer profile. Check
  authorization on every read. Historical answers use their own authorized route under
  [ADR-0020](./0020-retained-answer-historical-source-access.md).
- Redis holds 128 MB, never evicts and also carries the job queue. The size, count
  and lifetime of stored views are limited. A view above the limit is dropped
  and the PDF stays. The limits are 2 MiB per stored view and eight views, so
  at most 16 MiB. The largest image in the check took 875 KiB, or 1.2 MiB as base64.
- A job carries the canonical span ID. References to private answers stay in the API,
  so the worker checks workspace, lifecycle and version but not the answer link.
- Purged sources are denied at once. A stored copy may remain until it expires. The
  expiry must be at most ten minutes. Redis persistence is off.
- Draw marks as separate elements above the unchanged image.
- Keep the feature off by default. It also requires pypdfium2 in the parser image.

## Implemented so far

`POST /internal/v1/page-view` on the private parser accepts one passage and one
original. It renders in a separate child with the existing time, concurrency and
256 MiB limits. The longest side is at most 1,600 pixels. The worker client validates
size, page, regions and the PNG header. The service rejects the request while
pypdfium2 5.16.1 is missing.

`INVESTMENT_RESEARCH_PDF_PAGE_VIEW` enables delivery in the API and worker. The default
is `false`. The API then reports `UNAVAILABLE` and the worker registers no task.

`POST /api/v1/evidence-spans/{id}/page-view` authorizes the citation, queues a job if
needed and returns the state. The client repeats the same call while it is `PENDING`.

| State | Meaning |
|---|---|
| `READY` | The response contains the image and any regions. |
| `PENDING` | A job is queued or running. |
| `UNAVAILABLE` | Disabled, unsupported, failed or no free slot. Keep the PDF. |

| Stored slot | Lifetime |
|---|---:|
| Waiting for the worker | 120 s |
| Rendering | 60 s |
| Ready | 600 s |
| Failed | 30 s |

A new request may replace the oldest finished slot but never a waiting one. This also
limits queued jobs to eight. Queued jobs expire after 120 seconds and are not retried.
The worker checks eligibility again after rendering, before it stores the image.
Expiry is the only cleanup.

The source page and the preview beside an answer use the same component. It asks every
1.5 seconds, at most 40 times. Any error keeps the PDF.

## Gates before activation

1. The [page view check](../../backend/scripts/pdf_page_view_trial.py) passes with the
   real library on synthetic PDFs and a reviewed archive sample. Both passed
   on 2026-12-27.
2. The real parser service handles concurrent requests within its memory limit.
3. Unit tests cover stale, deleted and foreign-workspace spans and a full store. The
   [store check](../../backend/scripts/page_view_store_check.py) covers replacement and
   expiry times on a real Redis. It passed on 2026-12-27.
4. The [browser test](../../frontend/e2e/pdf-page-view.spec.ts) verifies the marked
   passage with a mocked API. It passed on 2026-12-27. A run with the real renderer
   is open.

## Consequences

Readers can check a claim at a glance. About one in ten possible citation units stays
unmarked. Rendering shares parser capacity and the queue with ingestion, so an image
may arrive late or not at all. The worker runs one task at a time, so a view waits
behind a running import. A separate queue would be the next step if this matters. A screen reader still needs the exact text beside the
image.

## Reconsideration triggers

Reconsider option 2 if page images become evidence for OCR or charts, because evidence
needs a durable copy with provenance. Reconsider the matching rule if evidence spans
later store PDFium positions.
