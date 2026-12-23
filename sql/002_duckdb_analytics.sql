-- DuckDB analytical tables for the local-only V1 pipeline.
-- Every write is an idempotent natural-key upsert committed before SQLite
-- advances the job to parsed. Source-scoped fact tables keep provider
-- identifiers for replay and provenance; internal dataderby_* identifiers
-- join entities consistently across future sources.
-- Timestamp columns store UTC ISO-8601 text (VARCHAR) so any DuckDB Python
-- build can read them without requiring the optional pytz dependency.

CREATE SEQUENCE IF NOT EXISTS dataderby_team_id_seq START 1;
CREATE SEQUENCE IF NOT EXISTS dataderby_player_id_seq START 1;

CREATE TABLE IF NOT EXISTS dim_team (
    dataderby_team_id BIGINT PRIMARY KEY,
    canonical_name VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_player (
    dataderby_player_id BIGINT PRIMARY KEY,
    canonical_name VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS team_source_key (
    source_system VARCHAR NOT NULL,
    source_team_id BIGINT NOT NULL,
    dataderby_team_id BIGINT NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (source_system, source_team_id)
);

CREATE TABLE IF NOT EXISTS player_source_key (
    source_system VARCHAR NOT NULL,
    source_player_id BIGINT NOT NULL,
    source_team_id BIGINT NOT NULL,
    dataderby_player_id BIGINT NOT NULL,
    display_name VARCHAR,
    review_status VARCHAR NOT NULL DEFAULT 'resolved'
        CHECK (review_status IN ('resolved', 'needs_review')),
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (source_system, source_player_id, source_team_id)
);

CREATE TABLE IF NOT EXISTS player_match_stats (
    source_system VARCHAR NOT NULL DEFAULT 'whoscored',
    whoscored_match_id BIGINT NOT NULL,
    whoscored_player_id BIGINT NOT NULL,
    whoscored_team_id BIGINT NOT NULL,
    dataderby_team_id BIGINT NOT NULL,
    dataderby_player_id BIGINT NOT NULL,
    player_name VARCHAR,
    shots INTEGER,
    xg DOUBLE,
    xa DOUBLE,
    raw_sha256 VARCHAR,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (
        source_system,
        whoscored_match_id,
        whoscored_player_id,
        whoscored_team_id
    )
);

CREATE TABLE IF NOT EXISTS standings_snapshots (
    source_system VARCHAR NOT NULL DEFAULT 'whoscored',
    whoscored_competition_id BIGINT NOT NULL,
    whoscored_season_id BIGINT NOT NULL,
    snapshot_date DATE NOT NULL,
    whoscored_team_id BIGINT NOT NULL,
    dataderby_team_id BIGINT NOT NULL,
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
    observed_at VARCHAR NOT NULL,
    PRIMARY KEY (
        source_system,
        whoscored_competition_id,
        whoscored_season_id,
        snapshot_date,
        whoscored_team_id
    )
);

-- Latest snapshot per source system, competition, season and source team id.
-- This view is deliberately source-scoped: providers can disagree on table
-- order or xG models, so cross-source canonical comparisons join through
-- dataderby_team_id rather than collapsing provider rows here.
CREATE OR REPLACE VIEW v_latest_standings AS
SELECT *
FROM standings_snapshots
QUALIFY row_number() OVER (
    PARTITION BY
        source_system,
        whoscored_competition_id,
        whoscored_season_id,
        whoscored_team_id
    ORDER BY snapshot_date DESC, observed_at DESC
) = 1;

-- Season fanout tables. Player tables are qualified by team because live
-- WhoScored feeds can return the same player id on two different teams.

CREATE TABLE IF NOT EXISTS team_season_stats (
    source_system VARCHAR NOT NULL DEFAULT 'whoscored',
    snapshot_date DATE NOT NULL,
    stage_id BIGINT NOT NULL,
    field VARCHAR NOT NULL,
    filter_key VARCHAR NOT NULL,
    named_state VARCHAR NOT NULL,
    whoscored_team_id BIGINT NOT NULL,
    dataderby_team_id BIGINT NOT NULL,
    team_name VARCHAR,
    matches_played INTEGER,
    xg DOUBLE,
    xg_per_match DOUBLE,
    raw_sha256 VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (
        source_system,
        snapshot_date,
        stage_id,
        field,
        filter_key,
        whoscored_team_id
    )
);

CREATE TABLE IF NOT EXISTS player_season_stats (
    source_system VARCHAR NOT NULL DEFAULT 'whoscored',
    snapshot_date DATE NOT NULL,
    stage_id BIGINT NOT NULL,
    field VARCHAR NOT NULL,
    filter_key VARCHAR NOT NULL,
    named_state VARCHAR NOT NULL,
    whoscored_player_id BIGINT NOT NULL,
    whoscored_team_id BIGINT NOT NULL,
    dataderby_player_id BIGINT NOT NULL,
    dataderby_team_id BIGINT NOT NULL,
    player_name VARCHAR,
    team_name VARCHAR,
    position VARCHAR,
    matches_played INTEGER,
    minutes_played INTEGER,
    xg DOUBLE,
    xg_per90 DOUBLE,
    raw_sha256 VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (
        source_system,
        snapshot_date,
        stage_id,
        field,
        filter_key,
        whoscored_player_id,
        whoscored_team_id
    )
);

CREATE TABLE IF NOT EXISTS player_season_summary (
    source_system VARCHAR NOT NULL DEFAULT 'whoscored',
    snapshot_date DATE NOT NULL,
    stage_id BIGINT NOT NULL,
    field VARCHAR NOT NULL,
    whoscored_player_id BIGINT NOT NULL,
    whoscored_team_id BIGINT NOT NULL,
    dataderby_player_id BIGINT NOT NULL,
    dataderby_team_id BIGINT NOT NULL,
    player_name VARCHAR,
    team_name VARCHAR,
    position VARCHAR,
    apps INTEGER,
    mins_played INTEGER,
    goals INTEGER,
    assists INTEGER,
    yellow_cards INTEGER,
    red_cards INTEGER,
    rating DOUBLE,
    ranking INTEGER,
    shots_per_game DOUBLE,
    pass_success DOUBLE,
    aerial_won_per_game DOUBLE,
    raw_sha256 VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (
        source_system,
        snapshot_date,
        stage_id,
        field,
        whoscored_player_id,
        whoscored_team_id
    )
);
