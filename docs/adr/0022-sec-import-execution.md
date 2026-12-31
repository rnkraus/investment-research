# ADR-0022 — Execute confirmed SEC imports per filing

**Status:** Implemented for local opt-in P3.1 imports. The default runtime
keeps SEC access disabled. [Step 10](../17-sec-edgar-implementation-plan.md#step-10--stabilization)
records the successful local runtime verification.

**Scope:** Manual SEC imports across filings. The synchronous discovery service
and the [M2 multipart PDF contract](../15-m2-contracts.md) remain unchanged.

## Context

One call to `SecFilingService.resolve_documents` shares a deadline and request
counter across the selection. Each distinct issuer and accession requires a
fresh index. With the default 20 attempts, even a warm metadata cache cannot
resolve 21 filings. History, retries and the 10-second deadline can lower
the practical limit. A larger synchronous budget still ties work to the HTTP
request. A filing count alone cannot guarantee successful resolution.

## Decision

### Accept a bounded selection

FastAPI obtains the workspace from the trusted identity context. Before
any provider access or queued work, validate the entire manifest, reject
empty, malformed, duplicate or contradictory selections and enforce server
limits. Reuse the grouping rules from [block 4.11](../17-sec-edgar-implementation-plan.md#block-411--verify-selected-documents-once-per-filing).
Accept only identifiers for source selection. Derive URLs, archive CIK and filing metadata server-side. Local company choices are separate reviewed metadata.

### Block 5.1 — Contracts and initial local limits

The [import contracts](../../backend/src/investment_research/modules/sec/import_contracts.py)
accept a UUID `request_id` and 1–100 ordered `selections`. Parse the bounded
JSON through `SecImportRequest.from_body`. The future HTTP adapter must also
cap streamed input before buffering. Reject client-supplied scope, download
targets, computed fields and unknown properties. Normalize CIKs and validate
the same groups as synchronous discovery. Preserve zero-based positions,
including interleaved selections and independent issuer checks for joint
filers. The SHA-256 fingerprint covers the version prefix and normalized
ordered selections. With company groups, v2 also covers the reviewed choices
in order, one for each distinct selected CIK. Empty or absent choices keep
the original v1 replay format. Reordering changes the fingerprint. The request UUID
and trusted workspace belong to the replay key.

The [limits](../../backend/src/investment_research/modules/sec/import_limits.py)
are conservative local defaults. Validate them under load before activation.

| Resource | Initial policy and enforcement |
| --- | --- |
| Manifest | 128 KiB and 100 documents. This bounds group and result count while allowing 30 distinct filings. Expose the effective count to the website. |
| Open jobs | Two per workspace across pending, running and retry-wait states. Check replay first, then enforce capacity atomically on admission and recovery. This bounds outstanding selection work to 200 items. |
| Originals | Use the smaller of the configured upload and parser limits (both default to 25 MiB) and remaining job allowance. A 100 MiB aggregate budget permits four default maximum-size originals or many smaller ones. |
| Download | 30 seconds per original including transport retries and admission waits, shortened by remaining execution time. Keep existing connect and read limits. This is separate from filing resolution. |
| Execution | Three automatic attempts per unresolved item, then at most one explicit recovery for eligible failures. Persist charges across filing redelivery. Bound no-progress deferrals within this allowance. Successful siblings stay complete. Broker delivery counters remain separate. |

Reserve bytes under a short job lock before transfer. Count actual streamed
original bytes including failed attempts. Settle each reservation once, releasing
unused capacity. On uncertain consumption charge the outstanding reservation
conservatively. Never restart the allowance on retry. Zero remaining bytes
blocks new downloads, while an existing capture can still be reused. No
network call runs under the lock. Block 5.1 provides the allowance calculation.
PostgreSQL and worker enforcement follow in the persistence and execution blocks.

Keep the internal scoped job separate from the public result. Require one
outcome per ordered selection. Only captured and already-present items carry
document and version IDs. Failed and deferred items carry safe error categories.
Derive counts and status on read. All pending means `PENDING`, remaining
runnable work means `RUNNING`, and only deferred work left means `RETRY_WAIT`.
Terminal outcomes follow the rules below. The [contract tests](../../backend/tests/unit/test_sec_import_contracts.py)
exercise these invariants offline. Format activation follows
[ADR-0024](./0024-sec-html-isolation.md), including the separate transfer diagnostic.

### Persist confirmation

Persist the ordered items, one work record per (issuer CIK, accession) and
their delivery intents in one workspace-scoped PostgreSQL transaction.
Return 202 with an import ID after commit. A scoped request UUID and canonical
ordered selection fingerprint make a lost response replayable. Return the same
job for the same request and reject changed input under that key. Concurrent
submissions must have one canonical effect. This key is separate from document
identity, which [ADR-0023](./0023-sec-document-identity.md) defines.

### Execute and recover

- Extend the [transactional outbox](./0010-transactional-outbox-and-reconciliation.md)
  with a versioned SEC filing job. The current processing and purge jobs cannot
  represent work before capture. Publish scoped IDs and a generation only.
  Keep the existing worker and scheduler. Redis holds transient state.
- Claim one filing under a fenced lease. Verify workspace, current generation,
  remaining items and eligibility from canonical state. Do not hold database
  locks or transactions during SEC calls. Ignore stale or duplicate deliveries.
- Call `resolve_documents` once for that filing's pending selections. Each
  execution gets its own metadata budget of 20 HTTP attempts and 10 seconds
  by default. Check submissions, overlapping history and one fresh index.
  A retry must revalidate pending selections. Never retry by silently
  resetting an exhausted budget within the same execution.
- Download only confirmed originals. Give downloads separate bounded byte,
  time and retry budgets within the remaining worker lease. Every SEC request,
  including retries, shares the existing five-starts-per-second gate and
  cooldown. On gate failure stop external access. Defer throttled work until
  allowed without sleeping through a lease. Bound deferrals and total attempts
  durably. A busy issuer must not monopolize the worker.
- Reserve or reuse each verified source under ADR-0023. Commit each new capture
  independently through the documents service. Atomically link the item,
  provenance, immutable capture and processing intent. Reconcile uncertain
  outcomes through the scoped source binding after a crash. Check the fence
  at commit. A stale delivery must never recreate purged content. Apply
  [ADR-0021](./0021-content-free-capture-replay-retention.md) to replay retention.
- Checkpoint completed items. If the task cannot safely start another download,
  yield remaining work through durable delivery after progress. Bound no-progress
  attempts, including metadata exhaustion, and surface exhausted work for
  explicit recovery. Preserve attempt counters across repair and redelivery.

### Results and failure boundaries

| Condition | Effect |
| --- | --- |
| Invalid envelope, count or conflicting identifiers | Reject the request before creating work. |
| Filing verification fails, including one missing exhibit | Start no new downloads for this group. Keep previously committed items and continue other filings subject to the shared gate. |
| Individual original is invalid or unsupported after verification | Record that item's failure. Continue eligible siblings. |
| Transient outage or rate limit | Record bounded retry state. Respect shared backoff across groups. |
| Processing fails after capture | Report the existing processing state. Do not download the original again. |

Derive progress from scoped item records in original selection order. Show
pending/running, retrying, captured, already present and failed counts. Once
settled, all captured or already present means success, mixed outcomes mean
partial success and no successful items means failure. Capture does not imply
searchability. Keep processing status separate. Only explicitly retry eligible
failed work, never successful siblings. Changed selections require a new
confirmation. Refreshing, polling or closing the website does not submit work.

## Consequences and verification

Independent filing failures are visible and recoverable. This requires durable
pre-capture state, scoped status reads and repair logic. Additional workers
cannot increase the shared SEC request rate. One unusually expensive filing
can still exhaust its own budget.

The activation checks use synthetic transport and real PostgreSQL and Redis.

- Confirm 30 distinct filings with multiple exhibits, one fresh index per
  group without retries, bounded operations, shared admission and ordered results.
- Exercise the exact selection limit and one above it, mixed workspaces, replay
  with different input, concurrent confirmation and a lost HTTP response.
- Fail one index and one download separately. Verify failure boundaries,
  cooldown, attempt exhaustion and selective recovery without duplicate capture.
- Lose broker messages and crash after capture. Redeliver concurrently and
  after purge. Verify fencing, durable progress and one processing intent
  per newly captured document.
