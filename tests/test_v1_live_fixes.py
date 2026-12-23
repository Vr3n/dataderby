"""Regression tests for live-run Phase 1 fixes.

These tests pin the two schema corrections discovered during the live EPL run:

* player-season tables must qualify their primary key by team because live
  Summary/xG feeds can contain the same player id on two different teams;
* the live fanout setup must preserve the xG table while creating the Summary
  and Match Details tables.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

NOW = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)
SNAPSHOT = date(2026, 12, 23)


def _load_script(name: str, filename: str) -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_mock_player_season_pk_allows_same_player_on_two_teams(tmp_path: Path) -> None:
    """The mock xG DDL must not collide when one player id maps to two teams."""
    mock = _load_script("mock_phase1_pk_test", "mock_phase1.py")
    analytics = mock.MockAnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        rows: list[tuple[Any, ...]] = []
        for team_id, team_name in ((31, "Everton"), (167, "Man City")):
            rows.append(
                (
                    SNAPSHOT,
                    25544,
                    "Overall",
                    "against=0&incPens=1",
                    "all",
                    366116,
                    "Iliman Ndiaye",
                    team_id,
                    team_name,
                    "Forward",
                    2 if team_id == 31 else 14,
                    180 if team_id == 31 else 986,
                    0.5,
                    0.25,
                    "0" * 64,
                    NOW,
                )
            )
        inserted = analytics.upsert_player_season_stats(
            snapshot_date=SNAPSHOT,
            stage_id=25544,
            field="Overall",
            filter_key="against=0&incPens=1",
            rows=rows,
        )
        assert inserted == 2
        assert analytics.row_count("player_season_stats") == 2
        count = analytics.query_dicts(
            "SELECT COUNT(DISTINCT whoscored_team_id) AS teams "
            "FROM player_season_stats WHERE whoscored_player_id = 366116"
        )[0]["teams"]
        assert count == 2
    finally:
        analytics.close()


def test_live_summary_pk_and_xg_table_survive_fanout_setup(tmp_path: Path) -> None:
    """Live fanout setup adds Summary/Match Details without dropping xG rows."""
    mock = _load_script("mock_phase1_live_test", "mock_phase1.py")
    live = _load_script("live_phase1_fix_test", "live_phase1_run.py")
    analytics = mock.MockAnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        live.ensure_fanout_tables(analytics)
        summary_rows = [
            {
                "whoscored_player_id": 400496,
                "player_name": "Daniel Muñoz",
                "whoscored_team_id": team_id,
                "team_name": team_name,
                "position": "Defender",
                "apps": 14 if team_id == 174 else 1,
                "mins_played": 1116 if team_id == 174 else 55,
                "goals": 0,
                "assists": 0,
                "yellow_cards": 0,
                "red_cards": 0,
                "rating": 6.8,
                "ranking": 101 if team_id == 174 else 474,
                "shots_per_game": 0.2,
                "pass_success": 80.0,
                "aerial_won_per_game": 1.0,
            }
            for team_id, team_name in ((174, "Nottingham Forest"), (162, "Crystal Palace"))
        ]
        inserted = live.upsert_summary_rows(
            analytics,
            snapshot_date=SNAPSHOT,
            rows=summary_rows,
            raw_sha256="0" * 64,
            now=NOW,
        )
        assert inserted == 2
        assert analytics.query_dicts("SELECT COUNT(*) AS n FROM player_season_summary")[0]["n"] == 2

        # The xG table must still exist after fanout setup and accept the same
        # player on two teams once the live-corrected DDL is in place.
        xg_rows = [
            (
                SNAPSHOT,
                25544,
                "Overall",
                "against=0&incPens=1",
                "all",
                400496,
                "Daniel Muñoz",
                team_id,
                team_name,
                "Defender",
                14,
                1116,
                0.10,
                0.01,
                "0" * 64,
                NOW,
            )
            for team_id, team_name in ((174, "Nottingham Forest"), (162, "Crystal Palace"))
        ]
        inserted_xg = analytics.upsert_player_season_stats(
            snapshot_date=SNAPSHOT,
            stage_id=25544,
            field="Overall",
            filter_key="against=0&incPens=1",
            rows=xg_rows,
        )
        assert inserted_xg == 2
        assert analytics.row_count("player_season_stats") == 2
    finally:
        analytics.close()


def test_live_team_xg_parser_accepts_overall_rows() -> None:
    """The live team xG parser maps the observed Overall/all_for payload shape."""
    live = _load_script("live_phase1_team_parser_test", "live_phase1_run.py")
    raw = (
        b'{"teamTableStats":[{"teamId":211,"teamName":"Brighton","apps":16,'
        b'"xG":35.3853,"xGPerMatch":2.2116}],"paging":{},"statColumns":[]}'
    )
    rows = live.parse_team_xg_rows(raw)
    assert len(rows) == 1
    assert rows[0]["whoscored_team_id"] == 211
    assert rows[0]["team_name"] == "Brighton"
    assert rows[0]["matches_played"] == 16
    assert rows[0]["xg"] == 35.3853
