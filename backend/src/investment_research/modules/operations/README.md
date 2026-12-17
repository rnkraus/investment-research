# Operations

This module owns the provider-neutral boundaries for canonical provider-operation accounting and
optional operational tracing. PostgreSQL records each accounted provider operation and its bounded
usage; traces add diagnostic context but never replace that canonical record.

## Contents

| File             | Responsibility                                                                 |
| ---------------- | ------------------------------------------------------------------------------ |
| `__init__.py`    | Marks the application-owned operations package.                                |
| `application.py` | Reserves monthly budget/request quota and finalizes usage in short transactions. |
| `domain.py`      | Defines provider-operation kinds, lifecycle rules, usage, and safe failures.   |
| `ports.py`       | Defines the canonical repository and optional tracing contracts.               |
| `persistence.py` | Maps provider operations to PostgreSQL and implements workspace-scoped access. |

## Dependency direction

```mermaid
flowchart LR
    SERVICE[Application service] --> REPOSITORY[ProviderOperationRepository]
    REPOSITORY --> DATABASE[(PostgreSQL)]
    SERVICE --> TRACER[OperationTracer]
    NOOP[No-op adapter] -. implements .-> TRACER
    OTEL[OpenTelemetry adapter] -. implements .-> TRACER
    OTEL -. optional export .-> OBS[Tracing provider]
```

## Provider-operation lifecycle

```mermaid
flowchart LR
    REQUEST[Bounded operation] --> POLICY[Validate scope and required quota policy]
    POLICY --> LOCK[Lock workspace budget and quota]
    LOCK --> SUM[Sum UTC-month actual cost and active reservations]
    SUM -->|fits| KIND{Reranking?}
    SUM -->|exceeds| REJECT[Reject before provider call]
    KIND -->|no| RESERVE[Commit STARTED with reserved cost]
    KIND -->|yes| QUOTA[Count all reserved reranking attempts this UTC month]
    QUOTA -->|below explicit limit| RESERVE
    QUOTA -->|exhausted| REJECT
    RESERVE --> CALL[Call external provider outside transaction]
    CALL -->|valid result| SUCCESS[Finalize SUCCEEDED with actual usage]
    CALL -->|safe classified error| FAILURE[Finalize FAILED]
    RESERVE --> BUDGET[Count active reservation toward budget]
    SUCCESS --> BUDGET
    FAILURE --> BUDGET
```

Most operations belong to exactly one research request or processing run. Both
`ARCHIVE_QUERY_EMBEDDING` and `FOLLOW_UP_REWRITE` belong directly to the workspace without a
request or run foreign key. Each uses the same combined monthly budget and carries only a correlation identifier
and content-free accounting metadata. The repository requires a
`WorkspaceContext`, and PostgreSQL composite foreign keys reject cross-workspace relationships even if
application code is wrong. Repositories participate in the caller's transaction and never commit
independently. A workspace-scoped PostgreSQL transaction lock makes the combined monthly check and
reservation safe under concurrency without blocking unrelated workspaces.

Migration `0029_follow_up_rewrite` adds a partial unique index on workspace and correlation
for rewrites. The reservation service checks all months under the workspace budget lock.
A committed attempt blocks further dispatch even after failure or interrupted settlement.
Downgrading requires a ledger without rewrite rows.

Permanent document deletion detaches affected operation owners using `owner_deleted = true` and
null request/run foreign keys. The content-free ledger remains in monthly budget and quota totals.
An already running provider call may finalize its original reservation after deletion, but cannot
reattach the removed owner. All other immutable operation identities and reservation bounds are
still checked; see [ADR-0019](../../../../../docs/adr/0019-permanent-local-document-deletion.md).

Provider-operation records and traces may contain identifiers, configuration versions, unit counts,
costs, durations, trace IDs, and safe error categories. They must not contain document text, user
questions, prompts, generated answers, credentials, complete URLs, or provider error messages.
`ProviderUsage` is the shared immutable input/output-unit result returned by provider adapters; it
contains no SDK object or raw request or response content.

The canonical ledger, atomic reservation, safe finalization services, usage-bearing provider result
contracts, and content-safe in-process OpenTelemetry adapter are present. The adapter produces W3C
trace IDs without an exporter and degrades to no-op behavior when tracing fails. M1 query embedding,
document embedding, answer generation, and statement support use the complete
reserve-call-finalize path. The operations service derives each approved provider span name from
the typed operation kind, so callers cannot introduce arbitrary or misspelled names. Every
application-owned retry creates a separate canonical operation. Unknown failure usage
conservatively consumes the full reservation.

M1.5 additionally prepares research-owned `RERANKING` records and the `search.rerank` span.
For this operation, input units are provider-reported reranking units, not OpenAI tokens; output
units are zero. Zero-priced operations still retain their usage in the canonical ledger.
Every result must stay within both declared input/output-unit ceilings and its cost reservation.
Unit ceilings are enforced independently of price, including zero rates and rounded costs.
Exceeding either ceiling is a non-retriable contract failure and conservatively consumes the
reservation without recording untrustworthy usage.

Migration `0009_m1_5_reranking_operations` extends the named operation and ownership checks.
It preserves historical accounting records; downgrade refuses to remove the operation kind while
reranking records exist. The existing monthly workspace budget is unchanged.

`ReserveProviderOperationService` requires an explicit `RerankingRequestQuotaPolicy` for reranking
and checks it under the existing workspace budget lock before committing `STARTED`. The policy
accepts a local ceiling of 0–500 requests per workspace and UTC month; zero disables admission,
and there is no implicit 500-request default. Every reserved reranking attempt counts, including
failed/unknown-usage and still-active attempts. Changing keys, providers, or configuration versions
does not reset the count. A rejected reservation creates no operation and makes no provider call.
The repository reads the canonical ledger, so process restarts do not erase consumption.

This is a local application safeguard, not Pinecone's account-wide quota or a statement of free
allowance remaining. Runtime wiring, the verified account/month allowance, and a live pricing
policy remain pending. No new table, migration, provider call, or credential is needed for counting.
