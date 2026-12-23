"""DuckDB analytical store with idempotent natural-key upserts."""

import contextlib
import math
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from dataderby.models import MatchPayload, StandingsPayload
from dataderby.timeutil import to_iso

_SQL_ROOT = Path(__file__).resolve().parents[2] / "sql"
_DEFAULT_SCHEMA = _SQL_ROOT / "002_duckdb_analytics.sql"

OPERATIONAL_ERROR_CODES = frozenset({"extra_time_wait", "stale_lease", "manual_requeue"})

_PLAYER_COLUMNS = (
    "whoscored_match_id",
    "whoscored_player_id",
    "whoscored_team_id",
    "player_name",
    "shots",
    "xg",
    "xa",
    "raw_sha256",
    "updated_at",
)

_STANDINGS_COLUMNS = (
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


@dataclass(frozen=True)
class UpsertCounts:
    """Rows offered to each DuckDB table in one idempotent commit."""

    player_rows: int
    standings_rows: int


def sql_literal(value: object) -> str:
    """Render a scalar as a safe DuckDB SQL literal.

    Raises:
        ValueError: For non-finite floats.
        TypeError: For unsupported Python values.
    """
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


def _values_sql(rows: list[tuple[object, ...]]) -> str:
    rendered = ["(" + ", ".join(sql_literal(value) for value in row) + ")" for row in rows]
    return ", ".join(rendered)


class AnalyticsStore:
    """Owns the DuckDB analytics database and its idempotent writes."""

    def __init__(self, path: Path, schema_path: Path | None = None) -> None:
        """Open the database and apply the idempotent analytical schema.

        Args:
            path: DuckDB database file path.
            schema_path: Optional override for the DDL file.
        """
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
        schema = schema_path or _DEFAULT_SCHEMA
        self._conn.execute(schema.read_text(encoding="utf-8"))

    def _rollback_quietly(self) -> None:
        with contextlib.suppress(Exception):
            self._conn.execute("ROLLBACK")

    def _execute_commit(self) -> None:
        self._conn.execute("COMMIT")

    def _commit(self) -> None:
        try:
            self._execute_commit()
        except Exception:
            self._rollback_quietly()
            raise

    def upsert_match(
        self,
        payload: MatchPayload,
        *,
        raw_sha256: str,
        now: datetime,
    ) -> UpsertCounts:
        """Upsert one match's player rows only; never touches standings."""
        player_rows: list[tuple[object, ...]] = [
            (
                payload.whoscored_match_id,
                row.whoscored_player_id,
                row.whoscored_team_id,
                row.player_name,
                row.shots,
                row.xg,
                row.xa,
                raw_sha256,
                now,
            )
            for row in payload.players
        ]

        self._conn.execute("BEGIN TRANSACTION")
        try:
            self._conn.execute(
                f"""
                DELETE FROM player_match_stats
                WHERE whoscored_match_id = {sql_literal(payload.whoscored_match_id)}
                """
            )
            columns = ", ".join(_PLAYER_COLUMNS)
            update_columns = ", ".join(
                f"{column} = EXCLUDED.{column}"
                for column in _PLAYER_COLUMNS
                if column not in {"whoscored_match_id", "whoscored_player_id"}
            )
            self._conn.execute(
                f"""
                INSERT INTO player_match_stats ({columns})
                VALUES {_values_sql(player_rows)}
                ON CONFLICT (whoscored_match_id, whoscored_player_id)
                DO UPDATE SET {update_columns}
                """
            )
            self._commit()
        except Exception:
            self._rollback_quietly()
            raise

        return UpsertCounts(player_rows=len(player_rows), standings_rows=0)

    def upsert_standings(
        self,
        payload: StandingsPayload,
        *,
        raw_sha256: str,
        now: datetime,
    ) -> UpsertCounts:
        """Replace one validated full-table standings day slice."""
        rows: list[tuple[object, ...]] = [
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
                now,
            )
            for row in payload.rows
        ]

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
            columns = ", ".join(_STANDINGS_COLUMNS)
            update_columns = ", ".join(
                f"{column} = EXCLUDED.{column}"
                for column in _STANDINGS_COLUMNS
                if column
                not in {
                    "whoscored_competition_id",
                    "whoscored_season_id",
                    "snapshot_date",
                    "whoscored_team_id",
                }
            )
            self._conn.execute(
                f"""
                INSERT INTO standings_snapshots ({columns})
                VALUES {_values_sql(rows)}
                ON CONFLICT (
                    whoscored_competition_id,
                    whoscored_season_id,
                    snapshot_date,
                    whoscored_team_id
                )
                DO UPDATE SET {update_columns}
                """
            )
            self._commit()
        except Exception:
            self._rollback_quietly()
            raise

        return UpsertCounts(player_rows=0, standings_rows=len(rows))

    def attach_ops_readonly(self, ops_path: Path) -> None:
        """Attach the SQLite operational database read-only as ``ops``.

        The DuckDB ``sqlite`` extension is optional for V1 (the worker reads
        SQLite through the standard library). If it is not installed, install
        it once explicitly with ``INSTALL sqlite`` in DuckDB.
        """
        escaped = ops_path.resolve().as_posix().replace("'", "''")
        try:
            self._conn.execute("LOAD sqlite")
            self._conn.execute(f"ATTACH '{escaped}' AS ops (TYPE sqlite, READ_ONLY)")
        except duckdb.Error as exc:
            raise RuntimeError(
                "DuckDB sqlite extension is not installed; run `INSTALL sqlite` once"
            ) from exc

    def failure_counts(self) -> list[tuple[str, int]]:
        """Count failure error codes from the attached SQLite event table."""
        operational = ", ".join(sql_literal(code) for code in sorted(OPERATIONAL_ERROR_CODES))
        rows: list[tuple[Any, ...]] = self._conn.execute(
            f"""
            SELECT error_code, COUNT(*) AS failures
            FROM ops.scrape_job_events
            WHERE error_code IS NOT NULL
              AND error_code NOT IN ({operational})
            GROUP BY error_code
            ORDER BY error_code
            """
        ).fetchall()
        return [(str(row[0]), int(row[1])) for row in rows]

    def row_count(self, table: str) -> int:
        """Return the row count of a known analytical table."""
        if table not in {"player_match_stats", "standings_snapshots"}:
            raise ValueError(f"unknown table: {table}")
        row = self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        assert row is not None
        return int(row[0])

    def close(self) -> None:
        """Close the DuckDB connection."""
        self._conn.close()
