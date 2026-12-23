"""Pure WhoScored season-feed URL builders and JSON row parsers.

These functions were lifted from the demo scripts so production code can parse
season statistics feeds without importing ``scripts/mock_phase1.py`` or
``scripts/live_phase1_run.py``. They perform no network I/O.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

from dataderby.models import (
    PlayerSeasonStatRow,
    PlayerSeasonSummaryRow,
    TeamSeasonStatRow,
)

DEFAULT_STAGE_ID = 25544
DEFAULT_COMPETITION_ID = 2
PLAYER_FEED_URL = "https://www.whoscored.com/statisticsfeed/1/getplayerstatistics"
TEAM_FEED_URL = "https://www.whoscored.com/statisticsfeed/1/getteamstatistics"


def build_player_stats_url(
    params: Mapping[str, str] | None = None,
    *,
    stage_id: int = DEFAULT_STAGE_ID,
    competition_id: int = DEFAULT_COMPETITION_ID,
) -> str:
    """Build the player statistics feed URL in the observed parameter order."""
    values = params or {}

    def value(key: str, default: str) -> str:
        return values.get(key, default)

    ordered = [
        ("category", value("category", "summary")),
        ("subcategory", value("subcategory", "all")),
        ("statsAccumulationType", value("statsAccumulationType", "0")),
        ("isCurrent", "true"),
        ("playerId", ""),
        ("teamIds", ""),
        ("matchId", ""),
        ("stageId", str(stage_id)),
        ("tournamentOptions", str(competition_id)),
        ("sortBy", "Rating"),
        ("sortAscending", ""),
        ("age", ""),
        ("ageComparisonType", ""),
        ("appearances", ""),
        ("appearancesComparisonType", ""),
        ("field", value("field", "Overall")),
        ("nationality", ""),
        ("positionOptions", ""),
        ("timeOfTheGameEnd", ""),
        ("timeOfTheGameStart", ""),
        ("isMinApp", value("isMinApp", "false")),
        ("page", value("page", "1")),
        ("includeZeroValues", ""),
        ("numberOfPlayersToPick", value("numberOfPlayersToPick", "1000")),
        ("incPens", value("incPens", "")),
    ]
    return f"{PLAYER_FEED_URL}?{urlencode(ordered)}"


def build_team_stats_url(
    params: Mapping[str, str] | None = None,
    *,
    stage_id: int = DEFAULT_STAGE_ID,
) -> str:
    """Build the team statistics feed URL in the observed parameter order."""
    values = params or {}

    def value(key: str, default: str) -> str:
        return values.get(key, default)

    ordered = [
        ("category", value("category", "xg-teamstats")),
        ("subcategory", value("subcategory", "summary")),
        ("statsAccumulationType", value("statsAccumulationType", "0")),
        ("field", value("field", "Overall")),
        ("tournamentOptions", ""),
        ("timeOfTheGameStart", ""),
        ("timeOfTheGameEnd", ""),
        ("teamIds", ""),
        ("stageId", str(stage_id)),
        ("sortBy", "xG"),
        ("sortAscending", "false"),
        ("page", ""),
        ("numberOfTeamsToPick", ""),
        ("isCurrent", "true"),
        ("formation", ""),
        ("incPens", value("incPens", "true")),
        ("against", value("against", "false")),
    ]
    return f"{TEAM_FEED_URL}?{urlencode(ordered)}"


def parse_team_xg_rows(raw: bytes) -> list[TeamSeasonStatRow]:
    """Parse a team xG feed body into validated season-stat rows."""
    payload = json.loads(raw.decode("utf-8"))
    rows = payload.get("teamTableStats")
    if not isinstance(rows, list) or not rows:
        raise ValueError("teamTableStats missing or empty")
    parsed: list[TeamSeasonStatRow] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("teamId") is None:
            continue
        matches_played = int(row.get("matchesPlayed") or row.get("apps") or 0)
        xg = float(row.get("xG") or 0.0)
        xg_per_match = float(
            row.get("xGPerMatch") or (xg / matches_played if matches_played else 0.0)
        )
        parsed.append(
            TeamSeasonStatRow(
                whoscored_team_id=int(row["teamId"]),
                team_name=str(row["teamName"]) if row.get("teamName") is not None else None,
                matches_played=matches_played,
                xg=xg,
                xg_per_match=xg_per_match,
            )
        )
    if not parsed:
        raise ValueError("no valid team xG rows")
    return parsed


def parse_player_xg_rows(raw: bytes) -> list[PlayerSeasonStatRow]:
    """Parse a player xG feed body into validated season-stat rows."""
    payload = json.loads(raw.decode("utf-8"))
    rows = payload.get("playerTableStats")
    if not isinstance(rows, list) or not rows:
        raise ValueError("playerTableStats missing or empty")
    parsed: list[PlayerSeasonStatRow] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("playerId") is None:
            continue
        if row.get("teamId") is None:
            continue
        parsed.append(
            PlayerSeasonStatRow(
                whoscored_player_id=int(row["playerId"]),
                whoscored_team_id=int(row["teamId"]),
                player_name=_player_name(row),
                team_name=str(row["teamName"]) if row.get("teamName") is not None else None,
                position=str(row.get("position") or row.get("positionText") or ""),
                matches_played=int(row.get("apps") or row.get("matchesPlayed") or 0),
                minutes_played=int(row.get("minsPlayed") or row.get("minutesPlayed") or 0),
                xg=float(row.get("xG") or 0.0),
                xg_per90=float(row.get("xGPerNinety") or row.get("xGPer90") or 0.0),
            )
        )
    if not parsed:
        raise ValueError("no valid player xG rows")
    return parsed


def parse_player_summary_rows(raw: bytes) -> list[PlayerSeasonSummaryRow]:
    """Parse a player Summary feed body into validated season-summary rows."""
    payload = json.loads(raw.decode("utf-8"))
    rows = payload.get("playerTableStats")
    if not isinstance(rows, list) or not rows:
        raise ValueError("playerTableStats missing or empty")
    parsed: list[PlayerSeasonSummaryRow] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("playerId") is None:
            continue
        if row.get("teamId") is None:
            continue
        parsed.append(
            PlayerSeasonSummaryRow(
                whoscored_player_id=int(row["playerId"]),
                whoscored_team_id=int(row["teamId"]),
                player_name=_player_name(row),
                team_name=str(row["teamName"]) if row.get("teamName") is not None else None,
                position=str(row.get("positionText") or row.get("position") or ""),
                apps=int(row.get("apps") or 0),
                mins_played=int(row.get("minsPlayed") or 0),
                goals=int(row.get("goal") or 0),
                assists=int(row.get("assistTotal") or 0),
                yellow_cards=int(row.get("yellowCard") or 0),
                red_cards=int(row.get("redCard") or 0),
                rating=_optional_float(row.get("rating")),
                ranking=int(row["ranking"]) if row.get("ranking") is not None else None,
                shots_per_game=_optional_float(row.get("shotsPerGame")),
                pass_success=_optional_float(row.get("passSuccess")),
                aerial_won_per_game=_optional_float(row.get("aerialWonPerGame")),
            )
        )
    if not parsed:
        raise ValueError("no valid player summary rows")
    return parsed


def _player_name(row: Mapping[str, Any]) -> str | None:
    name = row.get("playerName") or row.get("name")
    if name is not None:
        return str(name)
    parts = [str(part) for part in (row.get("firstName"), row.get("lastName")) if part]
    return " ".join(parts) if parts else None


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)
