# ADR-0023 — SEC document identity, joint filers and amendments

**Status:** Implemented for local opt-in P3.1 imports. The default runtime
keeps SEC access disabled. [Step 10](../17-sec-edgar-implementation-plan.md#step-10--stabilization)
records the successful local runtime verification.

## Context

The [filing service](../../backend/src/investment_research/modules/sec/application.py)
checks each selection under the requested issuer. In both recorded EDGAR
samples, the Eversource and Connecticut Light & Power indexes for accession
`0000072741-16-000063` had the same 29 filenames, sequences, document types,
archive paths and advertised sizes. The probe checked index metadata only.
Including the issuer in the archive key would duplicate this joint filing.
Using the accession alone would collapse the primary report and its exhibits.
Using a content hash alone would lose independent source provenance.

## Decision

### Separate request, selection and source identities

| Purpose | Key and rule |
| --- | --- |
| Confirmation replay | Workspace, operation and request UUID with the ordered selection fingerprint from [ADR-0022](./0022-sec-import-execution.md). Reject changed input under a used key. |
| Filing verification | Requested normalized issuer CIK and dashed accession. Verify filing date, sequence, exact filename and document type against submissions and the fresh index for each issuer. |
| Retained SEC source | Unique PostgreSQL key `(workspace_id, accession_number, filename)` for the SEC namespace. Use the validated dashed accession and exact case-sensitive filename from the index. |
| Original integrity | Record SHA-256, media type and actual size on the immutable captured original. Equal bytes alone never establish SEC identity. |

Use the trusted workspace. Do not derive issuer identity from the accession
prefix. The server-verified archive CIK locates the file. Neither that CIK
nor sequence, type, URL, ticker, title, period or local company ID enters
the source key. Reject path components and caller-supplied paths. Preserve
the existing strict filename grammar without case folding or URL rewriting.

### Provenance and reuse

Bind a retained source to its exact scoped document and captured version.
Keep accession, filename, sequence, document type, form, filing date,
reported period and acceptance timestamp when available, and verified archive
CIK. Keep issuer-specific metadata on the corresponding verified association.
Keep filing, acceptance, publication, public availability, capture and system
recording times distinct. Preserve unknown values. Never manufacture a
publication instant from a date or import time.

- Verify each requested issuer independently before adding a unique
  source-to-issuer association. A second verified joint filer may reuse the
  same original. Never infer a local company assignment or overwrite reviewed
  assignments. A user-confirmed workspace CIK mapping is explicit authorization
  to initialize untouched documents for that verified issuer. Apply it only
  after verification, including on reuse. A document edit, even an explicit
  removal of all companies, takes precedence. Failure for one issuer must
  not confer access through another.
- On a matching retained source, return the existing capture identifiers
  and actual processing state, including failure or pending processing.
  Do not repeat download, processing or embedding. A new confirmation ID
  still checks the SEC source before invoking capture. The existing
  [M2 rules for intentional independent uploads](../15-m2-contracts.md)
  remain unchanged. Preserve separate captures for different source keys
  and manual uploads even when their bytes match.
- Compare verified identity metadata before reuse. Conflicting sequence,
  type, archive target or incompatible known size requires review. Never
  replace stored provenance on a discrepancy. A metadata-only check cannot
  detect changed bytes of equal size. If another verified download reveals
  different original bytes under the same key, report a source conflict and preserve
  the original and its citations. Any later correction needs an explicitly
  authorized version workflow. P3.1 does not perform automatic updates.

### HTML transfer differences and recovery

For SEC HTML, apply the [capture policy](./0024-sec-html-isolation.md#sec-html-capture-policy)
to distinguish transfer metadata from original integrity. Keep the existing
source key and metadata checks. Reuse an existing verified capture without
downloading it for comparison. Record the policy version on first capture.

If recovery independently obtains another transfer for the same key, first
reconcile any uncertain commit under the existing source fence. Compare
only independently validated originals under the same policy version:

- Equal original sizes and SHA-256 values allow reuse even when a delivery
  script changed the transfer size or digest. Keep first-capture provenance
  intact. Do not schedule another processing run or reset charged bytes.
- Different original sizes or digests, including same-length edits, are
  source conflicts. An unknown or incompatible policy version requires
  review. Never silently reinterpret existing bytes under a newer rule.
- Invalid transfers cannot establish equivalence or replace a retained
  source. Settle the attempt and preserve the existing version and citations.

PDF and manual upload identity rules are unchanged.

### Concurrency and deletion

Reserve the scoped source atomically before downloading. Enforce uniqueness
in PostgreSQL across jobs and issuers. A competing worker waits through
bounded durable rescheduling or uses the committed winner. A reservation
alone cannot report success. Use a generation-fenced claim for recovery
without holding locks over network calls. Recheck ownership, workspace and
deletion state at commit. Commit source binding, issuer association, item
outcome, document capture and processing intent together through the existing
service boundaries. After an uncertain commit, reconcile ownership before
retry or exact-object compensation. Never publish duplicate processing intent.

During deletion, exclude the source from reuse and block replacement.
Fence outstanding work before releasing the key. Purge source bindings,
issuer associations and source-bearing job data under
[ADR-0019](./0019-permanent-local-document-deletion.md). Retain only
[content-free replay protection](./0021-content-free-capture-replay-retention.md)
for affected keys. A delayed worker or replay must never restore a deleted
original. After completed purge, a fresh explicit confirmation with a new
key can import it again.

### Amendments

The five base forms remain the entire P3.1 discovery scope. Continue to
exclude `10-K/A`, `10-Q/A`, `8-K/A`, `20-F/A` and `6-K/A`. Never strip
`/A` or map an amendment onto an existing base filing. If separately
approved later, capture a distinct accession as a separate source even
when the period and filename match. An amendment may cover only part of
a filing. Preserve the original and its evidence. Require verified linkage
before recording an amendment relationship. Do not infer supersession from
issuer, form and period alone.

## Step 5 verification gate

Use synthetic metadata and originals with real scoped PostgreSQL constraints.

| Scenario | Required outcome |
| --- | --- |
| Same request replay, then new confirmation of the same source | Same capture, one processing intent, no second download on reuse |
| Primary and two exhibits, including two distinct filenames of one exhibit type | Independent sources for distinct filenames |
| Two verified joint issuers in concurrent jobs | One retained source and capture, two verified issuer links and ordered item results |
| Unverified joint issuer or conflicting metadata | No new association or overwrite |
| Same filename in another accession, identical manual upload or another workspace | Independent scoped originals, no foreign identifiers exposed |
| Stale claim, lost commit response or worker crash | One canonical capture and recoverable progress |
| Changed bytes observed under one key | Explicit conflict, immutable original and citations preserved |
| Deletion racing reuse, late retry and fresh post-purge confirmation | No resurrection by old work, new import only after fresh confirmation |
| All five amendment forms | Excluded from discovery and rejected as base selections |
