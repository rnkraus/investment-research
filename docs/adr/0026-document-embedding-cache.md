# ADR-0026 — Document embedding reuse within one archive version

**Status:** Accepted for gated implementation and synthetic verification in P3.1A.19.
Live evaluation, local archive migration and product activation remain separate decisions.

## Context and options

The PDF comparison reused input vectors within a run and retained only rankings.
An identical passage could incur another charge during later indexing. Ranking files
cannot reconstruct its original values. A local file would require its own purge
protocol. Workspace-wide deduplication would complicate deletion of shared content.
Use PostgreSQL to retain derived vectors under their owning version. Keep the
existing search index and provider boundaries.

## Decision

- Migration 0044 adds an empty table with a cascading composite foreign key to
  the workspace and immutable document version. Do not backfill. Pending deletion
  denies reads and writes immediately. Physical version purge removes all profiles
  and runs for that version. Apply the existing sensitive backup policy.
- Derive the scoped key from the exact UTF-8 input bytes and a versioned prefix
  containing document input policy, provider, model, dimension and embedding
  configuration. Bump the configuration for a changed model revision or encoding.
  Never share across document versions, even for identical text. Never cache
  query embeddings. Keep input text, titles and citation handles out of the table.
- Resolve the version from a trusted workspace and processing run for each read
  and write. Lock the active document during each short transaction. Require an
  active chunk set for a comparison or a matching, unexpired lease and profile
  for indexing. This permits inactive replacement chunks under their own lease.
  Run external calls between transactions.
- Store 1,536 raw big-endian binary64 values and a 32-byte checksum bound to
  workspace, version, input key and vector bytes. Keep cosine normalization local
  to the benchmark. Reject invalid size, nonfinite or zero norm, mismatched data
  and stale scope. Stop on storage failure to avoid unplanned paid fallback.
- Reserve and bill only the missing distinct inputs of each bounded batch.
  Restore the current request order and IDs. A hit grants no authority to publish.
  Rebuild vector IDs and metadata, upsert and check visibility as usual. Preserve
  all source, citation, promotion and deletion checks.

## Consequences and verification

Each entry adds 12,320 payload bytes plus key, index and database overhead.
Concurrent misses or a crash after a billed call and before persistence may still
cost another call. Conflicting inserts preserve the first row. Keep budgets and
cost previews conservative. Downgrade discards the rebuildable cache only.

Synthetic tests cover exact input/profile changes, duplicates, partial hits,
provider response order, restart, comparison-to-index reuse, stale leases,
tenant and source isolation, checksum errors and pending and completed purge.
Review space growth, retention, billed misses and runtime before deployment.
Changing dimensions requires a new payload format and schema check.
