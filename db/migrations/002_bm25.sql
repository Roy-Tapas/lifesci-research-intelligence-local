-- 002_bm25.sql: BM25 index on passage text (pg_textsearch), deferred from 001 (ADR 0006).
-- Needs shared_preload_libraries=pg_textsearch (see compose.yaml).

CREATE EXTENSION IF NOT EXISTS pg_textsearch;

CREATE INDEX passages_text_bm25
    ON knowledge.passages
    USING bm25 (text)
    WITH (text_config = 'english');
