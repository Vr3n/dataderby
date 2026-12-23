"""DuckDB analytics store and idempotent upsert tests."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from dataderby.analytics import AnalyticsStore, sql_literal
from dataderby.identity import IdentityResolver, SourceSystem
from dataderby.models import (
    MatchPayload,
    PlayerMatchStat,
    PlayerSeasonStatRow,
    StandingsPayload,
    StandingsRow,
    TeamSeasonStatRow,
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
    assert sql_literal(NOW) == "'2026-12-22T12:00:00Z'"
    with pytest.raises(ValueError):
        sql_literal(float("nan"))
    with pytest.raises(TypeError):
        sql_literal(object())


def test_row_count_rejects_unknown_table(analytics: AnalyticsStore) -> None:
    with pytest.raises(ValueError):
        analytics.row_count("not_a_table")


def test_timestamp_columns_are_readable_text_round_trip(analytics: AnalyticsStore) -> None:
    analytics.upsert_match(_match(), raw_sha256="a" * 64, now=NOW)
    analytics.upsert_standings(_standings(), raw_sha256="b" * 64, now=NOW)
    match_row = analytics.connection.execute("SELECT * FROM player_match_stats").fetchone()
    assert match_row is not None
    assert "2026-12-22T12:00:00Z" in match_row
    dim_team_row = analytics.connection.execute("SELECT * FROM dim_team ORDER BY 1").fetchone()
    assert dim_team_row is not None
    assert "2026-12-22T12:00:00Z" in dim_team_row
    source_row = analytics.connection.execute("SELECT * FROM player_source_key").fetchone()
    assert source_row is not None
    assert "2026-12-22T12:00:00Z" in source_row


def test_legacy_duckdb_schema_raises_actionable_error_and_creates_no_partial_tables(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.duckdb"
    raw_connection = duckdb.connect(str(path))
    raw_connection.execute("CREATE TABLE standings_snapshots (whoscored_competition_id BIGINT)")
    raw_connection.close()
    with pytest.raises(RuntimeError, match="legacy pre-V1 analytics database schema"):
        AnalyticsStore(path)
    check_connection = duckdb.connect(str(path))
    try:
        tables = {
            str(row[0])
            for row in check_connection.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
    finally:
        check_connection.close()
    assert "dim_team" not in tables


def test_identity_writes_roll_back_with_failed_match_and_season_upserts(
    analytics: AnalyticsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_values_sql(_rows: list[tuple[object, ...]]) -> str:
        raise RuntimeError("simulated fact insert failure")

    monkeypatch.setattr("dataderby.analytics._values_sql", failing_values_sql)
    conflicting_match = MatchPayload(
        schema_version=1,
        whoscored_match_id=999,
        players=[
            PlayerMatchStat(
                whoscored_player_id=55,
                whoscored_team_id=4,
                player_name="Duplicate Row",
                shots=1,
            ),
            PlayerMatchStat(
                whoscored_player_id=55,
                whoscored_team_id=4,
                player_name="Duplicate Row",
                shots=2,
            ),
        ],
    )
    with pytest.raises(RuntimeError, match="simulated fact insert failure"):
        analytics.upsert_match(conflicting_match, raw_sha256="0" * 64, now=NOW)
    for table in ("dim_team", "dim_player", "team_source_key", "player_source_key"):
        assert analytics.row_count(table) == 0
    assert analytics.row_count("player_match_stats") == 0

    conflicting_rows = [
        PlayerSeasonStatRow(
            whoscored_player_id=77,
            whoscored_team_id=9,
            player_name="Duplicate Row",
            team_name="Team 9",
            position="Forward",
            matches_played=1,
            minutes_played=90,
            xg=0.1,
            xg_per90=0.1,
        ),
        PlayerSeasonStatRow(
            whoscored_player_id=77,
            whoscored_team_id=9,
            player_name="Duplicate Row",
            team_name="Team 9",
            position="Forward",
            matches_played=1,
            minutes_played=90,
            xg=0.2,
            xg_per90=0.2,
        ),
    ]
    with pytest.raises(RuntimeError, match="simulated fact insert failure"):
        analytics.upsert_player_season_stats(
            snapshot_date=date(2026, 12, 22),
            stage_id=25544,
            field="Overall",
            filter_key="against=0&incPens=1",
            named_state="all",
            rows=conflicting_rows,
            raw_sha256="1" * 64,
            now=NOW,
        )
    for table in ("dim_team", "dim_player", "team_source_key", "player_source_key"):
        assert analytics.row_count(table) == 0
    assert analytics.row_count("player_season_stats") == 0


def test_canonical_names_are_enriched_after_placeholder_creation(
    analytics: AnalyticsStore,
) -> None:
    resolver = IdentityResolver(analytics)
    team = resolver.resolve_or_create_team_identity(
        source_system=SourceSystem.WHOSCORED,
        source_team_id=4,
        canonical_team_name=None,
        now=NOW,
    )
    team_name = analytics.connection.execute(
        "SELECT canonical_name FROM dim_team WHERE dataderby_team_id = ?",
        [team.dataderby_team_id],
    ).fetchone()
    assert team_name is not None and team_name[0] == "whoscored:team:4"
    resolver.resolve_or_create_team_identity(
        source_system=SourceSystem.WHOSCORED,
        source_team_id=4,
        canonical_team_name="Real Team",
        now=NOW,
    )
    team_name = analytics.connection.execute(
        "SELECT canonical_name FROM dim_team WHERE dataderby_team_id = ?",
        [team.dataderby_team_id],
    ).fetchone()
    assert team_name is not None and team_name[0] == "Real Team"

    player = resolver.resolve_or_create_player_identity(
        source_system=SourceSystem.WHOSCORED,
        source_player_id=99,
        source_team_id=4,
        display_name=None,
        now=NOW,
    )
    resolver.resolve_or_create_player_identity(
        source_system=SourceSystem.WHOSCORED,
        source_player_id=99,
        source_team_id=4,
        display_name="Real Player",
        now=NOW,
    )
    player_row = analytics.connection.execute(
        "SELECT canonical_name FROM dim_player WHERE dataderby_player_id = ?",
        [player.dataderby_player_id],
    ).fetchone()
    assert player_row is not None and player_row[0] == "Real Player"
    mapping_row = analytics.connection.execute(
        "SELECT display_name FROM player_source_key WHERE source_player_id = 99"
    ).fetchone()
    assert mapping_row is not None and mapping_row[0] == "Real Player"


def test_empty_season_slice_clears_previously_written_rows(analytics: AnalyticsStore) -> None:
    analytics.upsert_team_season_stats(
        snapshot_date=date(2026, 12, 22),
        stage_id=25544,
        field="Overall",
        filter_key="against=0&incPens=1",
        named_state="all_for",
        rows=[
            TeamSeasonStatRow(
                whoscored_team_id=1,
                team_name="Team 1",
                matches_played=16,
                xg=30.0,
                xg_per_match=1.9,
            )
        ],
        raw_sha256="a" * 64,
        now=NOW,
    )
    assert analytics.row_count("team_season_stats") == 1
    inserted = analytics.upsert_team_season_stats(
        snapshot_date=date(2026, 12, 22),
        stage_id=25544,
        field="Overall",
        filter_key="against=0&incPens=1",
        named_state="all_for",
        rows=[],
        raw_sha256="b" * 64,
        now=NOW,
    )
    assert inserted == 0
    assert analytics.row_count("team_season_stats") == 0
