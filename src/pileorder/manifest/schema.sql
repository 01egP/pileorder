-- pileorder manifest, schema version 1.
-- The manifest is the only state of a job: every stage reads and writes it, any stage can be re-run.

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
    id                  TEXT PRIMARY KEY,
    source              TEXT NOT NULL,          -- JSON list of source paths (one file, or several for a grouped unit)
    kind                TEXT NOT NULL,
    content_hash        TEXT,
    size                INTEGER,                -- scan cache: rehash only when size / mtime change
    mtime_ns            INTEGER,
    status              TEXT NOT NULL DEFAULT 'pending',  -- pending | done | failed | skipped | submitted (M4)
    duplicate_of        TEXT,                   -- canonical unit with the same content; processed once
    attempts            INTEGER NOT NULL DEFAULT 0,
    result_json         TEXT,
    error               TEXT,
    check_failures_json TEXT,
    needs_review        INTEGER NOT NULL DEFAULT 0,
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    run_id              INTEGER,
    run_mode            TEXT,                   -- sample | full: which kind of run produced the result
    config_hash         TEXT,                   -- semantic hash of the config that produced the result
    batch_id            TEXT,                   -- reserved for Batch mode (M4)
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_status       ON items(status);
CREATE INDEX IF NOT EXISTS idx_items_content_hash ON items(content_hash);
CREATE INDEX IF NOT EXISTS idx_items_duplicate_of ON items(duplicate_of);
CREATE INDEX IF NOT EXISTS idx_items_run_id       ON items(run_id);

CREATE TABLE IF NOT EXISTS runs (
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    mode          TEXT NOT NULL,                -- sample | full
    config_hash   TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    done          INTEGER NOT NULL DEFAULT 0,
    failed        INTEGER NOT NULL DEFAULT 0,
    needs_review  INTEGER NOT NULL DEFAULT 0,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0
);
