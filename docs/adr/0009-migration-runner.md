# 0009: Migration runner in `packages/retrieval`, with checksums

## Status

Accepted

## Date

2026-12-19

## Context

The schema in `db/migrations/` must be applied the same way locally and later on Cloud SQL, and a file that was already applied must not silently change. `core` may not import a database driver ([ADR 0008](0008-ports-and-adapters.md)), so the runner cannot live there.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Own small runner** | About 100 lines, no new tool, fits the plain-SQL files | Features such as down-migrations are not available |
| **Alembic / Flyway** | Mature | Heavier than the need; Alembic expects a Python model of the schema |
| **Runner in `core`** | Matches the first plan | Breaks ADR 0008 |

## Decision

`retrieval.migrate` (`python -m retrieval.migrate`) applies `db/migrations/*.sql` in filename order. Each file runs in its own transaction together with its `public.schema_migrations` row (name, SHA-256 checksum), so a failure leaves nothing behind. Applied files are skipped; an applied file whose checksum changed stops the run with `MigrationChecksumError`. A Postgres advisory lock serializes concurrent runners. Migration files must not contain `BEGIN`/`COMMIT`. There are no down-migrations: fix forward with a new file. `DATABASE_URL` comes from the environment, loaded from `.env`.

`002_bm25.sql` creates the `pg_textsearch` extension and the BM25 index on `knowledge.passages.text`.

## Consequences

### Positive

- Re-running is safe, and edits to applied files are caught.

### Negative

- Changing an applied file means adding a new migration, even for a comment.

### Risks

- `CREATE INDEX CONCURRENTLY` cannot run inside the transaction. Mitigation: not needed while the corpus is loaded after the index exists or is small; revisit for large live tables.
- `pg_textsearch` is a preview extension and needs `shared_preload_libraries`. Mitigation: the fallback is the generated `fts` column ([ADR 0003](0003-build-retrieval-vs-vertex-ai-search.md)).

## Evidence (fill in later)

- `tests/test_migrate.py` runs against a throwaway database on the local compose Postgres.

## Revisit when

- A migration needs to run outside a transaction, or down-migrations are needed.
