-- 004_indexes.sql: retrieval indexes not created by 001-003.
-- The BM25 index on passage text already exists (002_bm25.sql), so it is not repeated here.

CREATE INDEX passages_embedding_hnsw
    ON knowledge.passages
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

CREATE INDEX passages_fts_gin
    ON knowledge.passages
    USING gin (fts);

CREATE INDEX documents_pub_year_idx
    ON knowledge.documents (pub_year);

ANALYZE knowledge.documents;
ANALYZE knowledge.passages;
