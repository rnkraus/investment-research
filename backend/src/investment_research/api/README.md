# API Boundary

This directory owns HTTP-facing concerns. It translates between FastAPI requests and typed application operations without becoming the owner of business rules or persistence.

## Contents

| Path              | Responsibility                                                                     |
| ----------------- | ---------------------------------------------------------------------------------- |
| `contracts.py`    | Strict request, result, error, evidence, and versioned stream-event schemas.       |
| `dependencies.py` | Exposes application services and the server-resolved workspace context to routes.  |
| `errors.py`       | Serializes expected failures and validation errors without exposing private input. |
| `middleware.py`   | Rejects oversized or ambiguously framed request bodies before multipart parsing.   |
| `openapi.py`      | Registers public Pydantic contracts in the generated OpenAPI document.             |
| `routes/`         | Thin HTTP endpoint modules.                                                        |

## Request boundary

```mermaid
flowchart LR
    CLIENT[Frontend client] --> LIMIT[Request-body limit]
    LIMIT --> ROUTE[FastAPI route]
    ROUTE --> DEP[Server-owned dependencies]
    DEP --> CONTEXT[Workspace context]
    ROUTE --> SERVICE[Typed application service]
    SERVICE --> RESULT[Typed result]
    RESULT --> ROUTE
    ROUTE --> ERROR[Safe error translation]
    ROUTE --> CLIENT
    ERROR --> CLIENT
```

Client-supplied identifiers are untrusted. In particular, `workspace_id` is not accepted as authorization proof; routes obtain workspace scope through `WorkspaceContextDependency`. Error responses expose stable codes and safe summaries rather than internal details.

The processing-status route accepts only a processing-run UUID and delegates to
`GetProcessingRunService`. That service opens a fresh read session and applies the same trusted
workspace boundary as the worker's repository operations. The API never starts parsing, shares a
worker session, or exposes processing configuration and exception details. Unknown and foreign run
identifiers are intentionally indistinguishable.

The transport-wide body limit includes a small allowance for multipart framing and rejects excessive
declared or streamed bytes before endpoint execution. The document capture service independently
enforces the configured canonical-byte limit. The multipart route validates PDF filename, media
type, signature, and metadata. The separate JSON route validates bounded English pasted text,
rejects unknown fields, and delegates exact newline and UTF-8 normalization to the application
service. The middleware is an early resource guard, not a replacement for application validation.

Research requests default to the current eligible archive state. Historical `PUBLIC_KNOWLEDGE` and `PERSONAL_ARCHIVE` requests require an explicit cutoff, while `CURRENT` requests must not provide one. The API boundary rejects inconsistent combinations before invoking an application service.

The research route maps its JSON body to `ResearchRetrievalInput` and calls
`AnswerResearchRequestService`. The stream can publish observed progress and selected source
context before validation. Only validated statements and citations are serialized as
`answer.statement` and `answer.citation` events, followed by one terminal event. Local rejection
diagnostics, when enabled, are delivered in the failure event and labeled as unvalidated. A
read-only endpoint advertises the available answer and evidence-check models. Research requests
accept allowlisted model identifiers, with provider credentials kept server-side.

The evidence-span route accepts only a citation UUID and resolves it through the trusted workspace
context. The application rechecks that the span belongs to the current version of an active
document and is linked to a validated statement in a streamed answer. Unknown, foreign, stale, and
unlinked identifiers share one `404 NOT_FOUND` response. The result contains the canonical
block-relative character range, exact text, and hash plus one required discriminated locator: a
physical `PDF_PAGE`, a `PDF_IMAGE_REGION` whose text was read from an image on that page, or an
absolute `TEXT_PASSAGE` range. Its protected
`/sources/{evidence_span_id}` viewer
URL contains no exact text, storage key, or direct object-storage location. Storage keys and
filesystem paths never cross the API boundary.

See the [route guide](./routes/README.md) for the current transport and the
[M1 contracts](../../../../docs/11-m1-contracts.md#3-capture-and-original-access) for its baseline.
