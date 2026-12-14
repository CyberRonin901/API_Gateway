CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS incidents (
    id BIGSERIAL PRIMARY KEY,
    route TEXT NOT NULL DEFAULT '*',
    status TEXT NOT NULL DEFAULT 'OPEN'
        CHECK (status IN ('OPEN', 'RESOLVED')),
    severity TEXT NOT NULL,
    triggered_rules JSONB NOT NULL DEFAULT '[]'::jsonb,
    window_start TIMESTAMPTZ,
    window_end TIMESTAMPTZ,
    opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ,
    rca_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (rca_status IN ('pending', 'running', 'done', 'failed')),
    rca_json JSONB
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_open_incident_route
    ON incidents (route) WHERE status = 'OPEN';

CREATE TABLE IF NOT EXISTS chat_messages (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_chat_session
    ON chat_messages (session_id, id);

CREATE TABLE IF NOT EXISTS doc_chunks (
    id BIGSERIAL PRIMARY KEY,
    source TEXT NOT NULL,
    heading TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    embedding vector({{EMBEDDING_DIM}}) NOT NULL,
    UNIQUE (source, heading)
);