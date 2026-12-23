#!/usr/bin/env python3
# ruff: noqa: E501
"""Runnable local-only mock of the revised WhoScored Phase 1 flow.

The script is intentionally self-contained (stdlib + DuckDB + Pydantic) and
performs **no network requests**. It reads the eight captured HTML pages from
the Phase 1.0 probe directory and writes every output under a temp mock run
directory (default: ``<temp>/opencode/mock_run``):

* fixture catalog -> SQLite ``scrape_jobs`` -> gzipped Bronze HTML ->
  ``matchCentreData`` -> DuckDB ``player_match_stats`` + ``match_events``
* saved Overall standings tables -> validated ``StandingsPayload`` ->
  DuckDB ``standings_snapshots``
* xG-only season stats sweep (60 mocked feed calls for 4 stages, 15/stage) ->
  gzipped Bronze feed artifacts -> ``stats_checkpoints`` (pending -> fetched ->
  done) -> DuckDB ``team_season_stats`` / ``player_season_stats`` with
  ``filter_key`` + ``snapshot_date`` in the primary key; one injected parse
  failure is resumed from the landed Bronze artifact with zero extra fetches.

Outputs: ``trace.json`` and ``summary.md`` in the mock run root.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import duckdb
from pydantic import BaseModel, ConfigDict, Field, model_validator

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PROBE_DIR_DEFAULT = Path(tempfile.gettempdir()) / "opencode" / "phase1_probe"
MOCK_ROOT_DEFAULT = Path(tempfile.gettempdir()) / "opencode" / "mock_run"

ENQUEUED_AT = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
PROCESSING_NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
STANDINGS_SNAPSHOT_DATE = date(2026, 12, 22)
SWEEP_DATE = date(2026, 12, 22)
POST_MATCH_OFFSET_MINUTES = 125
REGULATION_CAP_BY_MAX_PERIOD = {2: 90, 3: 105, 4: 120}
MIN_STANDINGS_ROWS = 10

SPLITS = ("Overall", "Home", "Away")
MOCK_PLAYERS_PER_TEAM = 3


@dataclass(frozen=True)
class FixtureSpec:
    """One captured fixture + its league/stage mapping."""

    league: str
    match_id: int
    stage_id: int
    competition_id: int
    season_id: int
    match_filename: str
    standings_filename: str
    local_utc_offset_hours: int


FIXTURE_SPECS: tuple[FixtureSpec, ...] = (
    FixtureSpec(
        league="Premier League",
        match_id=1983703,
        stage_id=25544,
        competition_id=2,
        season_id=11141,
        match_filename="target_match_1983703.html",
        standings_filename="target_standings_25544.html",
        local_utc_offset_hours=0,
    ),
    FixtureSpec(
        league="LaLiga",
        match_id=1993984,
        stage_id=25662,
        competition_id=4,
        season_id=11213,
        match_filename="finished_la-liga_1993984.html",
        standings_filename="stage_la-liga.html",
        local_utc_offset_hours=1,
    ),
    FixtureSpec(
        league="Bundesliga",
        match_id=1995561,
        stage_id=25666,
        competition_id=3,
        season_id=11217,
        match_filename="finished_bundesliga_1995561.html",
        standings_filename="stage_bundesliga.html",
        local_utc_offset_hours=1,
    ),
    FixtureSpec(
        league="Serie A",
        match_id=1981014,
        stage_id=25518,
        competition_id=5,
        season_id=11126,
        match_filename="finished_serie-a_1981014.html",
        standings_filename="stage_serie-a.html",
        local_utc_offset_hours=1,
    ),
)

# 35 native additive count maps, excluding ``possession`` (stored separately as
# ``possession_count``). Rate maps (passSuccess, aerialSuccess, tackleSuccess,
# dribbleSuccess), corrupt throwInAccuracy, and sparse ratings are excluded.
NATIVE_ADDITIVE_COLUMN_MAP: dict[str, str] = {
    "aerialsTotal": "aerials_total",
    "aerialsWon": "aerials_won",
    "claimsHigh": "claims_high",
    "clearances": "clearances",
    "collected": "collected",
    "cornersAccurate": "corners_accurate",
    "cornersTotal": "corners_total",
    "defensiveAerials": "defensive_aerials",
    "dispossessed": "dispossessed",
    "dribbledPast": "dribbled_past",
    "dribblesAttempted": "dribbles_attempted",
    "dribblesLost": "dribbles_lost",
    "dribblesWon": "dribbles_won",
    "errors": "errors",
    "foulsCommited": "fouls_committed",
    "interceptions": "interceptions",
    "offensiveAerials": "offensive_aerials",
    "offsidesCaught": "offsides_caught",
    "parriedDanger": "parried_danger",
    "parriedSafe": "parried_safe",
    "passesAccurate": "passes_accurate",
    "passesKey": "passes_key",
    "passesTotal": "passes_total",
    "shotsBlocked": "shots_blocked",
    "shotsOffTarget": "shots_off_target",
    "shotsOnPost": "shots_on_post",
    "shotsOnTarget": "shots_on_target",
    "shotsTotal": "shots_total",
    "tackleSuccessful": "tackle_successful",
    "tackleUnsuccesful": "tackle_unsuccessful",
    "tacklesTotal": "tackles_total",
    "throwInsAccurate": "throw_ins_accurate",
    "throwInsTotal": "throw_ins_total",
    "totalSaves": "total_saves",
    "touches": "touches",
}
NATIVE_ADDITIVE_COLUMNS: list[str] = list(NATIVE_ADDITIVE_COLUMN_MAP.values())
POSSESSION_SOURCE_KEY = "possession"
POSSESSION_COLUMN = "possession_count"
RATIO_COLUMNS: dict[str, tuple[str, str]] = {
    "pass_success_pct": ("passes_accurate", "passes_total"),
    "aerial_success_pct": ("aerials_won", "aerials_total"),
    "tackle_success_pct": ("tackle_successful", "tackles_total"),
    "dribble_success_pct": ("dribbles_won", "dribbles_attempted"),
}
SKIPPED_STAT_KEYS = (
    "passSuccess",
    "aerialSuccess",
    "tackleSuccess",
    "dribbleSuccess",
    "throwInAccuracy",
    "ratings",
)

PLAYER_MATCH_CORE_COLUMNS: tuple[str, ...] = (
    "whoscored_match_id",
    "whoscored_player_id",
    "whoscored_team_id",
    "side",
    "player_name",
    "shirt_no",
    "position",
    "is_starter",
    "appeared",
    "is_unused_bench",
    "is_man_of_the_match",
    "minutes_played",
    "goals",
    "assists",
    "yellow_cards",
    "red_cards",
    "final_rating",
    "rating_minute",
    POSSESSION_COLUMN,
)
PLAYER_MATCH_COLUMNS: tuple[str, ...] = (
    *PLAYER_MATCH_CORE_COLUMNS,
    *NATIVE_ADDITIVE_COLUMNS,
    *RATIO_COLUMNS.keys(),
    "raw_sha256",
    "updated_at",
)

MATCH_EVENT_COLUMNS: tuple[str, ...] = (
    "whoscored_match_id",
    "source_event_id",
    "source_event_seq",
    "minute",
    "expanded_minute",
    "period",
    "period_name",
    "second",
    "team_id",
    "side",
    "player_id",
    "related_player_id",
    "event_type",
    "outcome_type",
    "is_goal",
    "is_shot",
    "is_own_goal",
    "card_type",
    "x",
    "y",
    "end_x",
    "end_y",
    "qualifiers_json",
)

STANDINGS_COLUMNS: tuple[str, ...] = (
    "whoscored_competition_id",
    "whoscored_season_id",
    "snapshot_date",
    "whoscored_team_id",
    "team_name",
    "rank",
    "points",
    "played",
    "won",
    "drawn",
    "lost",
    "goals_for",
    "goals_against",
    "goal_difference",
    "form",
    "raw_sha256",
    "observed_at",
)

TEAM_SEASON_COLUMNS: tuple[str, ...] = (
    "snapshot_date",
    "stage_id",
    "field",
    "filter_key",
    "named_state",
    "whoscored_team_id",
    "team_name",
    "matches_played",
    "xg",
    "xg_per_match",
    "raw_sha256",
    "updated_at",
)

PLAYER_SEASON_COLUMNS: tuple[str, ...] = (
    "snapshot_date",
    "stage_id",
    "field",
    "filter_key",
    "named_state",
    "whoscored_player_id",
    "player_name",
    "whoscored_team_id",
    "team_name",
    "position",
    "matches_played",
    "minutes_played",
    "xg",
    "xg_per90",
    "raw_sha256",
    "updated_at",
)

CHECKPOINT_COLUMNS: tuple[str, ...] = (
    "sweep_date",
    "entity_scope",
    "stage_id",
    "category",
    "subcategory",
    "field",
    "accumulation",
    "filter_key",
)


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------


def to_iso(value: datetime) -> str:
    """Format an aware datetime as fixed-width UTC seconds."""
    if value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp with an explicit offset or Z into UTC."""
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp must include an offset or Z: {value!r}")
    return parsed.astimezone(UTC)


def sha256_hex(data: bytes) -> str:
    """Return the lowercase SHA-256 hex digest of bytes."""
    return hashlib.sha256(data).hexdigest()


def gzip_compress(raw: bytes) -> bytes:
    """Deterministically gzip bytes at level 9 with mtime=0."""
    return gzip.compress(raw, compresslevel=9, mtime=0)


def _fsync_directory(path: Path) -> None:
    """Best-effort directory fsync; unsupported on some Windows filesystems."""
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def write_atomic(final_path: Path, payload: bytes) -> None:
    """Write bytes via a sibling temp file, fsync, os.replace, and dir fsync."""
    final_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = final_path.with_name(f"{final_path.name}.tmp.{os.getpid()}.{uuid4().hex}")
    try:
        with temp_path.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, final_path)
        _fsync_directory(final_path.parent)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def resolve_under(root: Path, relative_path: str) -> Path:
    """Resolve a POSIX relative path under root, rejecting escapes."""
    if not relative_path or Path(relative_path).is_absolute():
        raise ValueError(f"path must be relative to root: {relative_path!r}")
    base = root.resolve()
    candidate = (base / relative_path).resolve()
    candidate.relative_to(base)
    return candidate


def prepare_root(root: Path) -> None:
    """Reset only mock outputs we own in the selected root directory."""
    root.mkdir(parents=True, exist_ok=True)
    for child in list(root.iterdir()):
        name = child.name
        if name.startswith(("ops.sqlite3", "analytics.duckdb")) or name in {
            "bronze",
            "trace.json",
            "summary.md",
        }:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()


def land_gzip_artifact(root: Path, relative_path: str, raw: bytes) -> dict[str, Any]:
    """Gzip raw bytes, write atomically to Bronze, and verify readback."""
    gz = gzip_compress(raw)
    final_path = resolve_under(root, relative_path)
    write_atomic(final_path, gz)
    readback = final_path.read_bytes()
    if readback != gz:
        raise RuntimeError(f"bronze readback mismatch for {relative_path}")
    if gzip.decompress(readback) != raw:
        raise RuntimeError(f"bronze gzip round-trip mismatch for {relative_path}")
    return {
        "path": relative_path,
        "absolute_path": str(final_path),
        "gzip_bytes": len(gz),
        "original_bytes": len(raw),
        "compression_ratio": round(len(raw) / len(gz), 2),
        "raw_sha256": sha256_hex(gz),
        "uncompressed_sha256": sha256_hex(raw),
    }


def read_gzip_artifact(root: Path, artifact: dict[str, Any]) -> bytes:
    """Read a gzipped Bronze artifact and verify both sizes and hashes."""
    path = resolve_under(root, str(artifact["path"]))
    stored = path.read_bytes()
    if len(stored) != int(artifact["gzip_bytes"]):
        raise ValueError(f"gzip byte size mismatch for {artifact['path']}")
    if sha256_hex(stored) != artifact["raw_sha256"]:
        raise ValueError(f"raw gzip sha256 mismatch for {artifact['path']}")
    raw = gzip.decompress(stored)
    expected_original = artifact.get("original_bytes")
    if expected_original is not None and len(raw) != int(expected_original):
        raise ValueError(f"uncompressed byte size mismatch for {artifact['path']}")
    if sha256_hex(raw) != artifact["uncompressed_sha256"]:
        raise ValueError(f"uncompressed sha256 mismatch for {artifact['path']}")
    return raw


def sql_literal(value: object) -> str:
    """Render a scalar as a safe DuckDB SQL literal."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite float: {value!r}")
        return repr(value)
    if isinstance(value, datetime):
        return f"TIMESTAMPTZ '{to_iso(value)}'"
    if isinstance(value, date):
        return f"DATE '{value.isoformat()}'"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise TypeError(f"unsupported SQL literal type: {type(value).__name__}")


def values_sql(rows: list[tuple[object, ...]]) -> str:
    """Render rows of scalar values as a DuckDB VALUES list."""
    return ", ".join("(" + ", ".join(sql_literal(value) for value in row) + ")" for row in rows)


def jsonable(value: Any) -> Any:
    """Convert DuckDB values to trace-friendly JSON values."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def jsonable_row(row: dict[str, Any]) -> dict[str, Any]:
    """Apply jsonable() to every value in a row dict."""
    return {key: jsonable(value) for key, value in row.items()}


# ---------------------------------------------------------------------------
# Embedded schemas
# ---------------------------------------------------------------------------

OPS_SCHEMA = """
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
"""

CHECKPOINT_SCHEMA = """
CREATE TABLE IF NOT EXISTS stats_checkpoints (
    sweep_date TEXT NOT NULL,
    entity_scope TEXT NOT NULL CHECK (entity_scope IN ('team', 'player')),
    stage_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    subcategory TEXT NOT NULL,
    field TEXT NOT NULL,
    accumulation TEXT NOT NULL,
    filter_key TEXT NOT NULL,
    named_state TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'fetched', 'done')),
    request_params_json TEXT NOT NULL,
    fetch_attempts INTEGER NOT NULL DEFAULT 0 CHECK (fetch_attempts >= 0),
    parse_attempts INTEGER NOT NULL DEFAULT 0 CHECK (parse_attempts >= 0),
    raw_path TEXT,
    raw_sha256 TEXT,
    uncompressed_sha256 TEXT,
    rows_parsed INTEGER,
    last_error TEXT,
    created_at TEXT NOT NULL,
    fetched_at TEXT,
    done_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (
        sweep_date, entity_scope, stage_id, category, subcategory,
        field, accumulation, filter_key
    )
);

CREATE INDEX IF NOT EXISTS idx_stats_checkpoints_status
    ON stats_checkpoints (status, sweep_date, stage_id);
"""


def player_match_stats_ddl() -> str:
    """Build the DuckDB DDL for wide player_match_stats."""
    lines: list[str] = [
        '"whoscored_match_id" BIGINT NOT NULL',
        '"whoscored_player_id" BIGINT NOT NULL',
        '"whoscored_team_id" BIGINT NOT NULL',
        '"side" VARCHAR NOT NULL',
        '"player_name" VARCHAR',
        '"shirt_no" INTEGER',
        '"position" VARCHAR',
        '"is_starter" BOOLEAN NOT NULL',
        '"appeared" BOOLEAN NOT NULL',
        '"is_unused_bench" BOOLEAN NOT NULL',
        '"is_man_of_the_match" BOOLEAN NOT NULL',
        '"minutes_played" INTEGER NOT NULL',
        '"goals" INTEGER NOT NULL',
        '"assists" INTEGER NOT NULL',
        '"yellow_cards" INTEGER NOT NULL',
        '"red_cards" INTEGER NOT NULL',
        '"final_rating" DOUBLE',
        '"rating_minute" INTEGER',
        f'"{POSSESSION_COLUMN}" INTEGER NOT NULL',
    ]
    lines.extend(f'"{column}" INTEGER NOT NULL' for column in NATIVE_ADDITIVE_COLUMNS)
    lines.extend(f'"{column}" DOUBLE' for column in RATIO_COLUMNS)
    lines.extend(
        [
            '"raw_sha256" VARCHAR NOT NULL',
            '"updated_at" TIMESTAMPTZ NOT NULL',
            'PRIMARY KEY ("whoscored_match_id", "whoscored_player_id")',
        ]
    )
    body = ",\n    ".join(lines)
    return f"CREATE TABLE IF NOT EXISTS player_match_stats (\n    {body}\n);"


def match_events_ddl() -> str:
    """Build the DuckDB DDL for match_events."""
    return """
CREATE TABLE IF NOT EXISTS match_events (
    "whoscored_match_id" BIGINT NOT NULL,
    "source_event_id" BIGINT NOT NULL,
    "source_event_seq" BIGINT NOT NULL,
    "minute" INTEGER,
    "expanded_minute" INTEGER,
    "period" INTEGER,
    "period_name" VARCHAR,
    "second" INTEGER,
    "team_id" BIGINT,
    "side" VARCHAR,
    "player_id" BIGINT,
    "related_player_id" BIGINT,
    "event_type" VARCHAR NOT NULL,
    "outcome_type" VARCHAR,
    "is_goal" BOOLEAN NOT NULL,
    "is_shot" BOOLEAN NOT NULL,
    "is_own_goal" BOOLEAN NOT NULL,
    "card_type" VARCHAR,
    "x" DOUBLE,
    "y" DOUBLE,
    "end_x" DOUBLE,
    "end_y" DOUBLE,
    "qualifiers_json" VARCHAR,
    PRIMARY KEY ("whoscored_match_id", "source_event_id", "source_event_seq")
);
"""


def standings_snapshots_ddl() -> str:
    """Build the DuckDB DDL for standings_snapshots."""
    return """
CREATE TABLE IF NOT EXISTS standings_snapshots (
    "whoscored_competition_id" BIGINT NOT NULL,
    "whoscored_season_id" BIGINT NOT NULL,
    "snapshot_date" DATE NOT NULL,
    "whoscored_team_id" BIGINT NOT NULL,
    "team_name" VARCHAR,
    "rank" INTEGER,
    "points" INTEGER,
    "played" INTEGER,
    "won" INTEGER,
    "drawn" INTEGER,
    "lost" INTEGER,
    "goals_for" INTEGER,
    "goals_against" INTEGER,
    "goal_difference" INTEGER,
    "form" VARCHAR,
    "raw_sha256" VARCHAR NOT NULL,
    "observed_at" TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (
        "whoscored_competition_id", "whoscored_season_id",
        "snapshot_date", "whoscored_team_id"
    )
);
"""


