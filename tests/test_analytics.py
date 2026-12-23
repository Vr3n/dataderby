"""DuckDB analytics store and idempotent upsert tests."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from dataderby.analytics import AnalyticsStore, sql_literal
from dataderby.models import (
    MatchPayload,
    PlayerMatchStat,
    StandingsPayload,
    StandingsRow,
)
from dataderby.ops import OpsStore

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def _match(shots: int = 3, players: int = 1) -> MatchPayload:
    return MatchPayload(
        schema_version=1,
        whoscored_match_id=142,
        players=[
            PlayerMatchStat(
                whoscored_player_id=7 + i,
                whoscored_team_id=10,
                player_name=f"Player {i}",
                shots=shots,
                xg=0.42,
                xa=0.18,
            )
            for i in range(players)
        ],
    )


def _standings(first_team: int = 1, rows: int = 10, points: int = 30) -> StandingsPayload:
    return StandingsPayload(
        schema_version=1,
        whoscored_competition_id=1,
        whoscored_season_id=2,
        snapshot_date=date(2026, 12, 22),
        rows=[
            StandingsRow(
                whoscored_team_id=first_team + i,
                team_name=f"Team {first_team + i}",
                rank=i + 1,
                points=points - i,
                played=16,
                won=10,
                drawn=3,
                lost=3,
                goals_for=30,
                goals_against=12,
                goal_difference=18,
                form="wwdwlw",
            )
            for i in range(rows)
        ],
    )


@pytest.fixture
def analytics(tmp_path: Path) -> Iterator[AnalyticsStore]:
    store = AnalyticsStore(tmp_path / "analytics.duckdb")
    yield store
    store.close()


def test_schema_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "analytics.duckdb"
    first = AnalyticsStore(path)
    first.close()
    second = AnalyticsStore(path)
    try:
        assert second.row_count("player_match_stats") == 0
        assert second.row_count("standings_snapshots") == 0
    finally:
        second.close()


def test_upsert_match_is_idempotent_and_prunes_removed_players(analytics: AnalyticsStore) -> None:
    first = analytics.upsert_match(_match(shots=3, players=2), raw_sha256="a" * 64, now=NOW)
    assert first.player_rows == 2 and first.standings_rows == 0
    second = analytics.upsert_match(_match(shots=5, players=1), raw_sha256="b" * 64, now=NOW)
    assert second.player_rows == 1
    assert analytics.row_count("player_match_stats") == 1
    row = analytics._conn.execute(
        "SELECT shots, xg, xa, raw_sha256 FROM player_match_stats"
    ).fetchone()
    assert row is not None and row[0] == 5 and row[1] == 0.42 and row[3] == "b" * 64


def test_upsert_match_never_touches_standings(analytics: AnalyticsStore) -> None:
    analytics.upsert_standings(_standings(), raw_sha256="a" * 64, now=NOW)
    query = (
        "SELECT whoscored_team_id, points, raw_sha256 "
        "FROM standings_snapshots ORDER BY whoscored_team_id"
    )
    before = analytics._conn.execute(query).fetchall()
    analytics.upsert_match(_match(shots=9, players=2), raw_sha256="b" * 64, now=NOW)
    after = analytics._conn.execute(query).fetchall()
    assert after == before
    assert analytics.row_count("standings_snapshots") == 10


def test_upsert_standings_replaces_day_slice_and_prunes_removed_teams(
    analytics: AnalyticsStore,
) -> None:
    first = analytics.upsert_standings(_standings(first_team=1), raw_sha256="a" * 64, now=NOW)
    assert first.standings_rows == 10
    second = analytics.upsert_standings(
        _standings(first_team=2, points=33), raw_sha256="b" * 64, now=NOW
    )
    assert second.standings_rows == 10
    assert analytics.row_count("standings_snapshots") == 10
    ids = [
        row[0]
        for row in analytics._conn.execute(
            "SELECT whoscored_team_id FROM standings_snapshots ORDER BY whoscored_team_id"
        ).fetchall()
    ]
    assert ids == list(range(2, 12))
    points = analytics._conn.execute(
        "SELECT points FROM standings_snapshots WHERE whoscored_team_id = 2"
    ).fetchone()
    assert points is not None and points[0] == 33


def test_latest_standings_view_keeps_newest_snapshot(analytics: AnalyticsStore) -> None:
    analytics.upsert_standings(_standings(points=30), raw_sha256="a" * 64, now=NOW)
    older = _standings(points=27)
    older = older.model_copy(update={"snapshot_date": date(2026, 12, 15)})
    analytics.upsert_standings(older, raw_sha256="b" * 64, now=NOW)
    rows = analytics._conn.execute(
        "SELECT snapshot_date, points FROM v_latest_standings ORDER BY whoscored_team_id"
    ).fetchall()
    assert len(rows) == 10
    assert all(str(row[0]) == "2026-12-22" for row in rows)


def test_commit_failure_rolls_back_and_preserves_original_exception(
    analytics: AnalyticsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_commit() -> None:
        raise duckdb.IOException("simulated commit failure")

    monkeypatch.setattr(analytics, "_execute_commit", failing_commit)
    with pytest.raises(duckdb.IOException, match="simulated commit failure"):
        analytics.upsert_match(_match(), raw_sha256="a" * 64, now=NOW)
    assert analytics.row_count("player_match_stats") == 0


def test_attach_ops_readonly_and_failure_counts(tmp_path: Path) -> None:
    ops = OpsStore(tmp_path / "ops.sqlite3")
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    ops.claim_next_due(now=NOW)
    ops.mark_failed(142, error_code="blocked_403", now=NOW)
    ops.enqueue(143, "2026-12-22T10:00:00Z", now=NOW)
    ops.claim_next_due(now=NOW)
    ops.reschedule_extra_time(143, next_check_at=NOW + timedelta(minutes=9), now=NOW)
    ops.enqueue(144, "2026-12-22T10:00:00Z", now=NOW)
    ops.claim_next_due(now=NOW)
    ops.reset_stale_leases(now=NOW + timedelta(minutes=11), stale_after_minutes=10)
    ops.enqueue(145, "2026-12-22T10:00:00Z", now=NOW)
    ops.claim_next_due(now=NOW)
    ops.mark_failed(145, error_code="fetch_failed", now=NOW)
    ops.requeue(145, now=NOW)
    analytics = AnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        try:
            analytics.attach_ops_readonly(tmp_path / "ops.sqlite3")
        except RuntimeError as exc:
            pytest.skip(str(exc))
        counts = dict(analytics.failure_counts())
        assert counts == {"blocked_403": 1, "fetch_failed": 1}
        assert "extra_time_wait" not in counts
        assert "stale_lease" not in counts
        assert "manual_requeue" not in counts
    finally:
        analytics.close()
        ops.close()


def test_sql_literal_escapes_and_validates() -> None:
    assert sql_literal(None) == "NULL"
    assert sql_literal(True) == "TRUE"
    assert sql_literal(3) == "3"
    assert sql_literal("O'Neil") == "'O''Neil'"
    assert sql_literal(date(2026, 12, 22)) == "DATE '2026-12-22'"
    assert sql_literal(NOW) == "TIMESTAMPTZ '2026-12-22T12:00:00Z'"
    with pytest.raises(ValueError):
        sql_literal(float("nan"))
    with pytest.raises(TypeError):
        sql_literal(object())


def test_row_count_rejects_unknown_table(analytics: AnalyticsStore) -> None:
    with pytest.raises(ValueError):
        analytics.row_count("not_a_table")
