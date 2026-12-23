-- DuckDB analytical tables for the local-only WhoScored V1 pipeline.
-- Every write is an idempotent natural-key upsert committed before SQLite
-- advances the job to parsed.

CREATE TABLE IF NOT EXISTS player_match_stats (
    whoscored_match_id BIGINT NOT NULL,
    whoscored_player_id BIGINT NOT NULL,
    whoscored_team_id BIGINT,
    player_name VARCHAR,
    shots INTEGER,
    xg DOUBLE,
    xa DOUBLE,
    raw_sha256 VARCHAR,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (whoscored_match_id, whoscored_player_id)
);

CREATE TABLE IF NOT EXISTS standings_snapshots (
    whoscored_competition_id BIGINT NOT NULL,
    whoscored_season_id BIGINT NOT NULL,
    snapshot_date DATE NOT NULL,
    whoscored_team_id BIGINT NOT NULL,
    team_name VARCHAR,
    rank INTEGER,
    points INTEGER,
    played INTEGER,
    won INTEGER,
    drawn INTEGER,
    lost INTEGER,
    goals_for INTEGER,
    goals_against INTEGER,
    goal_difference INTEGER,
    form VARCHAR,
    raw_sha256 VARCHAR,
    observed_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (
        whoscored_competition_id,
        whoscored_season_id,
        snapshot_date,
        whoscored_team_id
    )
);

CREATE OR REPLACE VIEW v_latest_standings AS
SELECT *
FROM standings_snapshots
QUALIFY row_number() OVER (
    PARTITION BY whoscored_competition_id, whoscored_season_id, whoscored_team_id
    ORDER BY snapshot_date DESC, observed_at DESC
) = 1;
