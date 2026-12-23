"""DuckDB analytical store with idempotent natural-key upserts."""

import contextlib
import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from dataderby.models import (
    MatchPayload,
    PlayerSeasonStatRow,
    PlayerSeasonSummaryRow,
    StandingsPayload,
    TeamSeasonStatRow,
)
from dataderby.timeutil import to_iso

_SQL_ROOT = Path(__file__).resolve().parents[2] / "sql"
_DEFAULT_SCHEMA = _SQL_ROOT / "002_duckdb_analytics.sql"

OPERATIONAL_ERROR_CODES = frozenset({"extra_time_wait", "stale_lease", "manual_requeue"})
SOURCE_SYSTEM_WHOSCORED = "whoscored"

_PLAYER_COLUMNS = (
    "source_system",
    "whoscored_match_id",
    "whoscored_player_id",
    "whoscored_team_id",
    "dataderby_team_id",
    "dataderby_player_id",
    "player_name",
    "shots",
    "xg",
    "xa",
    "raw_sha256",
    "updated_at",
)

_STANDINGS_COLUMNS = (
    "source_system",
    "whoscored_competition_id",
    "whoscored_season_id",
    "snapshot_date",
    "whoscored_team_id",
    "dataderby_team_id",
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

_TEAM_SEASON_COLUMNS = (
    "source_system",
    "snapshot_date",
    "stage_id",
    "field",
    "filter_key",
    "named_state",
    "whoscored_team_id",
    "dataderby_team_id",
    "team_name",
    "matches_played",
    "xg",
    "xg_per_match",
    "raw_sha256",
    "updated_at",
)

_PLAYER_SEASON_COLUMNS = (
    "source_system",
    "snapshot_date",
    "stage_id",
    "field",
    "filter_key",
    "named_state",
    "whoscored_player_id",
    "whoscored_team_id",
    "dataderby_player_id",
    "dataderby_team_id",
    "player_name",
    "team_name",
    "position",
    "matches_played",
    "minutes_played",
    "xg",
    "xg_per90",
    "raw_sha256",
    "updated_at",
)

_PLAYER_SUMMARY_COLUMNS = (
    "source_system",
    "snapshot_date",
    "stage_id",
    "field",
    "whoscored_player_id",
    "whoscored_team_id",
    "dataderby_player_id",
    "dataderby_team_id",
    "player_name",
    "team_name",
    "position",
    "apps",
    "mins_played",
    "goals",
    "assists",
    "yellow_cards",
    "red_cards",
    "rating",
    "ranking",
    "shots_per_game",
    "pass_success",
    "aerial_won_per_game",
    "raw_sha256",
    "updated_at",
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
        return f"'{to_iso(value)}'"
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
        self._transaction_depth = 0
        self._check_existing_schema_compatibility(path)
        schema = schema_path or _DEFAULT_SCHEMA
        self._conn.execute(schema.read_text(encoding="utf-8"))

    def _check_existing_schema_compatibility(self, path: Path) -> None:
        """Reject pre-V1 databases before applying new DDL or partial tables."""
        existing_tables = {
            str(row[0])
            for row in self._conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        legacy_tables: list[str] = []
        for table in (
            "player_match_stats",
            "standings_snapshots",
            "player_season_stats",
            "player_season_summary",
        ):
            if table not in existing_tables:
                continue
            columns = {
                str(row[1])
                for row in self._conn.execute(f"PRAGMA table_info('{table}')").fetchall()
            }
            if "source_system" not in columns:
                legacy_tables.append(table)
        if legacy_tables:
            self._conn.close()
            raise RuntimeError(
                "legacy pre-V1 analytics database schema detected at "
                f"{path} (missing source_system on {', '.join(sorted(legacy_tables))}); "
                "back up the file, then delete it and run `dataderby init` to rebuild "
                "the V1 multi-source schema"
            )

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        """Expose the single DuckDB connection for same-store collaborators."""
        return self._conn

    @property
    def in_transaction(self) -> bool:
        """Whether this store currently owns an active DuckDB transaction."""
        return self._transaction_depth > 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run identity resolution and fact writes in one atomic transaction.

        Nested calls join the outer transaction so a collaborator such as
        ``IdentityResolver`` never issues a second ``BEGIN TRANSACTION``.
        """
        if self._transaction_depth > 0:
            self._transaction_depth += 1
            try:
                yield
            finally:
                self._transaction_depth -= 1
            return
        self._conn.execute("BEGIN TRANSACTION")
        self._transaction_depth = 1
        try:
            yield
            self._commit()
        except Exception:
            self._rollback_quietly()
            raise
        finally:
            self._transaction_depth = 0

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
        from dataderby.identity import IdentityResolver, SourceSystem

        resolver = IdentityResolver(self)
        with self.transaction():
            player_rows: list[tuple[object, ...]] = []
            for row in payload.players:
                team_resolution = resolver.resolve_or_create_team_identity(
                    source_system=SourceSystem.WHOSCORED,
                    source_team_id=row.whoscored_team_id,
                    canonical_team_name=None,
                    now=now,
                )
                player_resolution = resolver.resolve_or_create_player_identity(
                    source_system=SourceSystem.WHOSCORED,
                    source_player_id=row.whoscored_player_id,
                    source_team_id=row.whoscored_team_id,
                    display_name=row.player_name,
                    now=now,
                )
                player_rows.append(
                    (
                        SOURCE_SYSTEM_WHOSCORED,
                        payload.whoscored_match_id,
                        row.whoscored_player_id,
                        row.whoscored_team_id,
                        team_resolution.dataderby_team_id,
                        player_resolution.dataderby_player_id,
                        row.player_name,
                        row.shots,
                        row.xg,
                        row.xa,
                        raw_sha256,
                        now,
                    )
                )

            self._conn.execute(
                f"""
                DELETE FROM player_match_stats
                WHERE source_system = {sql_literal(SOURCE_SYSTEM_WHOSCORED)}
                  AND whoscored_match_id = {sql_literal(payload.whoscored_match_id)}
                """
            )
            columns = ", ".join(_PLAYER_COLUMNS)
            update_columns = ", ".join(
                f"{column} = EXCLUDED.{column}"
                for column in _PLAYER_COLUMNS
                if column
                not in {
                    "source_system",
                    "whoscored_match_id",
                    "whoscored_player_id",
                    "whoscored_team_id",
                }
            )
            self._conn.execute(
                f"""
                INSERT INTO player_match_stats ({columns})
                VALUES {_values_sql(player_rows)}
                ON CONFLICT (
                    source_system,
                    whoscored_match_id,
                    whoscored_player_id,
                    whoscored_team_id
                )
                DO UPDATE SET {update_columns}
                """
            )

        return UpsertCounts(player_rows=len(player_rows), standings_rows=0)

    def upsert_standings(
        self,
        payload: StandingsPayload,
        *,
        raw_sha256: str,
        now: datetime,
    ) -> UpsertCounts:
        """Replace one validated full-table standings day slice."""
        from dataderby.identity import IdentityResolver, SourceSystem

        resolver = IdentityResolver(self)
        with self.transaction():
            rows: list[tuple[object, ...]] = []
            for row in payload.rows:
                team_resolution = resolver.resolve_or_create_team_identity(
                    source_system=SourceSystem.WHOSCORED,
                    source_team_id=row.whoscored_team_id,
                    canonical_team_name=row.team_name,
                    now=now,
                )
                rows.append(
                    (
                        SOURCE_SYSTEM_WHOSCORED,
                        payload.whoscored_competition_id,
                        payload.whoscored_season_id,
                        payload.snapshot_date,
                        row.whoscored_team_id,
                        team_resolution.dataderby_team_id,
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
                )

            self._conn.execute(
                f"""
                DELETE FROM standings_snapshots
                WHERE source_system = {sql_literal(SOURCE_SYSTEM_WHOSCORED)}
                  AND whoscored_competition_id = {sql_literal(payload.whoscored_competition_id)}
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
                    "source_system",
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
                    source_system,
                    whoscored_competition_id,
                    whoscored_season_id,
                    snapshot_date,
                    whoscored_team_id
                )
                DO UPDATE SET {update_columns}
                """
            )

        return UpsertCounts(player_rows=0, standings_rows=len(rows))

    def upsert_team_season_stats(
        self,
        *,
        snapshot_date: date,
        stage_id: int,
        field: str,
        filter_key: str,
        named_state: str,
        rows: list[TeamSeasonStatRow],
        raw_sha256: str,
        now: datetime,
    ) -> int:
        """Replace one team season-stat slice with identity-resolved rows."""
        from dataderby.identity import IdentityResolver, SourceSystem

        resolver = IdentityResolver(self)
        values: list[tuple[object, ...]] = []
        with self.transaction():
            for row in rows:
                team_resolution = resolver.resolve_or_create_team_identity(
                    source_system=SourceSystem.WHOSCORED,
                    source_team_id=row.whoscored_team_id,
                    canonical_team_name=row.team_name,
                    now=now,
                )
                values.append(
                    (
                        SOURCE_SYSTEM_WHOSCORED,
                        snapshot_date,
                        stage_id,
                        field,
                        filter_key,
                        named_state,
                        row.whoscored_team_id,
                        team_resolution.dataderby_team_id,
                        row.team_name,
                        row.matches_played,
                        row.xg,
                        row.xg_per_match,
                        raw_sha256,
                        now,
                    )
                )
            self._replace_season_slice(
                table="team_season_stats",
                columns=_TEAM_SEASON_COLUMNS,
                values=values,
                delete_clause=(
                    f"source_system = {sql_literal(SOURCE_SYSTEM_WHOSCORED)} "
                    f"AND snapshot_date = {sql_literal(snapshot_date)} "
                    f"AND stage_id = {sql_literal(stage_id)} "
                    f"AND field = {sql_literal(field)} "
                    f"AND filter_key = {sql_literal(filter_key)}"
                ),
            )
        return len(values)

    def upsert_player_season_stats(
        self,
        *,
        snapshot_date: date,
        stage_id: int,
        field: str,
        filter_key: str,
        named_state: str,
        rows: list[PlayerSeasonStatRow],
        raw_sha256: str,
        now: datetime,
    ) -> int:
        """Replace one player xG slice; the PK is team-qualified."""
        from dataderby.identity import IdentityResolver, SourceSystem

        resolver = IdentityResolver(self)
        values: list[tuple[object, ...]] = []
        with self.transaction():
            for row in rows:
                team_resolution = resolver.resolve_or_create_team_identity(
                    source_system=SourceSystem.WHOSCORED,
                    source_team_id=row.whoscored_team_id,
                    canonical_team_name=row.team_name,
                    now=now,
                )
                player_resolution = resolver.resolve_or_create_player_identity(
                    source_system=SourceSystem.WHOSCORED,
                    source_player_id=row.whoscored_player_id,
                    source_team_id=row.whoscored_team_id,
                    display_name=row.player_name,
                    now=now,
                )
                values.append(
                    (
                        SOURCE_SYSTEM_WHOSCORED,
                        snapshot_date,
                        stage_id,
                        field,
                        filter_key,
                        named_state,
                        row.whoscored_player_id,
                        row.whoscored_team_id,
                        player_resolution.dataderby_player_id,
                        team_resolution.dataderby_team_id,
                        row.player_name,
                        row.team_name,
                        row.position,
                        row.matches_played,
                        row.minutes_played,
                        row.xg,
                        row.xg_per90,
                        raw_sha256,
                        now,
                    )
                )
            self._replace_season_slice(
                table="player_season_stats",
                columns=_PLAYER_SEASON_COLUMNS,
                values=values,
                delete_clause=(
                    f"source_system = {sql_literal(SOURCE_SYSTEM_WHOSCORED)} "
                    f"AND snapshot_date = {sql_literal(snapshot_date)} "
                    f"AND stage_id = {sql_literal(stage_id)} "
                    f"AND field = {sql_literal(field)} "
                    f"AND filter_key = {sql_literal(filter_key)}"
                ),
            )
        return len(values)

    def upsert_player_season_summary(
        self,
        *,
        snapshot_date: date,
        stage_id: int,
        field: str,
        rows: list[PlayerSeasonSummaryRow],
        raw_sha256: str,
        now: datetime,
    ) -> int:
        """Replace one player Summary slice; the PK is team-qualified."""
        from dataderby.identity import IdentityResolver, SourceSystem

        resolver = IdentityResolver(self)
        values: list[tuple[object, ...]] = []
        with self.transaction():
            for row in rows:
                team_resolution = resolver.resolve_or_create_team_identity(
                    source_system=SourceSystem.WHOSCORED,
                    source_team_id=row.whoscored_team_id,
                    canonical_team_name=row.team_name,
                    now=now,
                )
                player_resolution = resolver.resolve_or_create_player_identity(
                    source_system=SourceSystem.WHOSCORED,
                    source_player_id=row.whoscored_player_id,
                    source_team_id=row.whoscored_team_id,
                    display_name=row.player_name,
                    now=now,
                )
                values.append(
                    (
                        SOURCE_SYSTEM_WHOSCORED,
                        snapshot_date,
                        stage_id,
                        field,
                        row.whoscored_player_id,
                        row.whoscored_team_id,
                        player_resolution.dataderby_player_id,
                        team_resolution.dataderby_team_id,
                        row.player_name,
                        row.team_name,
                        row.position,
                        row.apps,
                        row.mins_played,
                        row.goals,
                        row.assists,
                        row.yellow_cards,
                        row.red_cards,
                        row.rating,
                        row.ranking,
                        row.shots_per_game,
                        row.pass_success,
                        row.aerial_won_per_game,
                        raw_sha256,
                        now,
                    )
                )
            self._replace_season_slice(
                table="player_season_summary",
                columns=_PLAYER_SUMMARY_COLUMNS,
                values=values,
                delete_clause=(
                    f"source_system = {sql_literal(SOURCE_SYSTEM_WHOSCORED)} "
                    f"AND snapshot_date = {sql_literal(snapshot_date)} "
                    f"AND stage_id = {sql_literal(stage_id)} "
                    f"AND field = {sql_literal(field)}"
                ),
            )
        return len(values)

    def _replace_season_slice(
        self,
        *,
        table: str,
        columns: tuple[str, ...],
        values: list[tuple[object, ...]],
        delete_clause: str,
    ) -> None:
        """Replace one slice atomically; an explicit empty slice clears stale rows."""
        with self.transaction():
            self._conn.execute(f"DELETE FROM {table} WHERE {delete_clause}")
            if values:
                column_sql = ", ".join(columns)
                self._conn.execute(
                    f"INSERT INTO {table} ({column_sql}) VALUES {_values_sql(values)}"
                )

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
        if table not in {
            "player_match_stats",
            "standings_snapshots",
            "team_season_stats",
            "player_season_stats",
            "player_season_summary",
            "dim_team",
            "dim_player",
            "team_source_key",
            "player_source_key",
        }:
            raise ValueError(f"unknown table: {table}")
        row = self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        assert row is not None
        return int(row[0])

    def close(self) -> None:
        """Close the DuckDB connection."""
        self._conn.close()
