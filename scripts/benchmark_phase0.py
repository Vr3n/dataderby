"""Repeatable Phase 0 performance and storage benchmark.

Runs a synthetic 250-match player-stats workload and, when a production
DuckDB path is supplied, replays real production standings snapshots through
the Phase 0 ``StandingsPayload`` + ``upsert_standings`` contract. The
production database is copied to a temporary directory and never modified.
"""

import argparse
import json
import shutil
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

from dataderby.analytics import AnalyticsStore
from dataderby.models import (
    MatchPayload,
    PlayerMatchStat,
    StandingsPayload,
    StandingsRow,
)
from dataderby.ops import OpsStore
from dataderby.pipeline import FetchResult, process_one
from dataderby.settings import Settings

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
SYNTHETIC_MATCHES = 250
SYNTHETIC_PLAYERS = 22


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def benchmark_synthetic_matches(root: Path) -> dict[str, object]:
    """Process 250 matches with 22 players each through the full local pipeline."""
    settings = Settings(data_dir=root / "synthetic")
    ops = OpsStore(
        settings.ops_db,
        post_match_offset_minutes=settings.initial_post_match_offset_minutes,
    )
    analytics = AnalyticsStore(settings.analytics_db)
    payloads: dict[int, bytes] = {}
    for index in range(SYNTHETIC_MATCHES):
        match_id = 1000 + index
        payload = MatchPayload(
            schema_version=1,
            whoscored_match_id=match_id,
            players=[
                PlayerMatchStat(
                    whoscored_player_id=100 + player,
                    whoscored_team_id=10 + (player // 11),
                    player_name=f"Player {player}",
                    shots=player % 5,
                    xg=round((player % 7) * 0.1, 2),
                    xa=round((player % 3) * 0.05, 2),
                )
                for player in range(SYNTHETIC_PLAYERS)
            ],
        )
        payloads[match_id] = payload.model_dump_json().encode("utf-8")
        ops.enqueue(match_id, "2026-12-22T08:00:00Z", now=NOW)

    started = time.perf_counter()
    for index in range(SYNTHETIC_MATCHES):
        match_id = 1000 + index
        outcome = process_one(
            ops,
            analytics,
            settings,
            lambda job, mid=match_id: FetchResult(kind="valid", payload=payloads[mid]),
            now=NOW + timedelta(seconds=index),
        )
        if outcome is None or outcome.action != "parsed":
            raise RuntimeError(f"unexpected outcome for {match_id}: {outcome}")
    elapsed = time.perf_counter() - started
    rows = analytics.row_count("player_match_stats")
    ops.close()
    analytics.close()
    return {
        "matches": SYNTHETIC_MATCHES,
        "players_per_match": SYNTHETIC_PLAYERS,
        "rows": rows,
        "elapsed_s": round(elapsed, 3),
        "per_match_ms": round(elapsed / SYNTHETIC_MATCHES * 1000, 2),
        "ops_db_bytes": settings.ops_db.stat().st_size,
        "analytics_db_bytes": settings.analytics_db.stat().st_size,
        "bronze_bytes": _dir_size(settings.bronze_dir),
        "total_bytes": _dir_size(settings.data_dir),
    }


def benchmark_production_standings(production_db: Path, root: Path) -> dict[str, object]:
    """Replay production standings snapshots into the Phase 0 standings contract."""
    copy = root / "production.duckdb"
    shutil.copy2(production_db, copy)
    source = duckdb.connect(str(copy), read_only=True)
    rows = source.execute(
        """
        SELECT
            s.snapshot_id,
            s.whoscored_tournament_id,
            s.whoscored_season_id,
            CAST(s.observed_at AS VARCHAR) AS observed_at,
            f.whoscored_team_id,
            f.whoscored_team_name,
            f.rank_overall,
            f.points_overall,
            f.played_overall,
            f.won_overall,
            f.drawn_overall,
            f.lost_overall,
            f.goals_for_overall,
            f.goals_against_overall,
            f.goal_difference_overall,
            f.form_overall
        FROM main.competition_snapshot AS s
        JOIN main.fact_standings_snapshot AS f USING (snapshot_id)
        ORDER BY s.observed_at, f.rank_overall, f.whoscored_team_id
        """
    ).fetchall()
    source.close()

    grouped: dict[tuple[str, int, int, object], list[StandingsRow]] = {}
    metadata: dict[tuple[str, int, int, object], tuple[int, int, object]] = {}
    for row in rows:
        (
            snapshot_id,
            competition_id,
            season_id,
            observed_at_text,
            team_id,
            team_name,
            rank,
            points,
            played,
            won,
            drawn,
            lost,
            goals_for,
            goals_against,
            goal_difference,
            form,
        ) = row
        observed = datetime.fromisoformat(str(observed_at_text).replace(" ", "T"))
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=UTC)
        snapshot_date = observed.astimezone(UTC).date()
        key = (str(snapshot_id), int(competition_id), int(season_id), snapshot_date)
        metadata[key] = (int(competition_id), int(season_id), snapshot_date)
        grouped.setdefault(key, []).append(
            StandingsRow(
                whoscored_team_id=int(team_id),
                team_name=team_name,
                rank=int(rank),
                points=int(points),
                played=int(played),
                won=int(won),
                drawn=int(drawn),
                lost=int(lost),
                goals_for=int(goals_for),
                goals_against=int(goals_against),
                goal_difference=int(goal_difference),
                form=form,
            )
        )

    settings = Settings(data_dir=root / "production-replay")
    analytics = AnalyticsStore(settings.analytics_db)
    started = time.perf_counter()
    validated_snapshots = 0
    for snapshot_id, competition_id, season_id, snapshot_date in grouped:
        payload = StandingsPayload(
            schema_version=1,
            whoscored_competition_id=competition_id,
            whoscored_season_id=season_id,
            snapshot_date=snapshot_date,
            rows=grouped[(snapshot_id, competition_id, season_id, snapshot_date)],
        )
        analytics.upsert_standings(payload, raw_sha256="0" * 64, now=NOW)
        validated_snapshots += 1
    elapsed = time.perf_counter() - started
    standings_rows_after = analytics.row_count("standings_snapshots")
    analytics.close()
    distinct_days = {(meta[0], meta[1], meta[2]) for meta in metadata.values()}
    return {
        "production_db": str(production_db),
        "production_db_bytes": production_db.stat().st_size,
        "source_rows": len(rows),
        "snapshots": validated_snapshots,
        "distinct_competition_season_days": len(distinct_days),
        "min_rows_per_snapshot": min(len(v) for v in grouped.values()),
        "max_rows_per_snapshot": max(len(v) for v in grouped.values()),
        "rows_after_daily_upsert": standings_rows_after,
        "elapsed_s": round(elapsed, 3),
        "per_snapshot_ms": round(elapsed / validated_snapshots * 1000, 2),
        "analytics_db_bytes": settings.analytics_db.stat().st_size,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--production-duckdb",
        type=Path,
        default=None,
        help="Optional read-only production DuckDB file to copy and replay standings from",
    )
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="dataderby-phase0-bench-"))
    result: dict[str, object] = {
        "synthetic_matches": benchmark_synthetic_matches(root),
    }
    if args.production_duckdb is not None and args.production_duckdb.exists():
        result["production_standings"] = benchmark_production_standings(
            args.production_duckdb, root
        )
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
