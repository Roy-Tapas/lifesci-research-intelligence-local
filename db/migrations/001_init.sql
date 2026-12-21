-- 001_init.sql: initial schema for LifeSci Research Intelligence.
-- Applied by retrieval.migrate, which wraps each file in its own transaction:
-- do not add BEGIN or COMMIT here.
-- See docs/adr/0006-knowledge-app-schemas-embedding-1536.md.
--
-- No secondary indexes: Phase 4 adds them after the corpus is loaded. Postgres
-- still creates the indexes that back PRIMARY KEY and UNIQUE constraints.
-- No roles or grants: they belong with infrastructure setup.

CREATE EXTENSION IF NOT EXISTS vector;
-- pg_textsearch is a preview extension and nothing here needs it. It is created
-- by the Phase 4 index migration, so that its availability cannot block this
-- schema (ADR 0006).

-- knowledge: the corpus. Written by ingestion, read-only for MCP.

CREATE SCHEMA knowledge;

CREATE TABLE knowledge.documents (
    document_id   text        PRIMARY KEY CHECK (document_id ~ '^PMC[0-9]+$'),
    version       text        NOT NULL,  -- article version: ArticleMetadata.version
    doi           text,
    title         text        NOT NULL,
    journal       text,
    pub_year      integer,
    study_type    text,
    license       text        NOT NULL,
    source_url    text        NOT NULL,
    raw_uri       text        NOT NULL,
    checksum      text        NOT NULL,
    pipeline_ver  text        NOT NULL,
    ingested_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE knowledge.passages (
    passage_id   bigserial    PRIMARY KEY,
    document_id  text         NOT NULL
                 REFERENCES knowledge.documents (document_id) ON DELETE CASCADE,
    section      text         NOT NULL,
    parent_key   text,
    ordinal      integer      NOT NULL CHECK (ordinal >= 0),
    text         text         NOT NULL CHECK (char_length(text) <= 4000),
    token_count  integer      NOT NULL CHECK (token_count > 0),
    -- Both are null until the passage has been embedded.
    embedding    vector(1536),
    embed_model  text,
    chunk_ver    text         NOT NULL,
    fts          tsvector     GENERATED ALWAYS AS
                 (to_tsvector('english'::regconfig, text)) STORED,
    UNIQUE (document_id, section, ordinal, chunk_ver),
    CHECK ((embedding IS NULL) = (embed_model IS NULL))
);

CREATE TABLE knowledge.synonyms (
    term       text NOT NULL,
    canonical  text NOT NULL,
    source     text NOT NULL CHECK (source IN ('manual', 'mesh')),
    PRIMARY KEY (term, canonical, source)
);

CREATE TABLE knowledge.rejections (
    rejection_id  bigserial   PRIMARY KEY,
    -- No foreign key: a rejected document is not in knowledge.documents,
    -- and its ID may be missing or malformed.
    document_id   text,
    raw_uri       text,
    checksum      text,
    stage         text        NOT NULL,
    reason        text        NOT NULL,
    pipeline_ver  text        NOT NULL,
    rejected_at   timestamptz NOT NULL DEFAULT now()
);

-- app: users, conversations, runs and controls. Owned by the API.

CREATE SCHEMA app;

CREATE TABLE app.users (
    user_id     text        PRIMARY KEY,  -- verified IAP `sub` (ADR 0005)
    email       text        NOT NULL,     -- display and audit only
    role        text        NOT NULL DEFAULT 'reader',
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.sessions (
    session_id  uuid        PRIMARY KEY,
    user_id     text        NOT NULL REFERENCES app.users (user_id),
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.runs (
    run_id           uuid          PRIMARY KEY,
    session_id       uuid          NOT NULL
                     REFERENCES app.sessions (session_id) ON DELETE CASCADE,
    idempotency_key  text          NOT NULL
                     CHECK (char_length(idempotency_key) BETWEEN 8 AND 64),
    mode             text          NOT NULL CHECK (mode IN ('baseline', 'agentic')),
    -- SHA-256 (hex) of the question, to detect key reuse with different content.
    content_sha256   text          NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    -- Values of core.contracts.RunStatus.
    status           text          NOT NULL DEFAULT 'queued'
                     CHECK (status IN ('queued', 'running', 'succeeded',
                                       'failed', 'blocked', 'abstained')),
    -- True once gate G5 has given a verdict. Only a screened run can be claimed.
    screened         boolean       NOT NULL DEFAULT false,
    attempts         integer       NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    -- Held only while the run is running. A new token is issued on every claim.
    lease_token      uuid,
    lease_expires_at timestamptz,
    tokens           bigint        NOT NULL DEFAULT 0 CHECK (tokens >= 0),
    est_cost_usd     numeric(12,6) NOT NULL DEFAULT 0
                     CHECK (est_cost_usd >= 0 AND est_cost_usd <> 'NaN'),
    created_at       timestamptz   NOT NULL DEFAULT now(),
    started_at       timestamptz,
    finished_at      timestamptz,
    CHECK ((status = 'running') = (lease_token IS NOT NULL)),
    CHECK ((lease_token IS NULL) = (lease_expires_at IS NULL)),
    CHECK (status <> 'running' OR screened),
    UNIQUE (session_id, idempotency_key),
    -- Target for the composite foreign key on app.messages.
    UNIQUE (run_id, session_id)
);

CREATE TABLE app.messages (
    message_id  bigserial   PRIMARY KEY,
    session_id  uuid        NOT NULL
                REFERENCES app.sessions (session_id) ON DELETE CASCADE,
    run_id      uuid        NOT NULL,
    role        text        NOT NULL CHECK (role IN ('user', 'assistant')),
    content     text        NOT NULL
                CHECK (role <> 'user' OR char_length(content) BETWEEN 1 AND 2000),
    -- Serialized core.contracts.ResearchResult: the validated result that was released.
    result      jsonb       CHECK ((role = 'assistant') = (result IS NOT NULL)),
    created_at  timestamptz NOT NULL DEFAULT now(),
    -- A message cannot point at another session's run.
    FOREIGN KEY (run_id, session_id)
        REFERENCES app.runs (run_id, session_id) ON DELETE CASCADE,
    UNIQUE (run_id, role),
    -- Target for the composite foreign key on app.summaries.
    UNIQUE (message_id, session_id)
);

CREATE TABLE app.summaries (
    summary_id          bigserial   PRIMARY KEY,
    session_id          uuid        NOT NULL
                        REFERENCES app.sessions (session_id) ON DELETE CASCADE,
    content             text        NOT NULL,
    through_message_id  bigint      NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    -- A summary cannot point at another session's message.
    FOREIGN KEY (through_message_id, session_id)
        REFERENCES app.messages (message_id, session_id) ON DELETE CASCADE
);

CREATE TABLE app.run_events (
    run_id  uuid    NOT NULL REFERENCES app.runs (run_id) ON DELETE CASCADE,
    seq     integer NOT NULL CHECK (seq >= 0),
    event   jsonb   NOT NULL,  -- serialized core.contracts.RunEvent
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE app.evidence_refs (
    run_id      uuid   NOT NULL REFERENCES app.runs (run_id) ON DELETE CASCADE,
    -- No foreign key: re-ingesting a document must neither delete evidence
    -- history nor be blocked by it. Gate G6 checks existence at answer time.
    passage_id  bigint NOT NULL CHECK (passage_id > 0),
    PRIMARY KEY (run_id, passage_id)
);

CREATE TABLE app.audit (
    audit_id    bigserial   PRIMARY KEY,
    -- No foreign keys: a G1 failure has no verified user, and audit records
    -- outlive the sessions and runs they describe.
    user_id     text,
    event_type  text        NOT NULL,
    session_id  uuid,
    run_id      uuid,
    detail      jsonb       NOT NULL DEFAULT '{}'::jsonb,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.usage (
    user_id    text    NOT NULL REFERENCES app.users (user_id),
    day        date    NOT NULL,  -- UTC
    questions  integer NOT NULL DEFAULT 0 CHECK (questions >= 0),
    PRIMARY KEY (user_id, day)
);

-- One row per day, so the overall daily limit can be reserved atomically.
CREATE TABLE app.usage_global (
    day        date    PRIMARY KEY,  -- UTC
    questions  integer NOT NULL DEFAULT 0 CHECK (questions >= 0)
);

-- A single row of operator settings.
CREATE TABLE app.controls (
    id           boolean PRIMARY KEY DEFAULT true CHECK (id),
    kill_switch  boolean NOT NULL DEFAULT false
);

INSERT INTO app.controls DEFAULT VALUES;
