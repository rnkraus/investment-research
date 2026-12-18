# ADR-0022 — Execute confirmed SEC imports per filing

**Status:** Proposed for P3.1 Step 5. No runtime changes in block 4.13.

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
Accept identifiers only. Derive URLs, archive CIK and metadata server-side.

Start with a proposed limit of 100 selected documents per import.
One count bounds both filing groups and result cardinality
while allowing a 30-filing selection. Expose the effective limit to the UI
and test its boundary before activation. Keep the existing per-original size
limit and bound actual streamed bytes. Fix the aggregate byte allowance,
queue capacity and download deadlines in Step 5 before enabling downloads.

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
