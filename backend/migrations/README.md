# Database Migrations

Alembic owns every PostgreSQL schema change. Application startup must never call
`Base.metadata.create_all()` or mutate the schema implicitly.

## Structure

```text
backend/
├── alembic.ini
└── migrations/
    ├── env.py
    ├── script.py.mako
    └── versions/
        ├── 0001_m0_0_schema.py
        ├── ...
        ├── 0025_purge_attempts.py
        └── 0026_purge_start.py
```

| Path | Responsibility |
| --- | --- |
| `../alembic.ini` | Locates this directory and configures migration logging. |
| `env.py` | Loads validated settings and the complete application-owned metadata. |
| `script.py.mako` | Provides the typed template for later revisions. |
| `versions/` | Stores the immutable, ordered schema history. |

## Runtime flow

```mermaid
flowchart LR
    COMMAND[Alembic command] --> CONFIG[alembic.ini]
    CONFIG --> ENV[env.py]
    ENV --> SETTINGS[Validated database URL]
    ENV --> META[All module mappings]
    ENV --> REVISION[Ordered revision files]
    REVISION --> DB[(PostgreSQL schema)]
```

For local development, the database URL is derived from the root `.env` PostgreSQL values. An
explicit `INVESTMENT_RESEARCH_DATABASE_URL` overrides that file for CI and isolated tooling. The URL
must not be written to `alembic.ini`, revision files, logs, examples, or committed environment files.

## Apply and verify

From `backend/`, with the local PostgreSQL service running and the database URL configured:

```shell
uv run alembic -c alembic.ini upgrade head
uv run alembic -c alembic.ini check
uv run alembic -c alembic.ini current
```

`upgrade head` applies every missing revision. `check` fails when current SQLAlchemy mappings would
produce new migration operations. `current` reports the revision recorded in PostgreSQL.

To inspect SQL without connecting to PostgreSQL:

```shell
uv run alembic -c alembic.ini upgrade head --sql
```

Offline output can contain schema details and should be reviewed rather than committed as a build
artifact.

## Revision rules

- Generate a proposal with Alembic, then review every operation before committing it.
- Keep old revision files independent of current ORM models and application services.
- Use deterministic names for constraints and indexes.
- Preserve workspace boundaries in every cross-table relationship.
- Put irreversible data transformations behind an explicit backup and rollout plan.
- Test upgrade, drift detection, constraints, and rollback against PostgreSQL.
- Never use `create_all()` as a migration shortcut.

Autogeneration does not detect expression changes to CHECK constraints with unchanged names.
Review and write those operations explicitly, then test their upgrade and downgrade behavior
against PostgreSQL; a passing `alembic check` alone is insufficient for this case.
See [Alembic's CHECK-constraint detection limits](https://alembic.sqlalchemy.org/en/latest/autogenerate.html#detecting-check-constraints).
Revision `0009_m1_5_reranking_operations` uses this approach to admit research-owned reranking
records. Downgrade refuses to discard that operation kind while its accounting records exist.

The initial revision also installs PostgreSQL triggers that reject updates and deletes for
`document_versions` and `original_artifacts`. Corrections create a new document version instead of
rewriting preserved source history.

Revision `0010_permanent_document_deletion` records irreversible local intent and detached
content-free accounting. Revision `0011_document_purge_guards` keeps immutable updates forbidden
but permits delete-only cleanup for the same pending document and deletion receipt. It adds
source/research write guards and shared document locks, preventing new derived content or answers
after canonical exclusion. The deferred current-version FK uses `NO ACTION` rather than
non-deferrable `RESTRICT` enforcement so both sides can be removed atomically. These migrations
do not themselves delete archive content or activate a public endpoint. See
[ADR-0019](../../docs/adr/0019-permanent-local-document-deletion.md).

Revision `0019_archive_query_embedding` admits workspace-owned archive embedding operations in
the existing ledger. It changes two check constraints and preserves historical records.
Downgrade refuses to discard the operation kind while archive embedding records exist.

Revisions `0020_document_source_attribution` and `0021_source_attribution_edits` add optional
source attribution and store owner corrections separately from the captured versions. Revision
`0022_query_planning` admits query-planning operations to the provider cost ledger. Revision
`0023_source_username` renames the username column in both attribution tables and preserves
the existing values. Its downgrade restores the prior column name.

Revision `0024_purge_outbox` binds new purge events to existing workspace-scoped deletion
receipts. Upgrade leaves earlier receipts and processing events unchanged. It neither creates
jobs for historical requests nor contacts the broker. Downgrade refuses to discard purge events,
including cancelled history. Run the normal Alembic upgrade before starting the new API and worker.

Revision `0025_purge_attempts` tracks cleanup starts and a single pending manual retry for each
new deletion. Existing receipts retain their previous behavior because their historical attempt
counts are unknown. Downgrade refuses to drop the table while any attempt record exists.

Revision `0026_purge_start` records the latest cleanup start in the same transaction as the
attempt counter. Existing rows keep a null timestamp. A positive count without a known start
time cannot authorize automatic recovery. Downgrade refuses to discard recorded start times.
