-- AXYYM PostgreSQL Schema (Supabase / Cloud Run)
-- Run this in Supabase SQL Editor
-- PRAGMA statements removed (SQLite-only)

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    user_id TEXT,
    research_question TEXT NOT NULL,
    csv_filename TEXT NOT NULL,
    csv_hash TEXT NOT NULL,
    csv_schema TEXT,
    max_retries INTEGER DEFAULT 2,
    status TEXT DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'complete', 'failed', 'partial')),
    null_result_confirmed BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    writer TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    revision_of TEXT REFERENCES artifacts(artifact_id),
    source_tool TEXT NOT NULL,
    verified_by_python BOOLEAN DEFAULT FALSE,
    payload TEXT NOT NULL,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    epistemic_tier TEXT,
    test_spec_hash TEXT,
    registration_tier TEXT CHECK (registration_tier IN ('CONFIRMATORY', 'EXPLORATORY'))
);

CREATE TABLE IF NOT EXISTS test_ledger (
    ledger_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id) ON DELETE CASCADE,
    test_name TEXT NOT NULL,
    dependent_var TEXT,
    independent_vars TEXT,
    raw_p_value REAL,
    adjusted_p_bh REAL,
    adjusted_p_bonferroni REAL,
    sample_size INTEGER,
    coefficient REAL,
    confidence_interval TEXT,
    assumptions_passed BOOLEAN DEFAULT FALSE,
    is_confirmatory BOOLEAN DEFAULT FALSE,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS telemetry (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    node TEXT NOT NULL,
    event_type TEXT NOT NULL,
    token_in INTEGER DEFAULT 0,
    token_out INTEGER DEFAULT 0,
    latency_ms INTEGER DEFAULT 0,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes for common queries
CREATE INDEX IF NOT EXISTS idx_artifacts_run_writer ON artifacts(run_id, writer);
CREATE INDEX IF NOT EXISTS idx_test_ledger_run ON test_ledger(run_id);
CREATE INDEX IF NOT EXISTS idx_telemetry_run ON telemetry(run_id);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