def season_stats_ddl() -> str:
    """Build DuckDB DDL for the two xG season-stat tables."""
    return """
CREATE TABLE IF NOT EXISTS team_season_stats (
    "snapshot_date" DATE NOT NULL,
    "stage_id" BIGINT NOT NULL,
    "field" VARCHAR NOT NULL,
    "filter_key" VARCHAR NOT NULL,
    "named_state" VARCHAR NOT NULL,
    "whoscored_team_id" BIGINT NOT NULL,
    "team_name" VARCHAR,
    "matches_played" INTEGER,
    "xg" DOUBLE,
    "xg_per_match" DOUBLE,
    "raw_sha256" VARCHAR NOT NULL,
    "updated_at" TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (
        "snapshot_date", "stage_id", "field", "filter_key", "whoscored_team_id"
    )
);

CREATE TABLE IF NOT EXISTS player_season_stats (
    "snapshot_date" DATE NOT NULL,
    "stage_id" BIGINT NOT NULL,
    "field" VARCHAR NOT NULL,
    "filter_key" VARCHAR NOT NULL,
    "named_state" VARCHAR NOT NULL,
    "whoscored_player_id" BIGINT NOT NULL,
    "player_name" VARCHAR,
    "whoscored_team_id" BIGINT,
    "team_name" VARCHAR,
    "position" VARCHAR,
    "matches_played" INTEGER,
    "minutes_played" INTEGER,
    "xg" DOUBLE,
    "xg_per90" DOUBLE,
    "raw_sha256" VARCHAR NOT NULL,
    "updated_at" TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (
        "snapshot_date", "stage_id", "field", "filter_key",
        "whoscored_player_id", "whoscored_team_id"
    )
);
"""


# ---------------------------------------------------------------------------
# Standalone Pydantic standings contract
# ---------------------------------------------------------------------------


class StandingsRow(BaseModel):
    """One team's Overall row in a complete league-table snapshot."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    whoscored_team_id: int
    team_name: str | None = None
    rank: int
    points: int
    played: int
    won: int
    drawn: int
    lost: int
    goals_for: int
    goals_against: int
    goal_difference: int
    form: str | None = None


class StandingsPayload(BaseModel):
    """Validated complete league-table snapshot (Overall only in V1)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    whoscored_competition_id: int
    whoscored_season_id: int
    snapshot_date: date
    rows: list[StandingsRow] = Field(min_length=MIN_STANDINGS_ROWS)

    @model_validator(mode="after")
    def _unique_teams(self) -> StandingsPayload:
        team_ids = [row.whoscored_team_id for row in self.rows]
        if len(team_ids) != len(set(team_ids)):
            raise ValueError("duplicate whoscored_team_id in standings rows")
        return self


# ---------------------------------------------------------------------------
# Standings HTML parser
# ---------------------------------------------------------------------------


class StandingsTableParser(HTMLParser):
    """Parse the Overall standings table identified by standings-<stage>-grid."""

    def __init__(self, expected_stage_id: int | None = None) -> None:
        super().__init__(convert_charrefs=True)
        self.expected_stage_id = expected_stage_id
        self.stage_id: int | None = None
        self.table_id: str | None = None
        self.tbody_ids: list[str] = []
        self.header_cells: list[str] = []
        self.rows: list[dict[str, Any]] = []
        self._in_table = False
        self._table_depth = 0
        self._in_thead = False
        self._in_tbody = False
        self._th_parts: list[str] | None = None
        self._row: dict[str, Any] | None = None
        self._cell: dict[str, Any] | None = None
        self._span_depth = 0
        self._span_parts: list[str] = []
        self._anchor_kind: str | None = None
        self._anchor_parts: list[str] = []
        self.closed = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = {key: (value or "") for key, value in attrs}
        if tag == "table":
            table_id = attrs_map.get("id", "")
            match = re.fullmatch(r"standings-(\d+)-grid", table_id)
            if match and (
                self.expected_stage_id is None or int(match.group(1)) == self.expected_stage_id
            ):
                self._in_table = True
                self._table_depth = 1
                self.table_id = table_id
                self.stage_id = int(match.group(1))
                return
            if self._in_table:
                self._table_depth += 1
        if not self._in_table:
            return
        if tag == "thead":
            self._in_thead = True
        elif tag == "th" and self._in_thead:
            self._th_parts = []
        elif tag == "tbody":
            self._in_tbody = True
            if attrs_map.get("id"):
                self.tbody_ids.append(attrs_map["id"])
        elif tag == "tr" and self._in_tbody and "data-team-id" in attrs_map:
            self._row = {"team_id": int(attrs_map["data-team-id"]), "cells": []}
        elif tag == "td" and self._row is not None:
            self._cell = {
                "classes": set(attrs_map.get("class", "").split()),
                "text": [],
                "rank": None,
                "team_name": None,
                "form": [],
            }
        elif self._cell is not None:
            classes = set(attrs_map.get("class", "").split())
            if tag == "span" and "box" in classes:
                self._span_depth += 1
                self._span_parts = []
            elif tag == "a":
                if "team-link" in classes:
                    self._anchor_kind = "team"
                    self._anchor_parts = []
                elif "form" in self._cell["classes"]:
                    self._anchor_kind = "form"
                    self._anchor_parts = []

    def handle_data(self, data: str) -> None:
        if not self._in_table:
            return
        if self._th_parts is not None:
            self._th_parts.append(data)
        if self._cell is not None:
            self._cell["text"].append(data)
            if self._span_depth:
                self._span_parts.append(data)
            if self._anchor_kind:
                self._anchor_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self._in_table:
            return
        if tag == "th" and self._th_parts is not None:
            text = " ".join("".join(self._th_parts).split())
            if text:
                self.header_cells.append(text)
            self._th_parts = None
        elif tag == "thead":
            self._in_thead = False
        elif tag == "span" and self._span_depth:
            text = "".join(self._span_parts).strip()
            if self._cell is not None and self._cell["rank"] is None and text.isdigit():
                self._cell["rank"] = int(text)
            self._span_depth -= 1
        elif tag == "a" and self._anchor_kind:
            text = "".join(self._anchor_parts).strip()
            if self._anchor_kind == "team" and self._cell is not None:
                self._cell["team_name"] = text
            elif self._anchor_kind == "form" and self._cell is not None:
                self._cell["form"].append(text.lower())
            self._anchor_kind = None
        elif tag == "td" and self._cell is not None and self._row is not None:
            self._row["cells"].append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        elif tag == "tbody":
            self._in_tbody = False
        elif tag == "table":
            self._table_depth -= 1
            if self._table_depth == 0:
                self._in_table = False
                self.closed = True


def decode_html(raw: bytes) -> str:
    """Decode captured HTML as UTF-8, falling back to cp1252."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def _cell_by_class(cells: list[dict[str, Any]], class_name: str) -> dict[str, Any]:
    for cell in cells:
        if class_name in cell["classes"]:
            return cell
    raise ValueError(f"standings row missing td.{class_name}")


def _cell_int(cell: dict[str, Any]) -> int:
    return int("".join("".join(cell["text"]).split()))


def _parser_row_to_model(row: dict[str, Any]) -> StandingsRow:
    cells = row["cells"]
    if not cells:
        raise ValueError(f"standings row for team {row['team_id']} has no cells")
    first = cells[0]
    rank = first["rank"]
    team_name = first["team_name"]
    if rank is None or team_name is None:
        raise ValueError(f"standings row for team {row['team_id']} missing rank/team name")
    form_cell = _cell_by_class(cells, "form")
    form = " ".join(form_cell["form"]) if form_cell["form"] else None
    return StandingsRow(
        whoscored_team_id=int(row["team_id"]),
        team_name=team_name,
        rank=int(rank),
        played=_cell_int(_cell_by_class(cells, "p")),
        won=_cell_int(_cell_by_class(cells, "w")),
        drawn=_cell_int(_cell_by_class(cells, "d")),
        lost=_cell_int(_cell_by_class(cells, "l")),
        goals_for=_cell_int(_cell_by_class(cells, "gf")),
        goals_against=_cell_int(_cell_by_class(cells, "ga")),
        goal_difference=_cell_int(_cell_by_class(cells, "gd")),
        points=_cell_int(_cell_by_class(cells, "pts")),
        form=form,
    )


def parse_standings_html(
    raw: bytes,
    spec: FixtureSpec,
    snapshot_date: date,
) -> tuple[dict[str, Any], StandingsPayload]:
    """Parse a saved stage page's Overall table into StandingsPayload."""
    parser = StandingsTableParser(expected_stage_id=spec.stage_id)
    parser.feed(decode_html(raw))
    parser.close()
    if parser.table_id is None or parser.stage_id != spec.stage_id:
        raise ValueError(
            f"missing standings-{spec.stage_id}-grid table in {spec.standings_filename}"
        )
    if not parser.rows:
        raise ValueError(f"no data-team-id rows in {parser.table_id}")
    rows = [_parser_row_to_model(row) for row in parser.rows]
    payload = StandingsPayload(
        schema_version=1,
        whoscored_competition_id=spec.competition_id,
        whoscored_season_id=spec.season_id,
        snapshot_date=snapshot_date,
        rows=rows,
    )
    meta = {
        "table_id": parser.table_id,
        "tbody_ids": parser.tbody_ids,
        "header_cells": parser.header_cells[:10],
        "row_count": len(rows),
        "unique_team_count": len({row.whoscored_team_id for row in rows}),
    }
    return meta, payload


# ---------------------------------------------------------------------------
# Match centre extraction and parsing
# ---------------------------------------------------------------------------


@dataclass
class ParsedMatch:
    """Everything derived from one matchCentreData object."""

    whoscored_match_id: int
    home_team_id: int
    away_team_id: int
    ft_score: tuple[int, int]
    max_period: int
    minutes_cap: int
    period_minute_limits: dict[str, int]
    player_rows: list[dict[str, Any]]
    event_rows: list[dict[str, Any]]
    summary: dict[str, Any]


