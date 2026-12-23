-- SQLite operational state for the local-only WhoScored V1 pipeline.
-- One row per match in scrape_jobs; every transition is appended to
-- scrape_job_events inside the same BEGIN IMMEDIATE transaction.

PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS scrape_jobs (
    whoscored_match_id INTEGER PRIMARY KEY,
    whoscored_competition_id INTEGER,
    whoscored_season_id INTEGER,
    kickoff_time TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'in_progress', 'fetched', 'parsed', 'failed')),
    fetch_attempts INTEGER NOT NULL DEFAULT 0 CHECK (fetch_attempts >= 0),
    parse_attempts INTEGER NOT NULL DEFAULT 0 CHECK (parse_attempts >= 0),
    extra_time_checks INTEGER NOT NULL DEFAULT 0 CHECK (extra_time_checks >= 0),
    started_at TEXT,
    next_check_at TEXT,
    raw_path TEXT,
    raw_sha256 TEXT,
    fetched_at TEXT,
    parsed_at TEXT,
    last_error TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scrape_jobs_due
    ON scrape_jobs (status, next_check_at, kickoff_time);

CREATE TABLE IF NOT EXISTS scrape_job_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    whoscored_match_id INTEGER NOT NULL,
    old_status TEXT,
    new_status TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    error_code TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (whoscored_match_id) REFERENCES scrape_jobs (whoscored_match_id)
);

CREATE INDEX IF NOT EXISTS idx_scrape_job_events_match
    ON scrape_job_events (whoscored_match_id, event_id);
