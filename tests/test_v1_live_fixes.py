"""Regression tests for live-run schema corrections and season feed parsers.

These tests now exercise production modules directly; the old demo scripts
(`scripts/mock_phase1.py`, `scripts/live_phase1_run.py`) were removed after the
live adapter moved into `src/dataderby`.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

from dataderby.analytics import AnalyticsStore
from dataderby.models import (
    PlayerSeasonStatRow,
    PlayerSeasonSummaryRow,
)
from dataderby.whoscored_feeds import (
    build_player_stats_url,
    build_team_stats_url,
    parse_player_summary_rows,
    parse_player_xg_rows,
    parse_team_xg_rows,
)

NOW = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)
SNAPSHOT = date(2026, 12, 23)


def _player_xg(team_id: int, xg: float) -> PlayerSeasonStatRow:
    return PlayerSeasonStatRow(
        whoscored_player_id=366116,
        whoscored_team_id=team_id,
        player_name="Iliman Ndiaye",
        team_name=f"Team {team_id}",
        position="Forward",
        matches_played=2 if team_id == 31 else 14,
        minutes_played=180 if team_id == 31 else 986,
        xg=xg,
        xg_per90=0.25,
    )


def _player_summary(team_id: int) -> PlayerSeasonSummaryRow:
    return PlayerSeasonSummaryRow(
        whoscored_player_id=400496,
        whoscored_team_id=team_id,
        player_name="Daniel Muñoz",
        team_name="Nottingham Forest" if team_id == 174 else "Crystal Palace",
        position="Defender",
        apps=14 if team_id == 174 else 1,
        mins_played=1116 if team_id == 174 else 55,
        goals=0,
        assists=0,
        yellow_cards=0,
        red_cards=0,
        rating=6.8,
        ranking=101 if team_id == 174 else 474,
        shots_per_game=0.2,
        pass_success=80.0,
        aerial_won_per_game=1.0,
    )


def test_player_season_pk_allows_same_player_on_two_teams(tmp_path: Path) -> None:
    """The production player-season table keeps both teams for one player id."""
    analytics = AnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        inserted = analytics.upsert_player_season_stats(
            snapshot_date=SNAPSHOT,
            stage_id=25544,
            field="Overall",
            filter_key="against=0&incPens=1",
            named_state="all",
            rows=[_player_xg(31, 0.5), _player_xg(167, 0.7)],
            raw_sha256="0" * 64,
            now=NOW,
        )
        assert inserted == 2
        assert analytics.row_count("player_season_stats") == 2
        row = analytics.connection.execute(
            "SELECT COUNT(DISTINCT whoscored_team_id) FROM player_season_stats "
            "WHERE whoscored_player_id = 366116"
        ).fetchone()
        assert row is not None and row[0] == 2
    finally:
        analytics.close()


def test_summary_and_xg_tables_keep_team_qualified_rows(tmp_path: Path) -> None:
    """Summary and player-xG tables coexist with duplicate player ids across teams."""
    analytics = AnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        inserted_summary = analytics.upsert_player_season_summary(
            snapshot_date=SNAPSHOT,
            stage_id=25544,
            field="Overall",
            rows=[_player_summary(174), _player_summary(162)],
            raw_sha256="0" * 64,
            now=NOW,
        )
        assert inserted_summary == 2
        assert analytics.row_count("player_season_summary") == 2

        inserted_xg = analytics.upsert_player_season_stats(
            snapshot_date=SNAPSHOT,
            stage_id=25544,
            field="Overall",
            filter_key="against=0&incPens=1",
            named_state="all",
            rows=[_player_xg(174, 0.1), _player_xg(162, 0.2)],
            raw_sha256="0" * 64,
            now=NOW,
        )
        assert inserted_xg == 2
        assert analytics.row_count("player_season_stats") == 2
        summary_teams = analytics.connection.execute(
            "SELECT COUNT(DISTINCT whoscored_team_id) FROM player_season_summary "
            "WHERE whoscored_player_id = 400496"
        ).fetchone()
        assert summary_teams is not None and summary_teams[0] == 2
    finally:
        analytics.close()


def test_live_team_xg_parser_accepts_overall_rows() -> None:
    """The production team xG parser maps the observed Overall/all_for shape."""
    raw = (
        b'{"teamTableStats":[{"teamId":211,"teamName":"Brighton","apps":16,'
        b'"xG":35.3853,"xGPerMatch":2.2116}],"paging":{},"statColumns":[]}'
    )
    rows = parse_team_xg_rows(raw)
    assert len(rows) == 1
    assert rows[0].whoscored_team_id == 211
    assert rows[0].team_name == "Brighton"
    assert rows[0].matches_played == 16
    assert rows[0].xg == 35.3853
    assert rows[0].xg_per_match == 2.2116


def test_player_feed_parsers_and_url_builders() -> None:
    summary_raw = json.dumps(
        {
            "playerTableStats": [
                {
                    "playerId": 400496,
                    "teamId": 174,
                    "playerName": "Daniel Muñoz",
                    "teamName": "Nottingham Forest",
                    "positionText": "Defender",
                    "apps": 14,
                    "minsPlayed": 1116,
                    "goal": 0,
                    "assistTotal": 0,
                    "yellowCard": 0,
                    "redCard": 0,
                    "rating": 6.8,
                    "ranking": 101,
                    "shotsPerGame": 0.2,
                    "passSuccess": 80.0,
                    "aerialWonPerGame": 1.0,
                }
            ]
        }
    ).encode("utf-8")
    summary_rows = parse_player_summary_rows(summary_raw)
    assert len(summary_rows) == 1
    summary = summary_rows[0]
    assert summary.whoscored_player_id == 400496
    assert summary.whoscored_team_id == 174
    assert summary.player_name == "Daniel Muñoz"
    assert summary.rating == 6.8
    assert summary.ranking == 101

    xg_raw = json.dumps(
        {
            "playerTableStats": [
                {
                    "playerId": 366116,
                    "teamId": 31,
                    "playerName": "Iliman Ndiaye",
                    "teamName": "Everton",
                    "position": "Forward",
                    "apps": 2,
                    "minsPlayed": 180,
                    "xG": 0.5,
                    "xGPerNinety": 0.25,
                }
            ]
        }
    ).encode("utf-8")
    xg_rows = parse_player_xg_rows(xg_raw)
    assert len(xg_rows) == 1
    assert xg_rows[0].whoscored_player_id == 366116
    assert xg_rows[0].xg == 0.5
    assert xg_rows[0].xg_per90 == 0.25

    player_url = build_player_stats_url({"field": "Overall"})
    assert "statisticsfeed/1/getplayerstatistics" in player_url
    assert "field=Overall" in player_url
    assert "stageId=25544" in player_url
    team_url = build_team_stats_url()
    assert "getteamstatistics" in team_url
    assert "category=xg-teamstats" in team_url