def extract_match_centre_payload(raw: bytes) -> tuple[bytes, dict[str, Any]]:
    """Brace-match ``matchCentreData: {...}`` and decode the JSON object."""
    match = re.search(rb"matchCentreData\s*:\s*", raw)
    if match is None:
        raise ValueError("matchCentreData marker not found")
    start = match.end()
    if raw[start : start + 1] != b"{":
        snippet = raw[start : start + 20].decode("utf-8", errors="replace")
        raise ValueError(f"matchCentreData is not an object (starts with {snippet!r})")
    depth = 0
    in_string = False
    escaped = False
    end: int | None = None
    for index in range(start, len(raw)):
        byte = raw[index]
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # quote
                in_string = False
        else:
            if byte == 0x22:
                in_string = True
            elif byte == 0x7B:  # {
                depth += 1
            elif byte == 0x7D:  # }
                depth -= 1
                if depth == 0:
                    end = index + 1
                    break
    if end is None:
        raise ValueError("unterminated matchCentreData object")
    payload_bytes = raw[start:end]
    payload = json.loads(payload_bytes.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("matchCentreData did not decode to an object")
    return payload_bytes, payload


def extract_html_title(raw: bytes) -> str | None:
    """Return the stripped <title> text from HTML bytes."""
    text = decode_html(raw)
    match = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
    return match.group(1).strip() if match else None


def minutes_cap(max_period: int, period_minute_limits: dict[str, int]) -> int:
    """Return the deterministic regulation cap for a match's maxPeriod.

    maxPeriod=2 caps at 90, maxPeriod=3 at 105, maxPeriod=4 at 120. If the
    source periodMinuteLimits carries a smaller value for that period we use
    it; the regulation mapping is the upper bound.
    """
    regulation = REGULATION_CAP_BY_MAX_PERIOD.get(int(max_period), 90)
    source_limit = int(period_minute_limits.get(str(int(max_period)), regulation))
    return min(source_limit, regulation)


def compute_minutes_played(
    *,
    is_starter: bool,
    sub_on_minute: int | None,
    sub_off_minute: int | None,
    red_minute: int | None,
    cap: int,
) -> int:
    """Compute deterministic expanded-minute minutes played for one player.

    * Unused bench player (not a starter, no SubstitutionOn event): 0.
    * Starter: starts at 0; substitute: starts at SubstitutionOn expandedMinute.
    * Ends at the earlier of the cap, SubstitutionOff expandedMinute, and a
      red-card dismissal expandedMinute (SecondYellow/Red) at or after start.
    """
    if not is_starter and sub_on_minute is None:
        return 0
    start = 0 if is_starter else int(sub_on_minute)
    end = int(cap)
    if sub_off_minute is not None and int(sub_off_minute) >= start:
        end = min(end, int(sub_off_minute))
    if red_minute is not None and int(red_minute) >= start:
        end = min(end, int(red_minute))
    return max(0, end - start)


def _event_type(event: dict[str, Any]) -> str:
    type_obj = event.get("type") or {}
    return str(type_obj.get("displayName") or "")


def _event_period_name(event: dict[str, Any]) -> str | None:
    period_obj = event.get("period") or {}
    name = period_obj.get("displayName")
    return str(name) if name is not None else None


def _event_period_value(event: dict[str, Any]) -> int | None:
    period_obj = event.get("period") or {}
    value = period_obj.get("value")
    return int(value) if value is not None else None


def _qualifiers(event: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for qualifier in event.get("qualifiers") or []:
        type_obj = qualifier.get("type") or {}
        result.append(
            {
                "type": type_obj.get("displayName"),
                "value": qualifier.get("value"),
            }
        )
    return result


def _has_qualifier(event: dict[str, Any], name: str) -> bool:
    for qualifier in event.get("qualifiers") or []:
        type_obj = qualifier.get("type") or {}
        if type_obj.get("displayName") == name:
            return True
    return False


def _event_is_own_goal(event: dict[str, Any]) -> bool:
    return bool(event.get("isOwnGoal")) or _has_qualifier(event, "OwnGoal")


def dedupe_match_events(
    match_data: dict[str, Any],
) -> tuple[dict[tuple[int, int], dict[str, Any]], dict[str, Any]]:
    """Merge events + home/away incidentEvents, deduping on (id, eventId).

    ``id`` is cast from the JSON float to int; verified integral and non-null.
    ``eventId`` is the source sequence within the match. incidentEvents on the
    captured pages are exact duplicates of a subset of events and are dropped.
    """
    sources: list[tuple[str, list[dict[str, Any]]]] = [
        ("events", match_data.get("events") or []),
        ("home.incidentEvents", (match_data.get("home") or {}).get("incidentEvents") or []),
        ("away.incidentEvents", (match_data.get("away") or {}).get("incidentEvents") or []),
    ]
    seen: dict[tuple[int, int], dict[str, Any]] = {}
    stats: dict[str, Any] = {
        "raw_rows_seen": 0,
        "unique_events": 0,
        "duplicate_rows_dropped": 0,
        "duplicates_by_source": {"events": 0, "home.incidentEvents": 0, "away.incidentEvents": 0},
        "incident_rows_seen": 0,
        "incident_rows_deduped": 0,
        "null_source_event_id_count": 0,
        "null_source_event_seq_count": 0,
        "non_integral_source_event_id_count": 0,
        "id_collision_count": 0,
        "max_source_event_id": 0,
    }
    source_event_ids: list[int] = []
    for source_name, items in sources:
        is_incident = source_name != "events"
        for event in items:
            stats["raw_rows_seen"] += 1
            if is_incident:
                stats["incident_rows_seen"] += 1
            raw_id = event.get("id")
            raw_seq = event.get("eventId")
            if raw_id is None:
                stats["null_source_event_id_count"] += 1
                continue
            if raw_seq is None:
                stats["null_source_event_seq_count"] += 1
                continue
            numeric_id = float(raw_id)
            source_event_id = int(numeric_id)
            if numeric_id != float(source_event_id):
                stats["non_integral_source_event_id_count"] += 1
                continue
            source_event_seq = int(raw_seq)
            key = (source_event_id, source_event_seq)
            if key in seen:
                stats["duplicate_rows_dropped"] += 1
                stats["duplicates_by_source"][source_name] += 1
                if is_incident:
                    stats["incident_rows_deduped"] += 1
                continue
            seen[key] = event
            if not is_incident:
                source_event_ids.append(source_event_id)
    stats["unique_events"] = len(seen)
    stats["id_collision_count"] = len(source_event_ids) - len(set(source_event_ids))
    stats["max_source_event_id"] = max((key[0] for key in seen), default=0)
    return seen, stats


def build_match_event_rows(
    match_id: int,
    match_data: dict[str, Any],
    seen: dict[tuple[int, int], dict[str, Any]],
) -> list[dict[str, Any]]:
    """Map deduped events into match_events rows keyed by (match, id, seq)."""
    home_id = int(match_data["home"]["teamId"])
    away_id = int(match_data["away"]["teamId"])
    rows: list[dict[str, Any]] = []
    for (source_event_id, source_event_seq), event in seen.items():
        team_id = event.get("teamId")
        team_id_int = int(team_id) if team_id is not None else None
        if team_id_int == home_id:
            side: str | None = "home"
        elif team_id_int == away_id:
            side = "away"
        else:
            side = None
        event_type = _event_type(event)
        qualifiers = _qualifiers(event)
        rows.append(
            {
                "whoscored_match_id": match_id,
                "source_event_id": int(source_event_id),
                "source_event_seq": int(source_event_seq),
                "minute": int(event["minute"]) if event.get("minute") is not None else None,
                "expanded_minute": (
                    int(event["expandedMinute"])
                    if event.get("expandedMinute") is not None
                    else None
                ),
                "period": _event_period_value(event),
                "period_name": _event_period_name(event),
                "second": int(event["second"]) if event.get("second") is not None else None,
                "team_id": team_id_int,
                "side": side,
                "player_id": int(event["playerId"]) if event.get("playerId") is not None else None,
                "related_player_id": (
                    int(event["relatedPlayerId"])
                    if event.get("relatedPlayerId") is not None
                    else None
                ),
                "event_type": event_type,
                "outcome_type": str((event.get("outcomeType") or {}).get("displayName") or ""),
                "is_goal": bool(event.get("isGoal")) or event_type == "Goal",
                "is_shot": bool(event.get("isShot")),
                "is_own_goal": _event_is_own_goal(event),
                "card_type": (event.get("cardType") or {}).get("displayName"),
                "x": float(event["x"]) if event.get("x") is not None else None,
                "y": float(event["y"]) if event.get("y") is not None else None,
                "end_x": float(event["endX"]) if event.get("endX") is not None else None,
                "end_y": float(event["endY"]) if event.get("endY") is not None else None,
                "qualifiers_json": json.dumps(
                    qualifiers, ensure_ascii=False, separators=(",", ":")
                ),
            }
        )
    rows.sort(
        key=lambda row: (
            row["expanded_minute"] if row["expanded_minute"] is not None else -1,
            row["minute"] if row["minute"] is not None else -1,
            row["second"] if row["second"] is not None else -1,
            row["source_event_id"],
            row["source_event_seq"],
        )
    )
    return rows


def _sum_stat_map(buckets: Any) -> int:
    """Sum a native minute -> count map into a non-negative integer."""
    if not isinstance(buckets, dict):
        return 0
    total = 0.0
    for value in buckets.values():
        if value is None:
            continue
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"non-finite stat bucket value: {value!r}")
        total += number
    rounded = round(total)
    if abs(total - rounded) > 1e-6:
        raise ValueError(f"non-integer additive stat total: {total!r}")
    return int(rounded)


def _final_rating(ratings: Any) -> tuple[float | None, int | None]:
    """Select the last sparse ratings snapshot by maximum numeric minute key."""
    if not isinstance(ratings, dict) or not ratings:
        return None, None
    parsed = [(int(key), float(value)) for key, value in ratings.items()]
    minute, value = max(parsed, key=lambda item: item[0])
    return value, minute


def _ratio(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator * 100.0 / denominator, 2)


def parse_match_centre_data(
    match_id: int,
    match_data: dict[str, Any],
    *,
    raw_sha256: str,
    updated_at: datetime,
) -> ParsedMatch:
    """Derive player_match_stats + match_events rows from matchCentreData."""
    home = match_data["home"]
    away = match_data["away"]
    home_id = int(home["teamId"])
    away_id = int(away["teamId"])
    max_period = int(match_data.get("maxPeriod") or 0)
    raw_period_limits = match_data.get("periodMinuteLimits") or {}
    period_limits = {str(key): int(value) for key, value in raw_period_limits.items()}
    cap = minutes_cap(max_period, period_limits)

    score_text = str(match_data.get("ftScore") or match_data.get("score") or "")
    score_parts = [part.strip() for part in score_text.split(":")]
    if len(score_parts) != 2:
        raise ValueError(f"cannot parse ftScore {score_text!r}")
    ft_score = (int(score_parts[0]), int(score_parts[1]))

    seen, event_stats = dedupe_match_events(match_data)
    if event_stats["null_source_event_id_count"] or event_stats["null_source_event_seq_count"]:
        raise ValueError(f"null source event id/seq in match {match_id}: {event_stats}")
    if event_stats["non_integral_source_event_id_count"]:
        raise ValueError(f"non-integral source event id in match {match_id}: {event_stats}")

    event_rows = build_match_event_rows(match_id, match_data, seen)

    goals: Counter[int] = Counter()
    assists: Counter[int] = Counter()
    yellow: Counter[int] = Counter()
    red: Counter[int] = Counter()
    sub_on: dict[int, int] = {}
    sub_off: dict[int, int] = {}
    red_minute: dict[int, int] = {}
    team_goals: Counter[int] = Counter()
    own_goals_total = 0
    card_events_total = 0
    substitution_on_events = 0
    substitution_off_events = 0

    for event in seen.values():
        event_type = _event_type(event)
        expanded = event.get("expandedMinute")
        expanded_minute = int(expanded) if expanded is not None else None
        player_id = int(event["playerId"]) if event.get("playerId") is not None else None
        related_id = (
            int(event["relatedPlayerId"]) if event.get("relatedPlayerId") is not None else None
        )
        team_id = int(event["teamId"]) if event.get("teamId") is not None else None

        if event_type == "Goal" or bool(event.get("isGoal")):
            is_own_goal = _event_is_own_goal(event)
            if is_own_goal:
                own_goals_total += 1
                if team_id == home_id:
                    beneficiary = away_id
                elif team_id == away_id:
                    beneficiary = home_id
                else:
                    raise ValueError(f"own goal for unknown team {team_id} in match {match_id}")
                team_goals[beneficiary] += 1
            else:
                if team_id is None:
                    raise ValueError(f"goal without teamId in match {match_id}")
                team_goals[team_id] += 1
                if player_id is not None:
                    goals[player_id] += 1
                if related_id is not None:
                    assists[related_id] += 1

        if event_type == "Card":
            card_events_total += 1
            card_type = (event.get("cardType") or {}).get("displayName")
            if player_id is not None:
                if card_type == "Yellow":
                    yellow[player_id] += 1
                elif card_type in {"SecondYellow", "YellowRed", "Red", "RedCard"}:
                    red[player_id] += 1
                    if expanded_minute is not None:
                        previous = red_minute.get(player_id)
                        red_minute[player_id] = (
                            min(previous, expanded_minute)
                            if previous is not None
                            else expanded_minute
                        )

        if event_type == "SubstitutionOn" and player_id is not None:
            substitution_on_events += 1
            if expanded_minute is not None:
                previous = sub_on.get(player_id)
                sub_on[player_id] = (
                    min(previous, expanded_minute) if previous is not None else expanded_minute
                )
        if event_type == "SubstitutionOff" and player_id is not None:
            substitution_off_events += 1
            if expanded_minute is not None:
                previous = sub_off.get(player_id)
                sub_off[player_id] = (
                    min(previous, expanded_minute) if previous is not None else expanded_minute
                )

    rows: list[dict[str, Any]] = []
    roster_ids: set[int] = set()
    metadata_minute_mismatches = 0
    for side, team in (("home", home), ("away", away)):
        team_id = int(team["teamId"])
        players = team.get("players") or []
        for player in players:
            player_id = int(player["playerId"])
            roster_ids.add(player_id)
            stats = player.get("stats") or {}
            is_starter = bool(player.get("isFirstEleven", False))
            minutes = compute_minutes_played(
                is_starter=is_starter,
                sub_on_minute=sub_on.get(player_id),
                sub_off_minute=sub_off.get(player_id),
                red_minute=red_minute.get(player_id),
                cap=cap,
            )
            # Cross-check event-derived substitution minutes against metadata when present.
            meta_in = player.get("subbedInExpandedMinute")
            if meta_in is not None and sub_on.get(player_id) != int(meta_in):
                metadata_minute_mismatches += 1
            meta_out = player.get("subbedOutExpandedMinute")
            if meta_out is not None and sub_off.get(player_id) != int(meta_out):
                metadata_minute_mismatches += 1

            row: dict[str, Any] = {
                "whoscored_match_id": int(match_id),
                "whoscored_player_id": player_id,
                "whoscored_team_id": team_id,
                "side": side,
                "player_name": player.get("name"),
                "shirt_no": int(player["shirtNo"]) if player.get("shirtNo") is not None else None,
                "position": player.get("position"),
                "is_starter": is_starter,
                "is_man_of_the_match": bool(player.get("isManOfTheMatch", False)),
                "minutes_played": int(minutes),
                "goals": int(goals.get(player_id, 0)),
                "assists": int(assists.get(player_id, 0)),
                "yellow_cards": int(yellow.get(player_id, 0)),
                "red_cards": int(red.get(player_id, 0)),
            }
            appeared = bool(stats) or minutes > 0 or player_id in sub_on
            row["appeared"] = bool(appeared)
            row["is_unused_bench"] = bool(not is_starter and not appeared)

            final_rating, rating_minute = _final_rating(stats.get("ratings"))
            row["final_rating"] = final_rating
            row["rating_minute"] = rating_minute

            row[POSSESSION_COLUMN] = _sum_stat_map(stats.get(POSSESSION_SOURCE_KEY))
            for source_key, column in NATIVE_ADDITIVE_COLUMN_MAP.items():
                row[column] = _sum_stat_map(stats.get(source_key))
            for column, (numerator_column, denominator_column) in RATIO_COLUMNS.items():
                row[column] = _ratio(row[numerator_column], row[denominator_column])

            row["raw_sha256"] = raw_sha256
            row["updated_at"] = updated_at
            rows.append(row)

    unknown_event_players = sorted(
        (set(goals) | set(assists) | set(yellow) | set(red)) - roster_ids
    )
    if unknown_event_players:
        raise ValueError(
            f"event-derived player ids not in match {match_id} roster: {unknown_event_players}"
        )
    if metadata_minute_mismatches:
        raise ValueError(
            f"substitution metadata/event minute mismatches in match {match_id}: "
            f"{metadata_minute_mismatches}"
        )

    home_goals = int(team_goals.get(home_id, 0))
    away_goals = int(team_goals.get(away_id, 0))
    reconciliation = {
        "whoscored_match_id": int(match_id),
        "home_team_id": home_id,
        "away_team_id": away_id,
        "ft_score": f"{ft_score[0]} : {ft_score[1]}",
        "home_goals_from_events": home_goals,
        "away_goals_from_events": away_goals,
        "matches_ft_score": (home_goals, away_goals) == ft_score,
        "player_goals_total": sum(int(row["goals"]) for row in rows),
        "own_goals_total": own_goals_total,
        "assists_total": sum(int(row["assists"]) for row in rows),
        "yellow_cards_total": sum(int(row["yellow_cards"]) for row in rows),
        "red_cards_total": sum(int(row["red_cards"]) for row in rows),
        "card_events_total": card_events_total,
        "substitution_on_events": substitution_on_events,
        "substitution_off_events": substitution_off_events,
    }
    if not reconciliation["matches_ft_score"]:
        raise ValueError(f"event-derived goals do not match ftScore: {reconciliation}")

    summary = {
        "event_stats": event_stats,
        "team_goal_reconciliation": reconciliation,
        "minutes_cap": cap,
        "period_minute_limits": period_limits,
        "starters": sum(1 for row in rows if row["is_starter"]),
        "appeared": sum(1 for row in rows if row["appeared"]),
        "unused_bench": sum(1 for row in rows if row["is_unused_bench"]),
        "final_rating_present": sum(1 for row in rows if row["final_rating"] is not None),
        "metadata_sub_minute_mismatches": metadata_minute_mismatches,
    }
    return ParsedMatch(
        whoscored_match_id=int(match_id),
        home_team_id=home_id,
        away_team_id=away_id,
        ft_score=ft_score,
        max_period=max_period,
        minutes_cap=cap,
        period_minute_limits=period_limits,
        player_rows=rows,
        event_rows=event_rows,
        summary=summary,
    )


def minutes_formula_synthetic_checks() -> list[dict[str, Any]]:
    """Exercise minute caps including 105/120 and a synthetic straight red."""
    checks: list[dict[str, Any]] = []

    def add(name: str, actual: int, expected: int) -> None:
        checks.append(
            {"check": name, "expected": expected, "actual": actual, "passed": actual == expected}
        )

    add("maxPeriod=2 cap -> 90", minutes_cap(2, {"1": 45, "2": 90, "3": 105, "4": 120}), 90)
    add("maxPeriod=3 cap -> 105", minutes_cap(3, {"1": 45, "2": 90, "3": 105, "4": 120}), 105)
    add("maxPeriod=4 cap -> 120", minutes_cap(4, {"1": 45, "2": 90, "3": 105, "4": 120}), 120)
    add(
        "starter full regulation match",
        compute_minutes_played(
            is_starter=True, sub_on_minute=None, sub_off_minute=None, red_minute=None, cap=90
        ),
        90,
    )
    add(
        "starter subbed off at expandedMinute 64",
        compute_minutes_played(
            is_starter=True, sub_on_minute=None, sub_off_minute=64, red_minute=None, cap=90
        ),
        64,
    )
    add(
        "substitute on at 64, plays to 90",
        compute_minutes_played(
            is_starter=False, sub_on_minute=64, sub_off_minute=None, red_minute=None, cap=90
        ),
        26,
    )
    add(
        "starter sent off (second yellow) at 57",
        compute_minutes_played(
            is_starter=True, sub_on_minute=None, sub_off_minute=None, red_minute=57, cap=90
        ),
        57,
    )
    add(
        "synthetic straight red at 30",
        compute_minutes_played(
            is_starter=True, sub_on_minute=None, sub_off_minute=None, red_minute=30, cap=90
        ),
        30,
    )
    add(
        "unused bench player",
        compute_minutes_played(
            is_starter=False, sub_on_minute=None, sub_off_minute=None, red_minute=None, cap=90
        ),
        0,
    )
    add(
        "extra time starter, maxPeriod=3 cap 105",
        compute_minutes_played(
            is_starter=True, sub_on_minute=None, sub_off_minute=None, red_minute=None, cap=105
        ),
        105,
    )
    add(
        "extra time starter, maxPeriod=4 cap 120",
        compute_minutes_played(
            is_starter=True, sub_on_minute=None, sub_off_minute=None, red_minute=None, cap=120
        ),
        120,
    )
    return checks


# ---------------------------------------------------------------------------
# SQLite operational state
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Job:
    """One row of the scrape_jobs state machine."""

    whoscored_match_id: int
    whoscored_competition_id: int | None
    whoscored_season_id: int | None
    kickoff_time: str
    status: str
    fetch_attempts: int
    parse_attempts: int
    extra_time_checks: int
    started_at: str | None
    next_check_at: str | None
    raw_path: str | None
    raw_sha256: str | None
    fetched_at: str | None
    parsed_at: str | None
    last_error: str | None
    updated_at: str


@dataclass(frozen=True)
class WorkItem:
    """One claimed unit of work."""

    job: Job
    phase: Literal["fetch"]


def _row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        whoscored_match_id=int(row["whoscored_match_id"]),
        whoscored_competition_id=row["whoscored_competition_id"],
        whoscored_season_id=row["whoscored_season_id"],
        kickoff_time=str(row["kickoff_time"]),
        status=str(row["status"]),
        fetch_attempts=int(row["fetch_attempts"]),
        parse_attempts=int(row["parse_attempts"]),
        extra_time_checks=int(row["extra_time_checks"]),
        started_at=row["started_at"],
        next_check_at=row["next_check_at"],
        raw_path=row["raw_path"],
        raw_sha256=row["raw_sha256"],
        fetched_at=row["fetched_at"],
        parsed_at=row["parsed_at"],
        last_error=row["last_error"],
        updated_at=str(row["updated_at"]),
    )


def _job_to_dict(job: Job) -> dict[str, Any]:
    return {
        "whoscored_match_id": job.whoscored_match_id,
        "whoscored_competition_id": job.whoscored_competition_id,
        "whoscored_season_id": job.whoscored_season_id,
        "kickoff_time": job.kickoff_time,
        "status": job.status,
        "fetch_attempts": job.fetch_attempts,
        "parse_attempts": job.parse_attempts,
        "extra_time_checks": job.extra_time_checks,
        "started_at": job.started_at,
        "next_check_at": job.next_check_at,
        "raw_path": job.raw_path,
        "raw_sha256": job.raw_sha256,
        "fetched_at": job.fetched_at,
        "parsed_at": job.parsed_at,
        "last_error": job.last_error,
        "updated_at": job.updated_at,
    }


class MockOpsStore:
    """Small SQLite WAL state machine mirroring the Phase 0 ops transitions."""

    def __init__(self, path: Path, *, post_match_offset_minutes: int) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.post_match_offset_minutes = post_match_offset_minutes
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA synchronous = FULL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.executescript(OPS_SCHEMA)
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.isolation_level = None

    @contextlib.contextmanager
    def _immediate(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except Exception:
            with contextlib.suppress(Exception):
                self._conn.execute("ROLLBACK")
            raise
        try:
            self._conn.execute("COMMIT")
        except Exception:
            with contextlib.suppress(Exception):
                self._conn.execute("ROLLBACK")
            raise

    def _event(
        self,
        conn: sqlite3.Connection,
        match_id: int,
        old_status: str | None,
        new_status: str,
        attempt: int,
        error_code: str | None,
        created_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO scrape_job_events (
                whoscored_match_id, old_status, new_status, attempt, error_code, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (match_id, old_status, new_status, attempt, error_code, created_at),
        )

    def enqueue(
        self,
        whoscored_match_id: int,
        kickoff_time: datetime,
        *,
        whoscored_competition_id: int | None,
        whoscored_season_id: int | None,
        now: datetime,
    ) -> bool:
        kickoff = kickoff_time.astimezone(UTC)
        normalized_kickoff = to_iso(kickoff)
        first_check = to_iso(kickoff + timedelta(minutes=self.post_match_offset_minutes))
        stamp = to_iso(now)
        with self._immediate() as conn:
            cursor = conn.execute(
                """
                INSERT INTO scrape_jobs (
                    whoscored_match_id, whoscored_competition_id, whoscored_season_id,
                    kickoff_time, status, fetch_attempts, parse_attempts,
                    extra_time_checks, next_check_at, updated_at
                ) VALUES (?, ?, ?, ?, 'pending', 0, 0, 0, ?, ?)
                ON CONFLICT (whoscored_match_id) DO NOTHING
                """,
                (
                    whoscored_match_id,
                    whoscored_competition_id,
                    whoscored_season_id,
                    normalized_kickoff,
                    first_check,
                    stamp,
                ),
            )
            inserted = cursor.rowcount == 1
            if inserted:
                self._event(conn, whoscored_match_id, None, "pending", 0, None, stamp)
        return inserted

    def claim_next_due(self, *, now: datetime) -> WorkItem | None:
        now_iso = to_iso(now)
        with self._immediate() as conn:
            row = conn.execute(
                """
                SELECT * FROM scrape_jobs
                WHERE status = 'pending'
                  AND (next_check_at IS NULL OR next_check_at <= ?)
                ORDER BY kickoff_time, whoscored_match_id
                LIMIT 1
                """,
                (now_iso,),
            ).fetchone()
            if row is None:
                return None
            job = _row_to_job(row)
            attempt = job.fetch_attempts + 1
            conn.execute(
                """
                UPDATE scrape_jobs
                SET status = 'in_progress',
                    fetch_attempts = ?,
                    started_at = ?,
                    next_check_at = NULL,
                    last_error = NULL,
                    updated_at = ?
                WHERE whoscored_match_id = ?
                """,
                (attempt, now_iso, now_iso, job.whoscored_match_id),
            )
            self._event(
                conn,
                job.whoscored_match_id,
                "pending",
                "in_progress",
                attempt,
                None,
                now_iso,
            )
            updated = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (job.whoscored_match_id,),
            ).fetchone()
            assert updated is not None
            return WorkItem(job=_row_to_job(updated), phase="fetch")

    def mark_fetched(
        self,
        whoscored_match_id: int,
        *,
        raw_path: str,
        raw_sha256: str,
        now: datetime,
    ) -> Job:
        now_iso = to_iso(now)
        with self._immediate() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (whoscored_match_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown match {whoscored_match_id}")
            job = _row_to_job(row)
            if job.status != "in_progress":
                raise ValueError(f"cannot mark fetched from status {job.status!r}")
            conn.execute(
                """
                UPDATE scrape_jobs
                SET status = 'fetched',
                    raw_path = ?,
                    raw_sha256 = ?,
                    fetched_at = ?,
                    last_error = NULL,
                    next_check_at = NULL,
                    updated_at = ?
                WHERE whoscored_match_id = ?
                """,
                (raw_path, raw_sha256, now_iso, now_iso, whoscored_match_id),
            )
            self._event(
                conn,
                whoscored_match_id,
                "in_progress",
                "fetched",
                job.fetch_attempts,
                None,
                now_iso,
            )
        return self.get_job(whoscored_match_id)

    def mark_parsed(self, whoscored_match_id: int, *, now: datetime) -> Job:
        now_iso = to_iso(now)
        with self._immediate() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (whoscored_match_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown match {whoscored_match_id}")
            job = _row_to_job(row)
            if job.status != "fetched":
                raise ValueError(f"cannot mark parsed from status {job.status!r}")
            conn.execute(
                """
                UPDATE scrape_jobs
                SET status = 'parsed',
                    parsed_at = ?,
                    started_at = NULL,
                    next_check_at = NULL,
                    last_error = NULL,
                    updated_at = ?
                WHERE whoscored_match_id = ?
                """,
                (now_iso, now_iso, whoscored_match_id),
            )
            self._event(
                conn,
                whoscored_match_id,
                "fetched",
                "parsed",
                job.parse_attempts,
                None,
                now_iso,
            )
        return self.get_job(whoscored_match_id)

    def get_job(self, whoscored_match_id: int) -> Job:
        row = self._conn.execute(
            "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
            (whoscored_match_id,),
        ).fetchone()
        if row is None:
            raise KeyError(whoscored_match_id)
        return _row_to_job(row)

    def list_jobs(self) -> list[Job]:
        rows = self._conn.execute(
            "SELECT * FROM scrape_jobs ORDER BY kickoff_time, whoscored_match_id"
        ).fetchall()
        return [_row_to_job(row) for row in rows]

    def list_events(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM scrape_job_events ORDER BY event_id").fetchall()
        return [dict(row) for row in rows]

    def events_for_match(self, whoscored_match_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM scrape_job_events WHERE whoscored_match_id = ? ORDER BY event_id",
            (whoscored_match_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def counts(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS n FROM scrape_jobs GROUP BY status ORDER BY status"
        ).fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}

    def close(self) -> None:
        self._conn.close()


# ---------------------------------------------------------------------------
# DuckDB analytical store
# ---------------------------------------------------------------------------


class MockAnalyticsStore:
    """Owns the mock DuckDB file and idempotent transactional upserts."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._conn = duckdb.connect(
            str(path),
            config={
                "autoinstall_known_extensions": False,
                "autoload_known_extensions": False,
            },
        )
        self._conn.execute("SET TimeZone = 'UTC'")
        self._conn.execute(
            player_match_stats_ddl()
            + match_events_ddl()
            + standings_snapshots_ddl()
            + season_stats_ddl()
        )

    def _rollback_quietly(self) -> None:
        with contextlib.suppress(Exception):
            self._conn.execute("ROLLBACK")

    def _commit(self) -> None:
        try:
            self._conn.execute("COMMIT")
        except Exception:
            self._rollback_quietly()
            raise

    def upsert_match(self, parsed: ParsedMatch, *, now: datetime) -> None:
        """Replace one match's player rows and events in one transaction."""
        player_rows = [
            tuple(row[column] for column in PLAYER_MATCH_COLUMNS) for row in parsed.player_rows
        ]
        event_rows = [
            tuple(row[column] for column in MATCH_EVENT_COLUMNS) for row in parsed.event_rows
        ]
        player_cols_sql = ", ".join(f'"{column}"' for column in PLAYER_MATCH_COLUMNS)
        event_cols_sql = ", ".join(f'"{column}"' for column in MATCH_EVENT_COLUMNS)
        match_id_literal = sql_literal(parsed.whoscored_match_id)
        self._conn.execute("BEGIN TRANSACTION")
        try:
            self._conn.execute(
                f"DELETE FROM player_match_stats WHERE whoscored_match_id = {match_id_literal}"
            )
            self._conn.execute(
                f"DELETE FROM match_events WHERE whoscored_match_id = {match_id_literal}"
            )
            if player_rows:
                self._conn.execute(
                    f"INSERT INTO player_match_stats ({player_cols_sql}) VALUES {values_sql(player_rows)}"
                )
            if event_rows:
                self._conn.execute(
                    f"INSERT INTO match_events ({event_cols_sql}) VALUES {values_sql(event_rows)}"
                )
            self._commit()
        except Exception:
            self._rollback_quietly()
            raise

    def upsert_standings(
        self,
        payload: StandingsPayload,
        *,
        raw_sha256: str,
        observed_at: datetime,
    ) -> int:
        """Replace one validated daily Overall standings slice."""
        rows = [
            (
                payload.whoscored_competition_id,
                payload.whoscored_season_id,
                payload.snapshot_date,
                row.whoscored_team_id,
                row.team_name,
                row.rank,
                row.points,
                row.played,
                row.won,
                row.drawn,
                row.lost,
                row.goals_for,
                row.goals_against,
                row.goal_difference,
                row.form,
                raw_sha256,
                observed_at,
            )
            for row in payload.rows
        ]
        columns_sql = ", ".join(f'"{column}"' for column in STANDINGS_COLUMNS)
        self._conn.execute("BEGIN TRANSACTION")
        try:
            self._conn.execute(
                f"""
                DELETE FROM standings_snapshots
                WHERE whoscored_competition_id = {sql_literal(payload.whoscored_competition_id)}
                  AND whoscored_season_id = {sql_literal(payload.whoscored_season_id)}
                  AND snapshot_date = {sql_literal(payload.snapshot_date)}
                """
            )
            self._conn.execute(
                f"INSERT INTO standings_snapshots ({columns_sql}) VALUES {values_sql(rows)}"
            )
            self._commit()
        except Exception:
            self._rollback_quietly()
            raise
        return len(rows)

    def upsert_team_season_stats(
        self,
        *,
        snapshot_date: date,
        stage_id: int,
        field: str,
        filter_key: str,
        rows: list[tuple[object, ...]],
    ) -> int:
        """Replace one (snapshot, stage, field, filter_key) team slice."""
        columns_sql = ", ".join(f'"{column}"' for column in TEAM_SEASON_COLUMNS)
        self._conn.execute("BEGIN TRANSACTION")
        try:
            self._conn.execute(
                f"""
                DELETE FROM team_season_stats
                WHERE snapshot_date = {sql_literal(snapshot_date)}
                  AND stage_id = {sql_literal(stage_id)}
                  AND field = {sql_literal(field)}
                  AND filter_key = {sql_literal(filter_key)}
                """
            )
            self._conn.execute(
                f"INSERT INTO team_season_stats ({columns_sql}) VALUES {values_sql(rows)}"
            )
            self._commit()
        except Exception:
            self._rollback_quietly()
            raise
        return len(rows)

    def upsert_player_season_stats(
        self,
        *,
        snapshot_date: date,
        stage_id: int,
        field: str,
        filter_key: str,
        rows: list[tuple[object, ...]],
    ) -> int:
        """Replace one (snapshot, stage, field, filter_key) player slice."""
        columns_sql = ", ".join(f'"{column}"' for column in PLAYER_SEASON_COLUMNS)
        self._conn.execute("BEGIN TRANSACTION")
        try:
            self._conn.execute(
                f"""
                DELETE FROM player_season_stats
                WHERE snapshot_date = {sql_literal(snapshot_date)}
                  AND stage_id = {sql_literal(stage_id)}
                  AND field = {sql_literal(field)}
                  AND filter_key = {sql_literal(filter_key)}
                """
            )
            self._conn.execute(
                f"INSERT INTO player_season_stats ({columns_sql}) VALUES {values_sql(rows)}"
            )
            self._commit()
        except Exception:
            self._rollback_quietly()
            raise
        return len(rows)

    def query_dicts(
        self, sql: str, params: list[object] | tuple[object, ...] = ()
    ) -> list[dict[str, Any]]:
        cursor = self._conn.execute(sql, params)
        columns = [description[0] for description in cursor.description]
        rows = cursor.fetchall()
        return [dict(zip(columns, row, strict=True)) for row in rows]

    def scalar(self, sql: str, params: list[object] | tuple[object, ...] = ()) -> Any:
        row = self._conn.execute(sql, params).fetchone()
        return None if row is None else row[0]

    def row_count(self, table: str) -> int:
        allowed = {
            "player_match_stats",
            "match_events",
            "standings_snapshots",
            "team_season_stats",
            "player_season_stats",
        }
        if table not in allowed:
            raise ValueError(f"unknown table: {table}")
        return int(self.scalar(f"SELECT COUNT(*) FROM {table}") or 0)

    def close(self) -> None:
        self._conn.close()


# ---------------------------------------------------------------------------
# Checkpoint helpers
# ---------------------------------------------------------------------------

CheckpointKey = tuple[str, str, int, str, str, str, str, str]


def checkpoint_key(spec: SweepSpec, sweep_date: date) -> CheckpointKey:
    return (
        sweep_date.isoformat(),
        spec.entity_scope,
        spec.stage_id,
        spec.category,
        spec.subcategory,
        spec.field,
        spec.accumulation,
        spec.filter_key,
    )


def create_checkpoint_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(CHECKPOINT_SCHEMA)


def _checkpoint_row_dict(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    raw_params = result.pop("request_params_json", None)
    if raw_params is not None:
        result["request_params"] = json.loads(raw_params)
    return result


def get_checkpoint(conn: sqlite3.Connection, key: CheckpointKey) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT * FROM stats_checkpoints
        WHERE sweep_date = ? AND entity_scope = ? AND stage_id = ?
          AND category = ? AND subcategory = ? AND field = ?
          AND accumulation = ? AND filter_key = ?
        """,
        key,
    ).fetchone()
    if row is None:
        raise KeyError(key)
    return _checkpoint_row_dict(row)


def list_checkpoints(
    conn: sqlite3.Connection, *, status: str | None = None
) -> list[dict[str, Any]]:
    if status is None:
        rows = conn.execute("SELECT * FROM stats_checkpoints ORDER BY rowid").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM stats_checkpoints WHERE status = ? ORDER BY rowid", (status,)
        ).fetchall()
    return [_checkpoint_row_dict(row) for row in rows]


def checkpoint_status_counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM stats_checkpoints GROUP BY status ORDER BY status"
    ).fetchall()
    return {str(row["status"]): int(row["n"]) for row in rows}


def insert_pending_checkpoint(
    conn: sqlite3.Connection, spec: SweepSpec, sweep_date: date, now: datetime
) -> None:
    stamp = to_iso(now)
    conn.execute(
        """
        INSERT INTO stats_checkpoints (
            sweep_date, entity_scope, stage_id, category, subcategory,
            field, accumulation, filter_key, named_state, status,
            request_params_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
        """,
        (
            sweep_date.isoformat(),
            spec.entity_scope,
            spec.stage_id,
            spec.category,
            spec.subcategory,
            spec.field,
            spec.accumulation,
            spec.filter_key,
            spec.named_state,
            json.dumps(spec.request_params, sort_keys=True, separators=(",", ":")),
            stamp,
            stamp,
        ),
    )


def mark_checkpoint_fetched(
    conn: sqlite3.Connection,
    key: CheckpointKey,
    artifact: dict[str, Any],
    now: datetime,
) -> None:
    stamp = to_iso(now)
    with conn:
        cursor = conn.execute(
            """
            UPDATE stats_checkpoints
            SET status = 'fetched',
                fetch_attempts = fetch_attempts + 1,
                raw_path = ?,
                raw_sha256 = ?,
                uncompressed_sha256 = ?,
                fetched_at = ?,
                last_error = NULL,
                updated_at = ?
            WHERE sweep_date = ? AND entity_scope = ? AND stage_id = ?
              AND category = ? AND subcategory = ? AND field = ?
              AND accumulation = ? AND filter_key = ? AND status = 'pending'
            """,
            (
                artifact["path"],
                artifact["raw_sha256"],
                artifact["uncompressed_sha256"],
                stamp,
                stamp,
                *key,
            ),
        )
    if cursor.rowcount != 1:
        raise RuntimeError(f"expected to mark pending checkpoint fetched: {key}")


def increment_checkpoint_parse_attempts(
    conn: sqlite3.Connection, key: CheckpointKey, now: datetime
) -> None:
    with conn:
        cursor = conn.execute(
            """
            UPDATE stats_checkpoints
            SET parse_attempts = parse_attempts + 1,
                updated_at = ?
            WHERE sweep_date = ? AND entity_scope = ? AND stage_id = ?
              AND category = ? AND subcategory = ? AND field = ?
              AND accumulation = ? AND filter_key = ? AND status = 'fetched'
            """,
            (to_iso(now), *key),
        )
    if cursor.rowcount != 1:
        raise RuntimeError(f"expected fetched checkpoint for parse attempt: {key}")


def mark_checkpoint_parse_error(
    conn: sqlite3.Connection, key: CheckpointKey, error_text: str, now: datetime
) -> None:
    with conn:
        conn.execute(
            """
            UPDATE stats_checkpoints
            SET last_error = ?,
                updated_at = ?
            WHERE sweep_date = ? AND entity_scope = ? AND stage_id = ?
              AND category = ? AND subcategory = ? AND field = ?
              AND accumulation = ? AND filter_key = ? AND status = 'fetched'
            """,
            (error_text, to_iso(now), *key),
        )


def mark_checkpoint_done(
    conn: sqlite3.Connection,
    key: CheckpointKey,
    *,
    rows_parsed: int,
    now: datetime,
) -> None:
    stamp = to_iso(now)
    with conn:
        cursor = conn.execute(
            """
            UPDATE stats_checkpoints
            SET status = 'done',
                rows_parsed = ?,
                last_error = NULL,
                done_at = ?,
                updated_at = ?
            WHERE sweep_date = ? AND entity_scope = ? AND stage_id = ?
              AND category = ? AND subcategory = ? AND field = ?
              AND accumulation = ? AND filter_key = ? AND status = 'fetched'
            """,
            (rows_parsed, stamp, stamp, *key),
        )
    if cursor.rowcount != 1:
        raise RuntimeError(f"expected fetched checkpoint to mark done: {key}")


# ---------------------------------------------------------------------------
# xG-only season sweep plan and mock feed
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SweepSpec:
    """One mocked season-stats feed request / checkpoint."""

    entity_scope: Literal["team", "player"]
    stage_id: int
    category: str
    subcategory: str
    field: str
    accumulation: str
    named_state: str
    filter_key: str
    inc_pens: bool
    against: bool
    request_params: dict[str, str]


@dataclass(frozen=True)
class StageDefinition:
    """One captured league stage + its parsed Overall standings rows."""

    league: str
    stage_id: int
    competition_id: int
    season_id: int
    snapshot_date: date
    payload: StandingsPayload


class InjectedParseError(RuntimeError):
    """Raised once to simulate a transient parser failure after fetched."""


def _canonical_filter_key(*, inc_pens: bool, against: bool) -> str:
    return f"against={int(against)}&incPens={int(inc_pens)}"


def build_sweep_plan(stages: list[StageDefinition], sweep_date: date) -> list[SweepSpec]:
    """Return 15 requests/stage: team xG 9 (3 states x 3 splits) + player 6."""
    team_states = (
        ("all_for", True, False),
        ("exclude_penalties_for", False, False),
        ("against", False, True),
    )
    player_states = (
        ("all", True, False),
        ("exclude_penalties", False, False),
    )
    plan: list[SweepSpec] = []
    for stage in stages:
        for state_name, inc_pens, against in team_states:
            for field in SPLITS:
                plan.append(
                    SweepSpec(
                        entity_scope="team",
                        stage_id=stage.stage_id,
                        category="xg-teamstats",
                        subcategory="summary",
                        field=field,
                        accumulation="per_game",
                        named_state=state_name,
                        filter_key=_canonical_filter_key(inc_pens=inc_pens, against=against),
                        inc_pens=inc_pens,
                        against=against,
                        request_params={
                            "category": "xg-teamstats",
                            "subcategory": "summary",
                            "statsAccumulationType": "0",
                            "field": field,
                            "stageId": str(stage.stage_id),
                            "incPens": str(inc_pens).lower(),
                            "against": str(against).lower(),
                        },
                    )
                )
        for state_name, inc_pens, against in player_states:
            for field in SPLITS:
                plan.append(
                    SweepSpec(
                        entity_scope="player",
                        stage_id=stage.stage_id,
                        category="xg-stats",
                        subcategory="summary",
                        field=field,
                        accumulation="per_game",
                        named_state=state_name,
                        filter_key=_canonical_filter_key(inc_pens=inc_pens, against=against),
                        inc_pens=inc_pens,
                        against=against,
                        request_params={
                            "category": "xg-stats",
                            "subcategory": "summary",
                            "statsAccumulationType": "0",
                            "field": field,
                            "stageId": str(stage.stage_id),
                            "incPens": str(inc_pens).lower(),
                            # The player feed has no against parameter; against=0 is
                            # still recorded in filter_key for uniform state identity.
                        },
                    )
                )
    _ = sweep_date
    return plan


def stable_unit(*parts: object) -> float:
    """Deterministic value in [0, 1) derived from SHA-256 of the parts."""
    digest = hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def _field_xg_adjustment(field: str) -> float:
    return {"Overall": 0.0, "Home": 0.9, "Away": -0.7}[field]


def mock_team_xg_value(stage_id: int, team_id: int, state_name: str, field: str) -> float:
    """Synthetic but deterministic xG value for one state/split (mock only)."""
    base = round(4.0 + 22.0 * stable_unit("team", stage_id, team_id, field), 3)
    adjustment = _field_xg_adjustment(field)
    all_val = round(max(0.1, base + adjustment + 0.4), 3)
    penalty = round(0.2 + 1.1 * stable_unit("team-pen", stage_id, team_id, field), 3)
    excl_val = round(max(0.1, base + adjustment - penalty), 3)
    against_val = round(max(0.1, 0.55 * base - 0.35 * adjustment + 1.7), 3)
    if against_val in (all_val, excl_val):
        against_val = round(against_val + 0.137, 3)
    if state_name == "all_for":
        return all_val
    if state_name == "exclude_penalties_for":
        return excl_val
    if state_name == "against":
        return against_val
    raise ValueError(f"unknown team state {state_name!r}")


def mock_players_for_stage(stage: StageDefinition) -> list[dict[str, Any]]:
    """Build the deterministic mock player universe (3 per team) for one stage."""
    players: list[dict[str, Any]] = []
    positions = ("GK", "DF", "MF", "FW")
    for team_index, team in enumerate(stage.payload.rows):
        for slot in range(1, MOCK_PLAYERS_PER_TEAM + 1):
            player_id = stage.stage_id * 1_000_000 + team_index * 10 + slot
            players.append(
                {
                    "player_id": player_id,
                    "player_name": f"{team.team_name} Mock Player {slot}",
                    "team_id": team.whoscored_team_id,
                    "team_name": team.team_name,
                    "position": positions[(team_index + slot) % len(positions)],
                }
            )
    return players


def mock_player_xg_value(stage_id: int, player_id: int, state_name: str, field: str) -> float:
    """Synthetic but deterministic xG value for one player state/split (mock only)."""
    base = round(
        0.4
        + 6.0 * stable_unit("player", stage_id, player_id, field)
        + 0.18 * _field_xg_adjustment(field),
        3,
    )
    if state_name == "all":
        return base
    if state_name == "exclude_penalties":
        penalty = round(0.05 + 0.35 * stable_unit("player-pen", stage_id, player_id, field), 3)
        return round(max(0.01, base - penalty), 3)
    raise ValueError(f"unknown player state {state_name!r}")


def build_mock_feed_response(spec: SweepSpec, stage: StageDefinition) -> dict[str, Any]:
    """Generate one deterministic mocked feed JSON response."""
    if spec.entity_scope == "team":
        rows: list[dict[str, Any]] = []
        for team in stage.payload.rows:
            if spec.field == "Overall":
                matches_played = team.played
            else:
                matches_played = max(1, round(team.played / 2))
            xg = mock_team_xg_value(
                stage.stage_id, team.whoscored_team_id, spec.named_state, spec.field
            )
            rows.append(
                {
                    "teamId": team.whoscored_team_id,
                    "teamName": team.team_name,
                    "matchesPlayed": matches_played,
                    "xG": xg,
                    "xGPerMatch": round(xg / matches_played, 4),
                }
            )
        return {
            "teamTableStats": rows,
            "paging": {"currentPage": 1, "totalPages": 1, "totalResults": len(rows)},
            "statColumns": ["teamId", "teamName", "matchesPlayed", "xG", "xGPerMatch"],
        }
    if spec.entity_scope == "player":
        rows = []
        for player in mock_players_for_stage(stage):
            seed_val = stable_unit(
                "player-minutes", stage.stage_id, player["player_id"], spec.field
            )
            matches_played = 8 + int(seed_val * 11)  # 8..18
            minutes_played = max(1, matches_played * 86 - int(seed_val * 397))
            xg = mock_player_xg_value(
                stage.stage_id, player["player_id"], spec.named_state, spec.field
            )
            rows.append(
                {
                    "playerId": player["player_id"],
                    "playerName": player["player_name"],
                    "teamId": player["team_id"],
                    "teamName": player["team_name"],
                    "position": player["position"],
                    "matchesPlayed": matches_played,
                    "minutesPlayed": minutes_played,
                    "xG": xg,
                    "xGPer90": round(xg * 90.0 / minutes_played, 4),
                }
            )
        return {
            "playerTableStats": rows,
            "paging": {"currentPage": 1, "totalPages": 1, "totalResults": len(rows)},
            "statColumns": [
                "playerId",
                "playerName",
                "teamId",
                "teamName",
                "position",
                "matchesPlayed",
                "minutesPlayed",
                "xG",
                "xGPer90",
            ],
        }
    raise ValueError(f"unknown entity scope {spec.entity_scope!r}")


def mock_fetch_feed_bytes(spec: SweepSpec, stage: StageDefinition) -> bytes:
    """Serialize the deterministic mocked feed response (never touches network)."""
    response = build_mock_feed_response(spec, stage)
    return json.dumps(response, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def _require_number(value: Any, field_name: str, *, minimum: float = 0.0) -> float:
    number = float(value)
    if not math.isfinite(number) or number < minimum:
        raise ValueError(f"invalid {field_name}: {value!r}")
    return number


def parse_feed_payload_and_upsert(
    spec: SweepSpec,
    *,
    raw: bytes,
    raw_sha256: str,
    stage: StageDefinition,
    snapshot_date: date,
    now: datetime,
    analytics: MockAnalyticsStore,
) -> int:
    """Validate one feed JSON payload and idempotently upsert its slice."""
    payload = json.loads(raw.decode("utf-8"))
    if spec.entity_scope == "team":
        rows = payload.get("teamTableStats")
        if not isinstance(rows, list) or not rows:
            raise ValueError("teamTableStats missing or empty")
        paging = payload.get("paging") or {}
        if int(paging.get("totalResults", -1)) != len(rows):
            raise ValueError("team paging.totalResults does not match row count")
        if len(rows) != len(stage.payload.rows):
            raise ValueError(
                f"team feed row count {len(rows)} != stage team count {len(stage.payload.rows)}"
            )
        values: list[tuple[object, ...]] = []
        seen_teams: set[int] = set()
        for row in rows:
            team_id = int(row["teamId"])
            if team_id in seen_teams:
                raise ValueError(f"duplicate teamId in team feed: {team_id}")
            seen_teams.add(team_id)
            matches_played = int(row["matchesPlayed"])
            if matches_played <= 0:
                raise ValueError(f"invalid matchesPlayed for team {team_id}")
            xg = _require_number(row["xG"], "xG")
            xg_per_match = _require_number(row["xGPerMatch"], "xGPerMatch")
            values.append(
                (
                    snapshot_date,
                    spec.stage_id,
                    spec.field,
                    spec.filter_key,
                    spec.named_state,
                    team_id,
                    str(row["teamName"]),
                    matches_played,
                    xg,
                    xg_per_match,
                    raw_sha256,
                    now,
                )
            )
        return analytics.upsert_team_season_stats(
            snapshot_date=snapshot_date,
            stage_id=spec.stage_id,
            field=spec.field,
            filter_key=spec.filter_key,
            rows=values,
        )

    if spec.entity_scope == "player":
        rows = payload.get("playerTableStats")
        if not isinstance(rows, list) or not rows:
            raise ValueError("playerTableStats missing or empty")
        paging = payload.get("paging") or {}
        if int(paging.get("totalResults", -1)) != len(rows):
            raise ValueError("player paging.totalResults does not match row count")
        expected_players = len(stage.payload.rows) * MOCK_PLAYERS_PER_TEAM
        if len(rows) != expected_players:
            raise ValueError(
                f"player feed row count {len(rows)} != expected mock player count {expected_players}"
            )
        values = []
        seen_players: set[int] = set()
        for row in rows:
            player_id = int(row["playerId"])
            if player_id in seen_players:
                raise ValueError(f"duplicate playerId in player feed: {player_id}")
            seen_players.add(player_id)
            matches_played = int(row["matchesPlayed"])
            minutes_played = int(row["minutesPlayed"])
            if matches_played <= 0 or minutes_played <= 0:
                raise ValueError(f"invalid matches/minutes for player {player_id}")
            xg = _require_number(row["xG"], "xG")
            xg_per90 = _require_number(row["xGPer90"], "xGPer90")
            values.append(
                (
                    snapshot_date,
                    spec.stage_id,
                    spec.field,
                    spec.filter_key,
                    spec.named_state,
                    player_id,
                    str(row["playerName"]),
                    int(row["teamId"]),
                    str(row["teamName"]),
                    str(row["position"]),
                    matches_played,
                    minutes_played,
                    xg,
                    xg_per90,
                    raw_sha256,
                    now,
                )
            )
        return analytics.upsert_player_season_stats(
            snapshot_date=snapshot_date,
            stage_id=spec.stage_id,
            field=spec.field,
            filter_key=spec.filter_key,
            rows=values,
        )
    raise ValueError(f"unknown entity scope {spec.entity_scope!r}")


def parse_checkpoint_from_raw(
    *,
    root: Path,
    conn: sqlite3.Connection,
    analytics: MockAnalyticsStore,
    key: CheckpointKey,
    stage_by_id: dict[int, StageDefinition],
    snapshot_date: date,
    now: datetime,
    inject_failure: bool = False,
) -> int:
    """Parse a fetched checkpoint strictly from its landed Bronze raw artifact."""
    increment_checkpoint_parse_attempts(conn, key, now)
    row = get_checkpoint(conn, key)
    if row["status"] != "fetched" or not row["raw_path"]:
        raise RuntimeError(f"checkpoint is not fetched with raw_path: {row['status']!r}")
    try:
        raw = read_gzip_artifact(root, _artifact_from_checkpoint(root, row))
        if inject_failure:
            raise InjectedParseError(
                "simulated transient parser failure after raw verification; "
                "checkpoint stays fetched for raw-cache resume"
            )
        spec = sweep_spec_from_checkpoint(row)
        stage = stage_by_id[spec.stage_id]
        parsed_rows = parse_feed_payload_and_upsert(
            spec,
            raw=raw,
            raw_sha256=str(row["raw_sha256"]),
            stage=stage,
            snapshot_date=snapshot_date,
            now=now,
            analytics=analytics,
        )
        mark_checkpoint_done(conn, key, rows_parsed=parsed_rows, now=now)
        return parsed_rows
    except Exception as exc:
        mark_checkpoint_parse_error(conn, key, f"{type(exc).__name__}: {exc}", now)
        raise


def _artifact_from_checkpoint(root: Path, row: dict[str, Any]) -> dict[str, Any]:
    """Build the read_gzip_artifact descriptor from checkpoint fields."""
    path = resolve_under(root, str(row["raw_path"]))
    return {
        "path": row["raw_path"],
        "raw_sha256": row["raw_sha256"],
        "uncompressed_sha256": row["uncompressed_sha256"],
        "gzip_bytes": path.stat().st_size,
        "original_bytes": None,
    }


def sweep_spec_from_checkpoint(row: dict[str, Any]) -> SweepSpec:
    """Rehydrate a SweepSpec from a checkpoint row."""
    params = row.get("request_params") or {}
    inc_pens = str(params.get("incPens", "true")).lower() == "true"
    against = str(params.get("against", "false")).lower() == "true"
    return SweepSpec(
        entity_scope=row["entity_scope"],
        stage_id=int(row["stage_id"]),
        category=str(row["category"]),
        subcategory=str(row["subcategory"]),
        field=str(row["field"]),
        accumulation=str(row["accumulation"]),
        named_state=str(row["named_state"]),
        filter_key=str(row["filter_key"]),
        inc_pens=inc_pens,
        against=against,
        request_params={str(key): str(value) for key, value in params.items()},
    )


# ---------------------------------------------------------------------------
# Gzip / aggregate metrics helpers
# ---------------------------------------------------------------------------


def summarize_artifacts(artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize gzip/original bytes across a list of artifact dicts."""
    if not artifacts:
        return {"count": 0, "gzip_bytes_total": 0, "original_bytes_total": 0}
    gzip_sizes = [int(item["gzip_bytes"]) for item in artifacts]
    original_sizes = [int(item["original_bytes"]) for item in artifacts]
    total_gzip = sum(gzip_sizes)
    total_original = sum(original_sizes)
    return {
        "count": len(artifacts),
        "gzip_bytes_total": total_gzip,
        "original_bytes_total": total_original,
        "compression_ratio": round(total_original / total_gzip, 2) if total_gzip else None,
        "min_gzip_bytes": min(gzip_sizes),
        "max_gzip_bytes": max(gzip_sizes),
        "mean_gzip_bytes": round(total_gzip / len(gzip_sizes), 2),
    }


def read_artifact_raw(root: Path, artifact: dict[str, Any]) -> bytes:
    """Read a full artifact (with original_bytes known) from Bronze."""
    return read_gzip_artifact(root, artifact)


# ---------------------------------------------------------------------------
# Pipeline phases
# ---------------------------------------------------------------------------


@dataclass
class MatchRuntime:
    """Per-match processing evidence used to build trace.json."""

    spec: FixtureSpec
    catalog_entry: dict[str, Any]
    raw_html: bytes
    html_gzip_bytes: int
    html_compression_ratio: float
    match_centre_json_bytes: int
    match_centre_json_gzip_bytes: int
    raw_sha256: str
    bronze_path: str
    parsed: ParsedMatch
    parse_seconds: float


def discover_fixture_catalog(probe_dir: Path) -> list[dict[str, Any]]:
    """Build the mock fixture catalog from captured match HTML."""
    catalog: list[dict[str, Any]] = []
    for spec in FIXTURE_SPECS:
        raw = (probe_dir / spec.match_filename).read_bytes()
        _, data = extract_match_centre_payload(raw)
        status_code = int(data.get("statusCode") or 0)
        period_code = int(data.get("periodCode") or 0)
        max_period = int(data.get("maxPeriod") or 0)
        elapsed = data.get("elapsed")
        if status_code != 6 or period_code != 7 or elapsed != "FT":
            raise ValueError(
                f"captured match {spec.match_id} is not finished: "
                f"statusCode={status_code} periodCode={period_code} elapsed={elapsed!r}"
            )
        home = data["home"]
        away = data["away"]
        start_text = str(data.get("startTime") or "")
        kickoff_local_naive = datetime.fromisoformat(start_text)
        local_tz = timezone(timedelta(hours=spec.local_utc_offset_hours))
        kickoff_utc = kickoff_local_naive.replace(tzinfo=local_tz).astimezone(UTC)
        next_check = kickoff_utc + timedelta(minutes=POST_MATCH_OFFSET_MINUTES)
        score_text = str(data.get("ftScore") or data.get("score") or "").replace(" ", "")
        catalog.append(
            {
                "whoscored_match_id": spec.match_id,
                "league": spec.league,
                "competition_id": spec.competition_id,
                "season_id": spec.season_id,
                "stage_id": spec.stage_id,
                "home_team_id": int(home["teamId"]),
                "home_team": home.get("name"),
                "away_team_id": int(away["teamId"]),
                "away_team": away.get("name"),
                "score": score_text,
                "kickoff_source_local": start_text,
                "kickoff_local_utc_offset_hours": spec.local_utc_offset_hours,
                "kickoff_utc": to_iso(kickoff_utc),
                "status": "finished",
                "status_code": status_code,
                "period_code": period_code,
                "elapsed": elapsed,
                "max_period": max_period,
                "period_end_minutes": data.get("periodEndMinutes"),
                "next_check_at": to_iso(next_check),
                "next_check_rule": "kickoff_utc + 125 minutes",
                "source_html_file": spec.match_filename,
                "source_html_bytes": len(raw),
                "title": extract_html_title(raw),
            }
        )
    return catalog


def process_due_matches(
    *,
    root: Path,
    probe_dir: Path,
    ops: MockOpsStore,
    analytics: MockAnalyticsStore,
    catalog_by_id: dict[int, dict[str, Any]],
    now: datetime,
) -> tuple[list[MatchRuntime], list[dict[str, Any]]]:
    """Claim due jobs, land raw Bronze HTML, parse, and upsert each match."""
    runtimes: list[MatchRuntime] = []
    bronze_artifacts: list[dict[str, Any]] = []
    while True:
        item = ops.claim_next_due(now=now)
        if item is None:
            break
        job = item.job
        spec = next(spec for spec in FIXTURE_SPECS if spec.match_id == job.whoscored_match_id)
        catalog_entry = catalog_by_id[job.whoscored_match_id]
        raw_html = (probe_dir / spec.match_filename).read_bytes()
        bronze_rel = f"bronze/match_html/match_id={spec.match_id}/match.html.gz"
        artifact = land_gzip_artifact(root, bronze_rel, raw_html)
        ops.mark_fetched(
            spec.match_id,
            raw_path=artifact["path"],
            raw_sha256=artifact["raw_sha256"],
            now=now,
        )
        started = time.perf_counter()
        # Parse strictly from the landed, hash-verified Bronze artifact.
        landed_raw = read_gzip_artifact(root, artifact)
        match_centre_bytes, match_data = extract_match_centre_payload(landed_raw)
        parsed = parse_match_centre_data(
            spec.match_id,
            match_data,
            raw_sha256=artifact["raw_sha256"],
            updated_at=now,
        )
        analytics.upsert_match(parsed, now=now)
        parse_seconds = round(time.perf_counter() - started, 4)
        ops.mark_parsed(spec.match_id, now=now)

        artifact_entry = {
            **artifact,
            "kind": "match_html",
            "whoscored_match_id": spec.match_id,
            "league": spec.league,
            "source_file": spec.match_filename,
        }
        bronze_artifacts.append(artifact_entry)
        runtimes.append(
            MatchRuntime(
                spec=spec,
                catalog_entry=catalog_entry,
                raw_html=raw_html,
                html_gzip_bytes=int(artifact["gzip_bytes"]),
                html_compression_ratio=float(artifact["compression_ratio"]),
                match_centre_json_bytes=len(match_centre_bytes),
                match_centre_json_gzip_bytes=len(gzip_compress(match_centre_bytes)),
                raw_sha256=str(artifact["raw_sha256"]),
                bronze_path=bronze_rel,
                parsed=parsed,
                parse_seconds=parse_seconds,
            )
        )
    return runtimes, bronze_artifacts


def capture_standings(
    *,
    root: Path,
    probe_dir: Path,
    analytics: MockAnalyticsStore,
    snapshot_date: date,
    now: datetime,
) -> tuple[list[StageDefinition], list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse saved Overall standings pages, land Bronze, and upsert snapshots."""
    stages: list[StageDefinition] = []
    standings_trace: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    for spec in FIXTURE_SPECS:
        raw = (probe_dir / spec.standings_filename).read_bytes()
        bronze_rel = (
            f"bronze/standings/stage_id={spec.stage_id}/"
            f"snapshot_date={snapshot_date.isoformat()}/standings.html.gz"
        )
        artifact = land_gzip_artifact(root, bronze_rel, raw)
        artifact_entry = {
            **artifact,
            "kind": "standings_html",
            "stage_id": spec.stage_id,
            "league": spec.league,
            "source_file": spec.standings_filename,
        }
        artifacts.append(artifact_entry)
        landed_raw = read_gzip_artifact(root, artifact)
        meta, payload = parse_standings_html(landed_raw, spec, snapshot_date)
        upserted = analytics.upsert_standings(
            payload,
            raw_sha256=artifact["raw_sha256"],
            observed_at=now,
        )
        row_dicts = [row.model_dump(mode="json") for row in payload.rows]
        stages.append(
            StageDefinition(
                league=spec.league,
                stage_id=spec.stage_id,
                competition_id=spec.competition_id,
                season_id=spec.season_id,
                snapshot_date=snapshot_date,
                payload=payload,
            )
        )
        standings_trace.append(
            {
                "league": spec.league,
                "stage_id": spec.stage_id,
                "competition_id": spec.competition_id,
                "season_id": spec.season_id,
                "snapshot_date": snapshot_date.isoformat(),
                "table_scope": "Overall",
                "table_id": meta["table_id"],
                "tbody_ids": meta["tbody_ids"],
                "header_cells": meta["header_cells"],
                "row_count": meta["row_count"],
                "unique_team_count": meta["unique_team_count"],
                "upserted_rows": upserted,
                "source_file": spec.standings_filename,
                "bronze_path": bronze_rel,
                "bronze_raw_sha256": artifact["raw_sha256"],
                "sample_rows": row_dicts[:3],
                "last_row": row_dicts[-1],
            }
        )
    return stages, standings_trace, artifacts


def run_season_xg_sweep(
    *,
    root: Path,
    conn: sqlite3.Connection,
    analytics: MockAnalyticsStore,
    stages: list[StageDefinition],
    plan: list[SweepSpec],
    sweep_date: date,
    now: datetime,
) -> dict[str, Any]:
    """Run the 60-call mock sweep with one injected parse failure + raw resume."""
    stage_by_id = {stage.stage_id: stage for stage in stages}
    # Create all pending checkpoints first.
    with conn:
        for spec in plan:
            insert_pending_checkpoint(conn, spec, sweep_date, now)
    initial_counts = checkpoint_status_counts(conn)

    feed_artifacts: list[dict[str, Any]] = []
    feed_fetch_calls = 0
    raw_resume_reads = 0
    parse_attempts_events: list[dict[str, Any]] = []

    # Crash target: the first team xG request (EPL all-for Overall).
    crash_target_spec = plan[0]
    crash_key = checkpoint_key(crash_target_spec, sweep_date)
    crash_after_fetched: dict[str, Any] | None = None
    crash_after_failure: dict[str, Any] | None = None
    crash_after_resume: dict[str, Any] | None = None
    crash_counts_after_fetched: dict[str, int] | None = None
    crash_triggered = False

    for spec in plan:
        key = checkpoint_key(spec, sweep_date)
        current = get_checkpoint(conn, key)
        if current["status"] != "pending":
            continue
        # 1) Mock fetch + land gzipped raw Bronze (no network).
        stage = stage_by_id[spec.stage_id]
        raw_payload = mock_fetch_feed_bytes(spec, stage)
        feed_fetch_calls += 1
        rel_path = (
            f"bronze/season_xg/sweep_date={sweep_date.isoformat()}/"
            f"entity_scope={spec.entity_scope}/stage_id={spec.stage_id}/"
            f"category={spec.category}/subcategory={spec.subcategory}/"
            f"field={spec.field}/state={spec.named_state}/response.json.gz"
        )
        artifact = land_gzip_artifact(root, rel_path, raw_payload)
        artifact_entry = {
            **artifact,
            "kind": "season_xg_feed",
            "entity_scope": spec.entity_scope,
            "stage_id": spec.stage_id,
            "category": spec.category,
            "subcategory": spec.subcategory,
            "field": spec.field,
            "accumulation": spec.accumulation,
            "named_state": spec.named_state,
            "filter_key": spec.filter_key,
        }
        feed_artifacts.append(artifact_entry)
        # 2) Mark checkpoint fetched with raw_path/raw_sha256.
        mark_checkpoint_fetched(conn, key, artifact, now)
        if key == crash_key and not crash_triggered:
            crash_triggered = True
            crash_after_fetched = get_checkpoint(conn, key)
            crash_counts_after_fetched = checkpoint_status_counts(conn)
        # 3) Parse/upsert from raw -> mark done; injected failure leaves fetched.
        inject = key == crash_key and crash_after_failure is None
        try:
            rows = parse_checkpoint_from_raw(
                root=root,
                conn=conn,
                analytics=analytics,
                key=key,
                stage_by_id=stage_by_id,
                snapshot_date=sweep_date,
                now=now,
                inject_failure=inject,
            )
            parse_attempts_events.append(
                {"key": list(key), "attempt": "success", "rows_parsed": rows}
            )
        except InjectedParseError as exc:
            crash_after_failure = get_checkpoint(conn, key)
            parse_attempts_events.append(
                {"key": list(key), "attempt": "injected_failure", "error": str(exc)}
            )
        if key == crash_key and crash_after_failure is not None:
            # Continue the rest of the sweep; this one stays fetched until resume.
            continue

    after_crash_counts = checkpoint_status_counts(conn)
    after_crash_fetched_total = sum(1 for row in list_checkpoints(conn, status="fetched"))
    feed_fetch_calls_at_sweep_end = feed_fetch_calls
    crash_state_at_sweep_end = {
        "feed_fetch_calls": feed_fetch_calls,
        "checkpoint_status_counts": after_crash_counts,
        "fetched_checkpoint_count": after_crash_fetched_total,
    }

    # Resume phase: parse any fetched checkpoints strictly from raw Bronze.
    fetched_rows = list_checkpoints(conn, status="fetched")
    resumed_keys: list[list[Any]] = []
    for row in fetched_rows:
        key = (
            row["sweep_date"],
            row["entity_scope"],
            int(row["stage_id"]),
            row["category"],
            row["subcategory"],
            row["field"],
            row["accumulation"],
            row["filter_key"],
        )
        raw_resume_reads += 1
        rows = parse_checkpoint_from_raw(
            root=root,
            conn=conn,
            analytics=analytics,
            key=key,
            stage_by_id=stage_by_id,
            snapshot_date=sweep_date,
            now=now,
            inject_failure=False,
        )
        resumed_keys.append(list(key))
        parse_attempts_events.append(
            {"key": list(key), "attempt": "resume_from_raw", "rows_parsed": rows}
        )
        if key == crash_key:
            crash_after_resume = get_checkpoint(conn, key)

    final_counts = checkpoint_status_counts(conn)
    final_rows = list_checkpoints(conn)

    if (
        crash_after_fetched is None
        or crash_after_failure is None
        or crash_after_resume is None
        or crash_counts_after_fetched is None
    ):
        raise RuntimeError("crash simulation did not capture all checkpoint snapshots")
    if crash_after_fetched["status"] != "fetched" or crash_after_fetched["parse_attempts"] != 0:
        raise RuntimeError(f"unexpected after-fetched snapshot: {crash_after_fetched}")
    if crash_after_failure["status"] != "fetched" or crash_after_failure["parse_attempts"] != 1:
        raise RuntimeError(f"unexpected after-failure snapshot: {crash_after_failure}")
    if crash_after_resume["status"] != "done" or crash_after_resume["parse_attempts"] != 2:
        raise RuntimeError(f"unexpected after-resume snapshot: {crash_after_resume}")
    if crash_after_resume["fetch_attempts"] != crash_after_failure["fetch_attempts"]:
        raise RuntimeError("resume performed an extra fetch attempt")
    if final_counts != {"done": len(plan)}:
        raise RuntimeError(f"not all checkpoints reached done: {final_counts}")

    team_calls = sum(1 for spec in plan if spec.entity_scope == "team")
    player_calls = sum(1 for spec in plan if spec.entity_scope == "player")
    by_stage: dict[str, dict[str, int]] = {}
    for spec in plan:
        bucket = by_stage.setdefault(str(spec.stage_id), {"team": 0, "player": 0, "total": 0})
        bucket[spec.entity_scope] += 1
        bucket["total"] += 1
    return {
        "feed_artifacts": feed_artifacts,
        "request_counts": {
            "planned_requests_4_stages": len(plan),
            "feed_fetch_calls": feed_fetch_calls,
            "live_network_requests": 0,
            "raw_resume_reads": raw_resume_reads,
            "extra_fetch_calls_on_resume": feed_fetch_calls - feed_fetch_calls_at_sweep_end,
            "parse_attempts_total": len(parse_attempts_events),
            "parse_failures_injected": 1,
            "by_entity_scope": {"team": team_calls, "player": player_calls},
            "by_stage": by_stage,
        },
        "initial_checkpoint_counts": initial_counts,
        "after_crash_checkpoint_counts": after_crash_counts,
        "final_checkpoint_counts": final_counts,
        "crash_after_fetched": crash_after_fetched,
        "crash_after_failure": crash_after_failure,
        "crash_after_resume": crash_after_resume,
        "crash_counts_after_fetched": crash_counts_after_fetched,
        "crash_state_at_sweep_end": crash_state_at_sweep_end,
        "resumed_keys": resumed_keys,
        "parse_attempt_events": parse_attempts_events,
        "checkpoints_final": final_rows,
    }


# ---------------------------------------------------------------------------
# Trace sample extraction
# ---------------------------------------------------------------------------


def sample_player_rows(analytics: MockAnalyticsStore) -> list[dict[str, Any]]:
    """Fetch labelled player_match_stats rows covering all derivation cases."""
    cases = [
        ("EPL: Alysson — 2 goals, starter subbed off 75'", 1983703, 520919),
        ("EPL: Johan Manzambi — 2 assists, starter subbed off 80'", 1983703, 532577),
        ("EPL: Joao Gomes — second-yellow red, minutes capped at 57'", 1983703, 403693),
        ("EPL: Cole Palmer — substitute on at 64', 26 minutes", 1983703, 395692),
        ("EPL: Emiliano Martinez — starter full regulation 90'", 1983703, 102248),
        ("EPL: Jordan Henderson — unused bench, 0 minutes", 1983703, 68659),
        ("LaLiga: Giorgi Kochorashvili — sub on 75', 1 goal + 1 assist", 1993984, 395346),
        ("LaLiga: Marc Scuri — sub on 87', 1 goal", 1993984, 661295),
        ("LaLiga: Ruben Vargas — starter subbed off 75', 1 goal", 1993984, 381550),
        ("Bundesliga: Albert Gronbaek — 1 goal, subbed off 74'", 1995561, 424809),
        ("Bundesliga: Tim Boss — unused bench, 0 minutes, yellow card", 1995561, 364277),
        ("Serie A: Emanuele Valeri — 1 goal (93' own goal not credited to him)", 1981014, 343512),
        ("Serie A: Benja Dominguez — sub on 79', 1 goal", 1981014, 428633),
        ("Serie A: Kieron Bowie — sub on 86', 1 assist", 1981014, 444558),
    ]
    select_list = ", ".join(
        f'CAST("{column}" AS VARCHAR) AS "{column}"' if column == "updated_at" else f'"{column}"'
        for column in PLAYER_MATCH_COLUMNS
    )
    samples: list[dict[str, Any]] = []
    for label, match_id, player_id in cases:
        rows = analytics.query_dicts(
            f"SELECT {select_list} FROM player_match_stats "
            "WHERE whoscored_match_id = ? AND whoscored_player_id = ?",
            [match_id, player_id],
        )
        if len(rows) != 1:
            raise RuntimeError(f"sample player row not found: {label}")
        samples.append({"case": label, "row": jsonable_row(rows[0])})
    return samples


def sample_event_rows(analytics: MockAnalyticsStore) -> list[dict[str, Any]]:
    """Fetch labelled match_events rows covering goals/cards/subs/own goal/collision."""
    queries: list[tuple[str, str, list[object]]] = [
        (
            "EPL: Alysson goal 8' assisted by Manzambi",
            "SELECT * FROM match_events WHERE whoscored_match_id = ? AND event_type = 'Goal' AND source_event_seq = 77",
            [1983703],
        ),
        (
            "EPL: Alysson goal 36' assisted by Manzambi",
            "SELECT * FROM match_events WHERE whoscored_match_id = ? AND event_type = 'Goal' AND source_event_seq = 276",
            [1983703],
        ),
        (
            "EPL: Joao Gomes SecondYellow card at expandedMinute 57",
            "SELECT * FROM match_events WHERE whoscored_match_id = ? AND card_type = 'SecondYellow'",
            [1983703],
        ),
        (
            "EPL: Malo Gusto SubstitutionOff at expandedMinute 64",
            "SELECT * FROM match_events WHERE whoscored_match_id = ? AND event_type = 'SubstitutionOff' AND player_id = 403850",
            [1983703],
        ),
        (
            "EPL: Cole Palmer SubstitutionOn at expandedMinute 64",
            "SELECT * FROM match_events WHERE whoscored_match_id = ? AND event_type = 'SubstitutionOn' AND player_id = 395692",
            [1983703],
        ),
        (
            "EPL: composite-key collision — same source_event_id, two source_event_seq values",
            "SELECT * FROM match_events WHERE whoscored_match_id = ? AND source_event_id = 3011955239 ORDER BY source_event_seq",
            [1983703],
        ),
        (
            "Serie A: Emanuele Valeri own goal at 93' (credited to Sassuolo team score, not player goals)",
            "SELECT * FROM match_events WHERE whoscored_match_id = ? AND is_own_goal = TRUE",
            [1981014],
        ),
        (
            "Bundesliga: Tim Boss yellow card as unused bench player",
            "SELECT * FROM match_events WHERE whoscored_match_id = ? AND player_id = 364277 AND event_type = 'Card'",
            [1995561],
        ),
        (
            "LaLiga: Marc Scuri goal 92' assisted by Kochorashvili",
            "SELECT * FROM match_events WHERE whoscored_match_id = ? AND event_type = 'Goal' AND player_id = 661295",
            [1993984],
        ),
    ]
    samples: list[dict[str, Any]] = []
    for label, sql, params in queries:
        rows = analytics.query_dicts(sql, params)
        if not rows:
            raise RuntimeError(f"sample event rows not found: {label}")
        for row in rows:
            samples.append({"case": label, "row": jsonable_row(row)})
    return samples


def season_xg_samples(analytics: MockAnalyticsStore) -> dict[str, Any]:
    """Fetch xG season samples and prove filter_key states don't overwrite."""
    team_rows = analytics.query_dicts(
        """
        SELECT snapshot_date, stage_id, field, filter_key, named_state,
               whoscored_team_id, team_name, matches_played, xg, xg_per_match, raw_sha256
        FROM team_season_stats
        WHERE stage_id = 25544 AND field = 'Overall' AND whoscored_team_id = 13
        ORDER BY named_state
        """
    )
    player_rows = analytics.query_dicts(
        """
        SELECT snapshot_date, stage_id, field, filter_key, named_state,
               whoscored_player_id, player_name, whoscored_team_id, team_name,
               position, matches_played, minutes_played, xg, xg_per90, raw_sha256
        FROM player_season_stats
        WHERE stage_id = 25544 AND field = 'Overall' AND whoscored_team_id = 13
        ORDER BY whoscored_player_id, named_state
        """
    )
    team_rows = [jsonable_row(row) for row in team_rows]
    player_rows = [jsonable_row(row) for row in player_rows]
    distinct_team_xg = {row["xg"] for row in team_rows}
    return {
        "team_season_stats_sample": {
            "query": "stage_id=25544 (EPL) AND field='Overall' AND team_id=13 (Arsenal)",
            "rows": team_rows,
            "filter_keys": [row["filter_key"] for row in team_rows],
            "distinct_xg_values": len(distinct_team_xg),
            "states_do_not_overwrite": len(team_rows) == 3 and len(distinct_team_xg) == 3,
        },
        "player_season_stats_sample": {
            "query": "stage_id=25544 (EPL) AND field='Overall' AND team_id=13 (Arsenal), mock players",
            "rows": player_rows,
            "filter_keys": sorted({row["filter_key"] for row in player_rows}),
            "distinct_named_states": sorted({row["named_state"] for row in player_rows}),
        },
    }


# ---------------------------------------------------------------------------
# Summary writer
# ---------------------------------------------------------------------------


def build_summary_markdown(trace: dict[str, Any]) -> str:
    """Render a short human-readable summary from the machine trace."""
    metrics = trace["derived_metrics"]
    req = trace["season_xg_sweep"]["request_counts"]
    season = trace["season_xg_sweep"]
    plan = season["plan"]
    minutes = trace["match_centre"]["minutes_formula"]
    lines: list[str] = [
        "# Mock Phase 1 run summary",
        "",
        "Local-only, no-network implementation of the revised Phase 1 flow using the "
        "Phase 1.0 probe captures.",
        "",
        "## Outputs",
        "",
        f"- Run root: `{trace['meta']['root']}`",
        f"- Trace: `{trace['meta']['trace_path']}`",
        f"- Ops SQLite: `{trace['meta']['ops_db_path']}`",
        f"- Analytics DuckDB: `{trace['meta']['analytics_db_path']}`",
        f"- Bronze: `{trace['meta']['bronze_dir']}` ({metrics['bronze_artifacts_count']} gzipped artifacts)",
        "- Script: `scripts/mock_phase1.py`",
        "",
        "## Key numbers",
        "",
        "| Layer | Metric | Value |",
        "|---|---|---:|",
        f"| Fixtures | match catalog rows | {len(trace['fixture_catalog'])} |",
        f"| Fixtures | scrape_jobs parsed | {trace['scrape_jobs']['final_counts'].get('parsed', 0)} |",
        f"| Fixtures | scrape_job_events | {len(trace['scrape_jobs']['events'])} |",
        f"| Match centre | player_match_stats rows | {metrics['player_match_stats_rows']} |",
        f"| Match centre | appeared / unused bench | {metrics['appeared_players']} / {metrics['unused_bench_players']} |",
        f"| Match centre | match_events rows | {metrics['match_events_rows']} |",
        f"| Match centre | incidentEvents duplicates dropped | {metrics['incident_rows_deduped']} |",
        f"| Match centre | source_event_id nulls | {metrics['null_source_event_id_count']} |",
        f"| Standings | snapshots / rows (Overall only) | 4 / {metrics['standings_rows']} |",
        f"| xG sweep | planned calls (4 stages) | {req['planned_requests_4_stages']} |",
        f"| xG sweep | feed fetches / live network requests | {req['feed_fetch_calls']} / {req['live_network_requests']} |",
        f"| xG sweep | checkpoint counts initial / after crash / final | "
        f"{season['initial_checkpoint_counts']} / {season['after_crash_checkpoint_counts']} / "
        f"{season['final_checkpoint_counts']} |",
        f"| xG sweep | raw resume reads / extra fetches | {req['raw_resume_reads']} / {req['extra_fetch_calls_on_resume']} |",
        f"| xG sweep | team_season_stats rows | {metrics['team_season_stats_rows']} |",
        f"| xG sweep | player_season_stats rows | {metrics['player_season_stats_rows']} |",
        f"| xG sweep | 12-stage extrapolation | {plan['planned_requests_12_stages']} calls "
        f"(old full sweep {plan['old_full_sweep']['total_calls']}; "
        f"{plan['reduction']['percent_reduction']}% reduction) |",
        f"| Bronze gzip | match HTML total | {metrics['gzip']['match_html']['gzip_bytes_total']:,} B "
        f"({metrics['gzip']['match_html']['original_bytes_total']:,} B raw) |",
        f"| Bronze gzip | standings HTML total | {metrics['gzip']['standings_html']['gzip_bytes_total']:,} B |",
        f"| Bronze gzip | xG feed JSON total | {metrics['gzip']['season_xg_feeds']['gzip_bytes_total']:,} B "
        f"({metrics['gzip']['season_xg_feeds']['original_bytes_total']:,} B raw) |",
        f"| Runtime | entire mock run | {metrics['runtime_seconds']} s |",
        "",
        "## What was demonstrated",
        "",
        "1. **Fixture discovery & scheduling**: 4 finished fixtures (statusCode=6, periodCode=7, "
        "elapsed=FT) catalogued; kickoff normalized to UTC (`startTime` has no offset, so the mock "
        "catalog applies December venue offsets: EPL UTC+0, LaLiga/Bundesliga/Serie A UTC+1); "
        "SQLite `scrape_jobs` scheduled with `next_check_at = kickoff_utc + 125 minutes` and driven "
        "pending -> in_progress -> fetched -> parsed with append-only events.",
        "2. **Match centre**: raw HTML gzipped into Bronze with SHA-256; `matchCentreData` extracted "
        "from the landed artifact; `player_match_stats` stores 35 native additive count columns + "
        "`possession_count` + 4 count-derived ratio fields + final rating and event-derived "
        "minutes/goals/assists/cards; `match_events` is keyed on "
        "`(whoscored_match_id, source_event_id, source_event_seq)` with `source_event_id` cast to "
        "BIGINT (max id exceeds INT32); incidentEvents deduped.",
        "3. **Standings**: Overall table rows parsed from `standings-<stage>-grid` on all four saved "
        "stage pages into validated standalone `StandingsPayload` (20/20/18/20 = 78 rows) and "
        "upserted into `standings_snapshots` for snapshot_date 2026-12-22.",
        "4. **xG-only season sweep**: 15 mocked feed calls per stage (team xG: 3 named states x 3 "
        "splits = 9; player xG: 2 states x 3 splits = 6) -> 60 calls for 4 stages, 180 extrapolated "
        "for 12 stages vs 2040 for the old full sweep. `stats_checkpoints` PK includes sweep_date, "
        "entity_scope, stage_id, category, subcategory, field, accumulation, filter_key; states "
        "pending/fetched/done. Team/player season tables include `filter_key` + `snapshot_date` in "
        "their PK so incPens/against states never overwrite one another.",
        "",
        "## Derivation examples",
        "",
        "- EPL Chelsea 0-2 Aston Villa: **Alysson 2 goals** (8', 36'), **Johan Manzambi 2 assists**; "
        "Alysson 75 minutes (subbed off), Manzambi 80 minutes (subbed off).",
        "- EPL Joao Gomes: second yellow at expandedMinute 57 -> `yellow_cards=1`, `red_cards=1`, "
        "`minutes_played=57` (starter sent off before the 90' cap).",
        "- EPL unused bench: Jordan Henderson 0 minutes, 0 events; Bundesliga Tim Boss is an unused "
        "bench player with 0 minutes but a yellow card event.",
        "- Serie A Emanuele Valeri: 1 player goal (39'); his 93' own goal counts for Sassuolo's "
        "team total (4-1) but is not credited to his player goals.",
        "- EPL id collision `3011955239` appears with two different `eventId` values; the composite "
        "PK keeps both rows (1,514 unique rows from 1,514 events).",
        "",
        "## Deterministic minutes formula",
        "",
        "```text",
        "cap = min(periodMinuteLimits[str(maxPeriod)], regulation_cap[maxPeriod])",
        "regulation_cap = {2: 90, 3: 105, 4: 120}",
        "unused substitute (not starter, no SubstitutionOn) -> 0",
        "otherwise: start = 0 if starter else SubstitutionOn.expandedMinute",
        "           end   = cap",
        "           end   = min(end, SubstitutionOff.expandedMinute) if subbed off after start",
        "           end   = min(end, red-card expandedMinute)        if sent off after start",
        "           minutes = max(0, end - start)",
        "```",
        "",
        f"All {len(minutes['synthetic_checks'])} synthetic formula checks passed: "
        f"{minutes['all_passed']}. They cover maxPeriod 2/3/4 caps (90/105/120), a synthetic "
        "straight red at 30', substitution on/off, and unused bench.",
        "",
        "## Crash-safe resume trace",
        "",
        f"- Crash target: `{season['crash_trace']['target_key']['entity_scope']}` stage "
        f"{season['crash_trace']['target_key']['stage_id']} "
        f"{season['crash_trace']['target_key']['named_state']} / "
        f"{season['crash_trace']['target_key']['field']}.",
        f"- After fetch (landed raw, checkpoint fetched): status=`{season['crash_trace']['after_fetched_before_parse']['status']}`, "
        f"fetch_attempts={season['crash_trace']['after_fetched_before_parse']['fetch_attempts']}, "
        f"parse_attempts={season['crash_trace']['after_fetched_before_parse']['parse_attempts']}.",
        f"- After simulated parse failure: status=`{season['crash_trace']['after_parse_failure']['status']}`, "
        f"parse_attempts={season['crash_trace']['after_parse_failure']['parse_attempts']}, "
        f"last_error=`{season['crash_trace']['after_parse_failure']['last_error']}`; counts "
        f"{season['crash_trace']['checkpoint_counts_after_crash']}.",
        f"- After resume from raw: status=`{season['crash_trace']['after_resume']['status']}`, "
        f"fetch_attempts={season['crash_trace']['after_resume']['fetch_attempts']}, "
        f"parse_attempts={season['crash_trace']['after_resume']['parse_attempts']}, "
        f"rows_parsed={season['crash_trace']['after_resume']['rows_parsed']}; resume read raw "
        f"{season['crash_trace']['raw_reads_on_resume']} time(s) with "
        f"{season['crash_trace']['extra_fetch_calls_on_resume']} extra fetch call(s).",
        "",
        "## Standings first rows (Overall)",
        "",
    ]
    for snapshot in trace["standings"]["snapshots"]:
        first = snapshot["sample_rows"][0]
        lines.append(
            f"- **{snapshot['league']}** (stage {snapshot['stage_id']}, "
            f"{snapshot['row_count']} rows): {first['rank']}. {first['team_name']} — "
            f"P{first['played']} W{first['won']} D{first['drawn']} L{first['lost']} "
            f"GF{first['goals_for']} GA{first['goals_against']} GD{first['goal_difference']:+d} "
            f"Pts{first['points']} form `{first['form']}`"
        )
    lines.extend(
        [
            "",
            "## Issues, assumptions, and limitations",
            "",
            "- **No network**: all 60 xG feed responses are synthetic deterministic mock JSON "
            "(shapes follow `getteamstatistics`/`getplayerstatistics` contract keys); they are not "
            "live xG observations.",
            "- The source match `startTime` carries no timezone offset. The mock catalog treats it "
            "as December venue-local time and applies fixed UTC offsets (EPL +0, others +1) to "
            "obtain UTC kickoff; a production discovery refresh should carry an explicit zone.",
            "- Straight red cards and extra time do not occur in the four captured matches; the "
            "second-yellow red in EPL is the actual red-card minutes test, and synthetic formula "
            "checks cover straight-red and 105/120-minute caps.",
            "- Two EPL substitutes come on at expandedMinute 90 and therefore record 0 regulation "
            "minutes under the cap=90 formula while still `appeared=True` (non-empty stats).",
            "- `throwInAccuracy` is intentionally not ingested (source is corrupt/misaligned); "
            "throw-in accuracy is derivable from `throw_ins_accurate / throw_ins_total` if needed.",
            "- `raw_sha256` is the SHA-256 of the stored `.gz` bytes; `uncompressed_sha256` is also "
            "stored for each raw artifact.",
            "- Standings snapshot_date is fixed to the probe capture date 2026-12-22; only Overall "
            "tables were captured (daily V1 scope).",
            "",
            "## Reviewer checklist",
            "",
            "- [ ] `player_match_stats` has 35 additive count columns + `possession_count` + four "
            "ratio columns; no raw rate maps or throwInAccuracy.",
            "- [ ] `match_events` PK is `(whoscored_match_id, source_event_id, source_event_seq)`; "
            "EPL collision pair preserved; incidentEvents deduped.",
            "- [ ] Minutes formula caps at 90/105/120 by maxPeriod and handles starter, sub on/off, "
            "red card, unused bench.",
            "- [ ] Standings parsed from `standings-<stage>-grid` (Overall) for all 4 stages.",
            "- [ ] Checkpoint PK and lifecycle; crash target fetched -> done with zero extra fetch.",
            "- [ ] Season stats PK contains filter_key + snapshot_date; filter demo shows 3 distinct "
            "state values for Arsenal Overall.",
        ]
    )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Run the full mock Phase 1 flow and write trace.json + summary.md."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=MOCK_ROOT_DEFAULT, help="Mock run root")
    parser.add_argument(
        "--probe-dir", type=Path, default=PROBE_DIR_DEFAULT, help="Captured probe dir"
    )
    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    probe_dir = args.probe_dir.expanduser().resolve()
    if not probe_dir.is_dir():
        raise SystemExit(f"probe dir not found: {probe_dir}")
    missing = [
        spec.match_filename
        for spec in FIXTURE_SPECS
        if not (probe_dir / spec.match_filename).is_file()
    ] + [
        spec.standings_filename
        for spec in FIXTURE_SPECS
        if not (probe_dir / spec.standings_filename).is_file()
    ]
    if missing:
        raise SystemExit(f"missing captured files in {probe_dir}: {missing}")

    started_perf = time.perf_counter()
    prepare_root(root)
    bronze_dir = root / "bronze"
    bronze_dir.mkdir(parents=True, exist_ok=True)

    catalog = discover_fixture_catalog(probe_dir)
    catalog_by_id = {entry["whoscored_match_id"]: entry for entry in catalog}

    ops_path = root / "ops.sqlite3"
    analytics_path = root / "analytics.duckdb"
    ops = MockOpsStore(ops_path, post_match_offset_minutes=POST_MATCH_OFFSET_MINUTES)
    analytics = MockAnalyticsStore(analytics_path)
    conn = sqlite3.connect(ops_path)
    conn.row_factory = sqlite3.Row
    create_checkpoint_schema(conn)

    try:
        # 1) Fixture discovery -> scrape_jobs (pending; first check = kickoff + 125').
        enqueued = []
        for entry in catalog:
            inserted = ops.enqueue(
                entry["whoscored_match_id"],
                parse_iso(entry["kickoff_utc"]),
                whoscored_competition_id=entry["competition_id"],
                whoscored_season_id=entry["season_id"],
                now=ENQUEUED_AT,
            )
            enqueued.append({"match_id": entry["whoscored_match_id"], "inserted": inserted})
        initial_jobs = {
            "enqueued_at": to_iso(ENQUEUED_AT),
            "processing_now": to_iso(PROCESSING_NOW),
            "schedule_rule": "next_check_at = kickoff_utc + 125 minutes",
            "enqueued": enqueued,
            "initial_pending_rows": [_job_to_dict(job) for job in ops.list_jobs()],
        }
        # 2) Process all due matches (Bronze landing first, then parse/upsert).
        runtimes, match_artifacts = process_due_matches(
            root=root,
            probe_dir=probe_dir,
            ops=ops,
            analytics=analytics,
            catalog_by_id=catalog_by_id,
            now=PROCESSING_NOW,
        )
        # 3) Standings capture (Overall only) for all 4 leagues.
        stages, standings_trace, standings_artifacts = capture_standings(
            root=root,
            probe_dir=probe_dir,
            analytics=analytics,
            snapshot_date=STANDINGS_SNAPSHOT_DATE,
            now=PROCESSING_NOW,
        )
        # 4) xG-only season sweep + crash-safe resume.
        plan = build_sweep_plan(stages, SWEEP_DATE)
        sweep_result = run_season_xg_sweep(
            root=root,
            conn=conn,
            analytics=analytics,
            stages=stages,
            plan=plan,
            sweep_date=SWEEP_DATE,
            now=PROCESSING_NOW,
        )
    finally:
        conn.close()
        ops.close()
        analytics.close()

    # Reopen read-only-ish connections for final sample queries / verification.
    analytics_ro = MockAnalyticsStore(analytics_path)
    ops_ro = MockOpsStore(ops_path, post_match_offset_minutes=POST_MATCH_OFFSET_MINUTES)
    try:
        sample_players = sample_player_rows(analytics_ro)
        sample_events = sample_event_rows(analytics_ro)
        xg_samples = season_xg_samples(analytics_ro)
        table_counts = {
            "player_match_stats": analytics_ro.row_count("player_match_stats"),
            "match_events": analytics_ro.row_count("match_events"),
            "standings_snapshots": analytics_ro.row_count("standings_snapshots"),
            "team_season_stats": analytics_ro.row_count("team_season_stats"),
            "player_season_stats": analytics_ro.row_count("player_season_stats"),
        }
        event_types = analytics_ro.query_dicts(
            """
            SELECT event_type, COUNT(*) AS n
            FROM match_events
            GROUP BY event_type
            ORDER BY n DESC, event_type
            """
        )
        event_types_list = [
            {"event_type": r["event_type"], "count": int(r["n"])} for r in event_types
        ]
        jobs_after = [_job_to_dict(job) for job in ops_ro.list_jobs()]
        events_after = ops_ro.list_events()
        standings_db_counts = analytics_ro.query_dicts(
            """
            SELECT whoscored_competition_id, whoscored_season_id, snapshot_date,
                   COUNT(*) AS n
            FROM standings_snapshots
            GROUP BY 1, 2, 3
            ORDER BY 1
            """
        )
        standings_db_counts = [jsonable_row(r) for r in standings_db_counts]
        filter_verification = analytics_ro.query_dicts(
            """
            SELECT stage_id, field, filter_key, named_state, COUNT(*) AS n,
                   COUNT(DISTINCT whoscored_team_id) AS teams
            FROM team_season_stats
            GROUP BY 1, 2, 3, 4
            ORDER BY stage_id, field, named_state
            """
        )
        filter_verification = [jsonable_row(r) for r in filter_verification]
    finally:
        analytics_ro.close()
        ops_ro.close()

    # Per-match summaries.
    match_summaries: list[dict[str, Any]] = []
    per_match_player_counts: dict[str, int] = {}
    cumulative = {
        "starters": 0,
        "appeared": 0,
        "unused_bench": 0,
        "goals": 0,
        "assists": 0,
        "yellow_cards": 0,
        "red_cards": 0,
        "own_goals": 0,
        "card_events": 0,
    }
    for runtime in runtimes:
        parsed = runtime.parsed
        s = parsed.summary
        event_stats = s["event_stats"]
        reconciliation = s["team_goal_reconciliation"]
        match_summaries.append(
            {
                "whoscored_match_id": runtime.spec.match_id,
                "league": runtime.spec.league,
                "stage_id": runtime.spec.stage_id,
                "home_team": runtime.catalog_entry["home_team"],
                "away_team": runtime.catalog_entry["away_team"],
                "score": runtime.catalog_entry["score"],
                "source_file": runtime.spec.match_filename,
                "bronze_path": runtime.bronze_path,
                "html_bytes": len(runtime.raw_html),
                "html_gzip_bytes": runtime.html_gzip_bytes,
                "html_compression_ratio": runtime.html_compression_ratio,
                "match_centre_json_bytes": runtime.match_centre_json_bytes,
                "match_centre_json_gzip_bytes": runtime.match_centre_json_gzip_bytes,
                "match_centre_json_share_of_html_pct": round(
                    100.0 * runtime.match_centre_json_bytes / len(runtime.raw_html), 2
                ),
                "parse_seconds": runtime.parse_seconds,
                "player_rows": len(parsed.player_rows),
                "event_rows_inserted": len(parsed.event_rows),
                "event_dedupe": event_stats,
                "team_goal_reconciliation": reconciliation,
                "minutes_cap": s["minutes_cap"],
                "period_minute_limits": s["period_minute_limits"],
                "starters": s["starters"],
                "appeared": s["appeared"],
                "unused_bench": s["unused_bench"],
                "final_rating_present": s["final_rating_present"],
                "metadata_sub_minute_mismatches": s["metadata_sub_minute_mismatches"],
            }
        )
        per_match_player_counts[str(runtime.spec.match_id)] = len(parsed.player_rows)
        cumulative["starters"] += int(s["starters"])
        cumulative["appeared"] += int(s["appeared"])
        cumulative["unused_bench"] += int(s["unused_bench"])
        cumulative["goals"] += int(reconciliation["player_goals_total"])
        cumulative["assists"] += int(reconciliation["assists_total"])
        cumulative["yellow_cards"] += int(reconciliation["yellow_cards_total"])
        cumulative["red_cards"] += int(reconciliation["red_cards_total"])
        cumulative["own_goals"] += int(reconciliation["own_goals_total"])
        cumulative["card_events"] += int(reconciliation["card_events_total"])

    # Bronze artifact summaries.
    feed_artifacts = sweep_result["feed_artifacts"]
    all_artifacts = [*match_artifacts, *standings_artifacts, *feed_artifacts]
    match_html_summary = summarize_artifacts(match_artifacts)
    standings_html_summary = summarize_artifacts(standings_artifacts)
    feed_summary = summarize_artifacts(feed_artifacts)
    feed_team_artifacts = [a for a in feed_artifacts if a["entity_scope"] == "team"]
    feed_player_artifacts = [a for a in feed_artifacts if a["entity_scope"] == "player"]
    bronze_total_bytes = sum(
        path.stat().st_size for path in bronze_dir.rglob("*") if path.is_file()
    )
    total_gzip_bytes = sum(int(a["gzip_bytes"]) for a in all_artifacts)

    # Extrapolation and request reduction.
    old_team_calls_per_stage = 86
    old_player_calls_per_stage = 84
    old_calls_per_stage = old_team_calls_per_stage + old_player_calls_per_stage  # 170
    extrapolation = {
        "captured_stages_simulated": len(stages),
        "calls_per_stage": {
            "team_xg": 9,
            "player_xg": 6,
            "total": 15,
        },
        "team_states": ["all_for", "exclude_penalties_for", "against"],
        "player_states": ["all", "exclude_penalties"],
        "splits": list(SPLITS),
        "planned_requests_4_stages": len(plan),
        "planned_requests_12_stages": 15 * 12,
        "old_full_sweep": {
            "team_calls_per_stage": old_team_calls_per_stage,
            "player_calls_per_stage": old_player_calls_per_stage,
            "total_calls_per_stage": old_calls_per_stage,
            "stages": 12,
            "total_calls": old_calls_per_stage * 12,
            "baseline_note": (
                "docs/reports/v1-scraping-endpoint-matrix.md: 86 team calls/stage "
                "(core+detailed+xG with positional defaults) + 84 player calls/stage "
                "= 170/stage; 12 stages = 2040"
            ),
        },
        "reduction": {
            "old_total_calls": old_calls_per_stage * 12,
            "new_total_calls": 15 * 12,
            "calls_saved": old_calls_per_stage * 12 - 15 * 12,
            "percent_reduction": round(
                100.0 * (old_calls_per_stage * 12 - 15 * 12) / (old_calls_per_stage * 12), 2
            ),
            "factor_fewer_calls": round((old_calls_per_stage * 12) / (15 * 12), 2),
        },
    }

    runtime_seconds = round(time.perf_counter() - started_perf, 3)
    trace_path = root / "trace.json"
    summary_path = root / "summary.md"
    ops_bytes = ops_path.stat().st_size if ops_path.exists() else 0
    analytics_bytes = analytics_path.stat().st_size if analytics_path.exists() else 0

    crash_key_dict = {
        "sweep_date": SWEEP_DATE.isoformat(),
        "entity_scope": "team",
        "stage_id": 25544,
        "category": "xg-teamstats",
        "subcategory": "summary",
        "field": "Overall",
        "accumulation": "per_game",
        "named_state": "all_for",
        "filter_key": "against=0&incPens=1",
    }
    crash_trace = {
        "target_key": crash_key_dict,
        "after_fetched_before_parse": sweep_result["crash_after_fetched"],
        "after_parse_failure": sweep_result["crash_after_failure"],
        "after_resume": sweep_result["crash_after_resume"],
        "checkpoint_counts_after_fetch": sweep_result["crash_counts_after_fetched"],
        "checkpoint_counts_after_crash": sweep_result["after_crash_checkpoint_counts"],
        "checkpoint_counts_after_resume": sweep_result["final_checkpoint_counts"],
        "raw_reads_on_resume": sweep_result["request_counts"]["raw_resume_reads"],
        "extra_fetch_calls_on_resume": sweep_result["request_counts"][
            "extra_fetch_calls_on_resume"
        ],
        "resumed_keys": sweep_result["resumed_keys"],
        "feed_fetch_calls_at_sweep_end": sweep_result["crash_state_at_sweep_end"][
            "feed_fetch_calls"
        ],
    }

    # Request counts after crash state: capture counts at sweep end.
    request_counts = {
        **sweep_result["request_counts"],
        "planned_requests_12_stages": extrapolation["planned_requests_12_stages"],
        "old_full_sweep_12_stages": extrapolation["old_full_sweep"]["total_calls"],
    }

    issues = [
        "No network requests were made; xG feed responses are synthetic deterministic mocks, not "
        "live observed xG.",
        "Fixture kickoff source startTime is naive local time; mock catalog applies fixed December "
        "UTC offsets (EPL +0, LaLiga/Bundesliga/Serie A +1) for UTC normalization.",
        "No straight red or extra time occurred in the four captures; EPL second-yellow red "
        "(Joao Gomes 57') exercises actual red-card minutes; synthetic checks cover straight red "
        "and 105/120-minute caps.",
        "Two EPL substitutes entered at expandedMinute 90 and thus get 0 regulation minutes under "
        "the cap=90 formula while remaining appeared=True (non-empty stats).",
        "throwInAccuracy raw stat map is intentionally skipped as corrupt; throw-in accuracy can be "
        "derived from throw_ins_accurate / throw_ins_total if needed.",
        "raw_sha256 hashes the stored gzip bytes; uncompressed_sha256 is also stored.",
        "Standings snapshot_date fixed to the probe capture date 2026-12-22 and Overall scope only.",
    ]

    trace: dict[str, Any] = {
        "meta": {
            "generated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "mock": True,
            "live_network_requests": 0,
            "root": str(root),
            "probe_dir": str(probe_dir),
            "trace_path": str(trace_path),
            "summary_path": str(summary_path),
            "ops_db_path": str(ops_path),
            "analytics_db_path": str(analytics_path),
            "bronze_dir": str(bronze_dir),
            "script": "scripts/mock_phase1.py",
            "runtime_seconds": runtime_seconds,
        },
        "fixture_catalog": catalog,
        "scrape_jobs": {
            "initial": initial_jobs,
            "rows": jobs_after,
            "events": events_after,
            "final_counts": {},
        },
        "bronze_artifacts": {
            "match_html": match_artifacts,
            "standings_html": standings_artifacts,
            "season_xg_feeds": feed_artifacts,
            "season_xg_feeds_summary": feed_summary,
            "all_count": len(all_artifacts),
            "all_gzip_bytes_total": total_gzip_bytes,
            "bronze_dir_bytes_on_disk": bronze_total_bytes,
            "hash_semantics": "raw_sha256 = SHA-256 of stored .gz bytes; uncompressed_sha256 = SHA-256 of raw bytes",
        },
        "match_centre": {
            "matches": match_summaries,
            "player_match_stats": {
                "row_count": table_counts["player_match_stats"],
                "per_match_row_counts": per_match_player_counts,
                "starters_total": cumulative["starters"],
                "appeared_total": cumulative["appeared"],
                "unused_bench_total": cumulative["unused_bench"],
                "derived_totals": {
                    "player_goals": cumulative["goals"],
                    "assists": cumulative["assists"],
                    "yellow_cards": cumulative["yellow_cards"],
                    "red_cards": cumulative["red_cards"],
                    "own_goals": cumulative["own_goals"],
                    "card_events": cumulative["card_events"],
                },
                "native_additive_count_columns": list(NATIVE_ADDITIVE_COLUMNS),
                "native_additive_source_to_column": dict(NATIVE_ADDITIVE_COLUMN_MAP),
                "native_additive_count_column_count": len(NATIVE_ADDITIVE_COLUMNS),
                "possession_column": POSSESSION_COLUMN,
                "derived_ratio_columns": {
                    column: f"{num} / {den} * 100 (NULL when denominator = 0)"
                    for column, (num, den) in RATIO_COLUMNS.items()
                },
                "raw_stat_keys_skipped": list(SKIPPED_STAT_KEYS),
                "sample_rows": sample_players,
            },
            "match_events": {
                "row_count": table_counts["match_events"],
                "primary_key": ["whoscored_match_id", "source_event_id", "source_event_seq"],
                "source_event_id_type": "BIGINT",
                "max_source_event_id": max(
                    int(m["event_dedupe"]["max_source_event_id"]) for m in match_summaries
                ),
                "int32_max": 2**31 - 1,
                "exceeds_int32": True,
                "null_source_event_id_count": sum(
                    int(m["event_dedupe"]["null_source_event_id_count"]) for m in match_summaries
                ),
                "null_source_event_seq_count": sum(
                    int(m["event_dedupe"]["null_source_event_seq_count"]) for m in match_summaries
                ),
                "non_integral_source_event_id_count": sum(
                    int(m["event_dedupe"]["non_integral_source_event_id_count"])
                    for m in match_summaries
                ),
                "raw_rows_seen_total": sum(
                    int(m["event_dedupe"]["raw_rows_seen"]) for m in match_summaries
                ),
                "incident_rows_seen_total": sum(
                    int(m["event_dedupe"]["incident_rows_seen"]) for m in match_summaries
                ),
                "duplicate_rows_dropped_total": sum(
                    int(m["event_dedupe"]["duplicate_rows_dropped"]) for m in match_summaries
                ),
                "incident_rows_deduped_total": sum(
                    int(m["event_dedupe"]["incident_rows_deduped"]) for m in match_summaries
                ),
                "id_collisions_within_events_total": sum(
                    int(m["event_dedupe"]["id_collision_count"]) for m in match_summaries
                ),
                "event_type_counts": event_types_list,
                "sample_rows": sample_events,
            },
            "team_goal_reconciliation": [m["team_goal_reconciliation"] for m in match_summaries],
            "minutes_formula": {
                "description": (
                    "Unused bench (not starter, no SubstitutionOn) = 0. Otherwise start = 0 "
                    "for starter or SubstitutionOn.expandedMinute for a substitute; end = cap; "
                    "if SubstitutionOff.expandedMinute >= start then end = min(end, off); if "
                    "red-card expandedMinute >= start then end = min(end, red); minutes = "
                    "max(0, end - start). cap = min(periodMinuteLimits[str(maxPeriod)], "
                    "regulation cap) with regulation cap 90 for maxPeriod=2, 105 for 3, 120 "
                    "for 4."
                ),
                "regulation_cap_by_max_period": {
                    str(k): v for k, v in REGULATION_CAP_BY_MAX_PERIOD.items()
                },
                "red_card_rule": (
                    "Card events: Yellow increments yellow_cards; SecondYellow/Red increments "
                    "red_cards only (not double-counted as yellow); dismissal expandedMinute "
                    "caps minutes for a player on the pitch."
                ),
                "synthetic_checks": minutes_formula_synthetic_checks(),
                "all_passed": all(item["passed"] for item in minutes_formula_synthetic_checks()),
            },
        },
        "standings": {
            "snapshot_date": STANDINGS_SNAPSHOT_DATE.isoformat(),
            "table_scope": "Overall only",
            "row_count_total": sum(int(s["row_count"]) for s in standings_trace),
            "db_row_counts": standings_db_counts,
            "snapshots": standings_trace,
        },
        "season_xg_sweep": {
            "sweep_date": SWEEP_DATE.isoformat(),
            "plan": extrapolation,
            "request_counts": request_counts,
            "checkpoint_primary_key": list(CHECKPOINT_COLUMNS),
            "checkpoint_statuses": ["pending", "fetched", "done"],
            "initial_checkpoint_counts": sweep_result["initial_checkpoint_counts"],
            "after_crash_checkpoint_counts": sweep_result["after_crash_checkpoint_counts"],
            "final_checkpoint_counts": sweep_result["final_checkpoint_counts"],
            "crash_trace": crash_trace,
            "checkpoint_crash_target_final": sweep_result["crash_after_resume"],
            "team_season_stats_group_counts": filter_verification,
            "checkpoints_final": sweep_result["checkpoints_final"],
            "team_season_stats": {
                "row_count": table_counts["team_season_stats"],
                "primary_key": [
                    "snapshot_date",
                    "stage_id",
                    "field",
                    "filter_key",
                    "whoscored_team_id",
                ],
                "sample_rows": xg_samples["team_season_stats_sample"]["rows"],
                "filter_key_demo": xg_samples["team_season_stats_sample"],
            },
            "player_season_stats": {
                "row_count": table_counts["player_season_stats"],
                "primary_key": [
                    "snapshot_date",
                    "stage_id",
                    "field",
                    "filter_key",
                    "whoscored_player_id",
                ],
                "sample_rows": xg_samples["player_season_stats_sample"]["rows"],
                "filter_keys": xg_samples["player_season_stats_sample"]["filter_keys"],
                "distinct_named_states": xg_samples["player_season_stats_sample"][
                    "distinct_named_states"
                ],
            },
        },
        "derived_metrics": {
            "runtime_seconds": runtime_seconds,
            "fixtures": len(catalog),
            "scrape_jobs_rows": len(jobs_after),
            "scrape_jobs_parsed": sum(1 for job in jobs_after if job["status"] == "parsed"),
            "scrape_job_events_rows": len(events_after),
            "player_match_stats_rows": table_counts["player_match_stats"],
            "starters_total": cumulative["starters"],
            "appeared_players": cumulative["appeared"],
            "unused_bench_players": cumulative["unused_bench"],
            "match_events_rows": table_counts["match_events"],
            "raw_event_rows_seen": sum(
                int(m["event_dedupe"]["raw_rows_seen"]) for m in match_summaries
            ),
            "incident_rows_deduped": sum(
                int(m["event_dedupe"]["incident_rows_deduped"]) for m in match_summaries
            ),
            "null_source_event_id_count": sum(
                int(m["event_dedupe"]["null_source_event_id_count"]) for m in match_summaries
            ),
            "standings_rows": table_counts["standings_snapshots"],
            "team_season_stats_rows": table_counts["team_season_stats"],
            "player_season_stats_rows": table_counts["player_season_stats"],
            "season_xg_rows_total": table_counts["team_season_stats"]
            + table_counts["player_season_stats"],
            "checkpoints_total": len(sweep_result["checkpoints_final"]),
            "checkpoints_done": sweep_result["final_checkpoint_counts"].get("done", 0),
            "bronze_artifacts_count": len(all_artifacts),
            "bronze_gzip_bytes_total": total_gzip_bytes,
            "bronze_dir_bytes_on_disk": bronze_total_bytes,
            "gzip": {
                "match_html": {
                    **match_html_summary,
                    "per_match": [
                        {
                            "whoscored_match_id": a["whoscored_match_id"],
                            "original_bytes": a["original_bytes"],
                            "gzip_bytes": a["gzip_bytes"],
                            "compression_ratio": a["compression_ratio"],
                            "raw_sha256": a["raw_sha256"],
                            "uncompressed_sha256": a["uncompressed_sha256"],
                        }
                        for a in match_artifacts
                    ],
                },
                "match_centre_json": {
                    "count": len(match_summaries),
                    "original_bytes_total": sum(
                        int(m["match_centre_json_bytes"]) for m in match_summaries
                    ),
                    "gzip_bytes_total": sum(
                        int(m["match_centre_json_gzip_bytes"]) for m in match_summaries
                    ),
                    "per_match": [
                        {
                            "whoscored_match_id": m["whoscored_match_id"],
                            "json_bytes": m["match_centre_json_bytes"],
                            "gzip_bytes": m["match_centre_json_gzip_bytes"],
                        }
                        for m in match_summaries
                    ],
                },
                "standings_html": {
                    **standings_html_summary,
                    "per_stage": [
                        {
                            "stage_id": a["stage_id"],
                            "league": a["league"],
                            "original_bytes": a["original_bytes"],
                            "gzip_bytes": a["gzip_bytes"],
                            "compression_ratio": a["compression_ratio"],
                            "raw_sha256": a["raw_sha256"],
                        }
                        for a in standings_artifacts
                    ],
                },
                "season_xg_feeds": {
                    **feed_summary,
                    "team": summarize_artifacts(feed_team_artifacts),
                    "player": summarize_artifacts(feed_player_artifacts),
                },
            },
            "request_reduction": {
                "old_full_sweep_12_stages": extrapolation["old_full_sweep"]["total_calls"],
                "new_xg_only_12_stages": extrapolation["planned_requests_12_stages"],
                "old_per_stage": old_calls_per_stage,
                "new_per_stage": 15,
                "calls_saved": extrapolation["reduction"]["calls_saved"],
                "percent_reduction": extrapolation["reduction"]["percent_reduction"],
                "factor_fewer": extrapolation["reduction"]["factor_fewer_calls"],
            },
            "database_bytes": {
                "ops_sqlite3": ops_bytes,
                "analytics_duckdb": analytics_bytes,
                "bronze_on_disk": bronze_total_bytes,
            },
        },
        "issues": issues,
    }
    # Compute final counts from jobs_after (ops_ro already closed).
    counts_after: dict[str, int] = {}
    for job in jobs_after:
        counts_after[job["status"]] = counts_after.get(job["status"], 0) + 1
    trace["scrape_jobs"]["final_counts"] = counts_after

    trace_bytes = json.dumps(trace, indent=2, ensure_ascii=False).encode("utf-8")
    write_atomic(trace_path, trace_bytes)
    summary_text = build_summary_markdown(trace)
    write_atomic(summary_path, summary_text.encode("utf-8"))

    print(f"Mock Phase 1 run complete in {runtime_seconds} s")
    print(f"Root: {root}")
    print(f"Trace: {trace_path} ({len(trace_bytes):,} bytes)")
    print(f"Summary: {summary_path}")
    print(
        "Matches: 4 parsed | player_match_stats rows: "
        f"{table_counts['player_match_stats']} | match_events rows: {table_counts['match_events']}"
    )
    print(
        f"Standings rows: {table_counts['standings_snapshots']} | "
        f"team_season_stats: {table_counts['team_season_stats']} | "
        f"player_season_stats: {table_counts['player_season_stats']}"
    )
    print(
        f"xG sweep: {request_counts['feed_fetch_calls']} feed fetches, "
        f"{request_counts['live_network_requests']} network, "
        f"resume reads {request_counts['raw_resume_reads']}, "
        f"extra fetches on resume {request_counts['extra_fetch_calls_on_resume']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
