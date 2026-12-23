"""SQLite WAL operational state for per-match WhoScored jobs."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, cast

from dataderby.timeutil import from_iso, to_iso, utc_now

_SQL_ROOT = Path(__file__).resolve().parents[2] / "sql"
_DEFAULT_SCHEMA = _SQL_ROOT / "001_sqlite_ops.sql"
_DEFAULT_POST_MATCH_OFFSET_MINUTES = 110

Phase = Literal["fetch", "parse"]
SeasonFeedStatus = Literal["pending", "fetched", "done"]


@dataclass(frozen=True)
class Job:
    """One row of the ``scrape_jobs`` state machine."""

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
    """A claimed unit of work: fetch a pending match or parse a fetched one."""

    job: Job
    phase: Phase


@dataclass(frozen=True)
class JobEvent:
    """One immutable transition record from ``scrape_job_events``."""

    event_id: int
    whoscored_match_id: int
    old_status: str | None
    new_status: str
    attempt: int
    error_code: str | None
    created_at: str


@dataclass(frozen=True)
class SeasonFeedCheckpoint:
    """One durable Bronze/parse checkpoint for a season-feed slice."""

    snapshot_date: str
    stage_id: int
    feed_kind: str
    field: str
    filter_key: str
    named_state: str
    status: SeasonFeedStatus
    raw_path: str | None
    raw_sha256: str | None
    rows_upserted: int | None
    created_at: str
    updated_at: str


def _row_to_season_feed_checkpoint(row: sqlite3.Row) -> SeasonFeedCheckpoint:
    status = str(row["status"])
    if status not in {"pending", "fetched", "done"}:
        raise ValueError(f"invalid season feed checkpoint status: {status!r}")
    return SeasonFeedCheckpoint(
        snapshot_date=str(row["snapshot_date"]),
        stage_id=int(row["stage_id"]),
        feed_kind=str(row["feed_kind"]),
        field=str(row["field"]),
        filter_key=str(row["filter_key"]),
        named_state=str(row["named_state"]),
        status=cast(SeasonFeedStatus, status),
        raw_path=row["raw_path"],
        raw_sha256=row["raw_sha256"],
        rows_upserted=(int(row["rows_upserted"]) if row["rows_upserted"] is not None else None),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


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


class OpsStore:
    """Owns the SQLite WAL operational database and its atomic transitions."""

    def __init__(
        self,
        path: Path,
        schema_path: Path | None = None,
        *,
        post_match_offset_minutes: int = _DEFAULT_POST_MATCH_OFFSET_MINUTES,
    ) -> None:
        """Open the database and apply the idempotent operational schema.

        Args:
            path: SQLite database file path.
            schema_path: Optional override for the DDL file.
            post_match_offset_minutes: Wall-clock offset from kickoff to the
                first post-match scrape (default 90' + 15' HT + 5' buffer).
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.post_match_offset_minutes = post_match_offset_minutes
        self._conn = sqlite3.connect(path, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA synchronous = FULL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        schema = schema_path or _DEFAULT_SCHEMA
        existing = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'scrape_jobs'"
        ).fetchone()
        if existing is not None:
            columns = {
                str(row[1])
                for row in self._conn.execute("PRAGMA table_info(scrape_jobs)").fetchall()
            }
            if "attempts" in columns and "fetch_attempts" not in columns:
                self._conn.close()
                raise RuntimeError(
                    "legacy v0.1 ops database schema detected; back up and rebuild "
                    f"{path} before running Phase 0"
                )
        self._conn.executescript(schema.read_text(encoding="utf-8"))
        self._conn.execute("PRAGMA journal_mode = WAL")

    @contextmanager
    def _immediate(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except Exception:
            with suppress(Exception):
                self._conn.execute("ROLLBACK")
            raise
        try:
            self._conn.execute("COMMIT")
        except Exception:
            with suppress(Exception):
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
        kickoff_time: str,
        *,
        whoscored_competition_id: int | None = None,
        whoscored_season_id: int | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Insert a pending match once; schedule first scrape after full-time window."""
        kickoff = from_iso(kickoff_time)
        normalized_kickoff = to_iso(kickoff)
        first_check = to_iso(kickoff + timedelta(minutes=self.post_match_offset_minutes))
        stamp = to_iso(now or utc_now())
        with self._immediate() as conn:
            cursor = conn.execute(
                """
                INSERT INTO scrape_jobs (
                    whoscored_match_id,
                    whoscored_competition_id,
                    whoscored_season_id,
                    kickoff_time,
                    status,
                    fetch_attempts,
                    parse_attempts,
                    extra_time_checks,
                    next_check_at,
                    updated_at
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
                self._event(
                    conn,
                    whoscored_match_id,
                    None,
                    "pending",
                    0,
                    None,
                    stamp,
                )
        return inserted

    def reset_stale_leases(
        self,
        *,
        now: datetime | None = None,
        stale_after_minutes: int = 10,
    ) -> int:
        """Return expired ``in_progress`` leases to ``pending`` and log each move."""
        current = now or utc_now()
        now_iso = to_iso(current)
        cutoff = to_iso(current - timedelta(minutes=stale_after_minutes))
        with self._immediate() as conn:
            rows = conn.execute(
                """
                SELECT * FROM scrape_jobs
                WHERE status = 'in_progress'
                  AND started_at IS NOT NULL
                  AND started_at < ?
                ORDER BY whoscored_match_id
                """,
                (cutoff,),
            ).fetchall()
            for row in rows:
                job = _row_to_job(row)
                conn.execute(
                    """
                    UPDATE scrape_jobs
                    SET status = 'pending',
                        started_at = NULL,
                        next_check_at = ?,
                        updated_at = ?
                    WHERE whoscored_match_id = ?
                    """,
                    (now_iso, now_iso, job.whoscored_match_id),
                )
                self._event(
                    conn,
                    job.whoscored_match_id,
                    "in_progress",
                    "pending",
                    job.fetch_attempts,
                    "stale_lease",
                    now_iso,
                )
        return len(rows)

    def claim_next_due(self, *, now: datetime | None = None) -> WorkItem | None:
        """Claim one fetched parse or one due pending fetch, atomically."""
        now_iso = to_iso(now or utc_now())
        with self._immediate() as conn:
            fetched = conn.execute(
                """
                SELECT * FROM scrape_jobs
                WHERE status = 'fetched'
                  AND (next_check_at IS NULL OR next_check_at <= ?)
                ORDER BY kickoff_time, whoscored_match_id
                LIMIT 1
                """,
                (now_iso,),
            ).fetchone()
            if fetched is not None:
                return WorkItem(job=_row_to_job(fetched), phase="parse")

            pending = conn.execute(
                """
                SELECT * FROM scrape_jobs
                WHERE status = 'pending'
                  AND (next_check_at IS NULL OR next_check_at <= ?)
                ORDER BY kickoff_time, whoscored_match_id
                LIMIT 1
                """,
                (now_iso,),
            ).fetchone()
            if pending is None:
                return None

            job = _row_to_job(pending)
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
        now: datetime | None = None,
    ) -> Job:
        """Record a verified raw landing while moving ``in_progress`` to ``fetched``."""
        now_iso = to_iso(now or utc_now())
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

    def mark_parsed(
        self,
        whoscored_match_id: int,
        *,
        now: datetime | None = None,
    ) -> Job:
        """Move a ``fetched`` job to ``parsed`` after the DuckDB commit."""
        now_iso = to_iso(now or utc_now())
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

    def retry_parse(
        self,
        whoscored_match_id: int,
        *,
        next_check_at: datetime,
        error_code: str,
        now: datetime | None = None,
    ) -> Job:
        """Keep a ``fetched`` job for a backoff parse retry and count the attempt."""
        now_iso = to_iso(now or utc_now())
        with self._immediate() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (whoscored_match_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown match {whoscored_match_id}")
            job = _row_to_job(row)
            if job.status != "fetched":
                raise ValueError(f"cannot retry parse from status {job.status!r}")
            new_attempts = job.parse_attempts + 1
            conn.execute(
                """
                UPDATE scrape_jobs
                SET parse_attempts = ?,
                    next_check_at = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE whoscored_match_id = ?
                """,
                (
                    new_attempts,
                    to_iso(next_check_at),
                    error_code,
                    now_iso,
                    whoscored_match_id,
                ),
            )
            self._event(
                conn,
                whoscored_match_id,
                "fetched",
                "fetched",
                new_attempts,
                error_code,
                now_iso,
            )
        return self.get_job(whoscored_match_id)

    def fail_parse(
        self,
        whoscored_match_id: int,
        *,
        error_code: str,
        now: datetime | None = None,
    ) -> Job:
        """Move a ``fetched`` job to terminal ``failed`` and count the parse attempt."""
        now_iso = to_iso(now or utc_now())
        with self._immediate() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (whoscored_match_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown match {whoscored_match_id}")
            job = _row_to_job(row)
            if job.status != "fetched":
                raise ValueError(f"cannot fail parse from status {job.status!r}")
            new_attempts = job.parse_attempts + 1
            conn.execute(
                """
                UPDATE scrape_jobs
                SET status = 'failed',
                    parse_attempts = ?,
                    started_at = NULL,
                    next_check_at = NULL,
                    last_error = ?,
                    updated_at = ?
                WHERE whoscored_match_id = ?
                """,
                (new_attempts, error_code, now_iso, whoscored_match_id),
            )
            self._event(
                conn,
                whoscored_match_id,
                "fetched",
                "failed",
                new_attempts,
                error_code,
                now_iso,
            )
        return self.get_job(whoscored_match_id)

    def reschedule_extra_time(
        self,
        whoscored_match_id: int,
        *,
        next_check_at: datetime,
        now: datetime | None = None,
        error_code: str = "extra_time_wait",
    ) -> Job:
        """Schedule the next post-match scrape after an unfinished page response."""
        now_iso = to_iso(now or utc_now())
        with self._immediate() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (whoscored_match_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown match {whoscored_match_id}")
            job = _row_to_job(row)
            if job.status != "in_progress":
                raise ValueError(f"cannot reschedule from status {job.status!r}")
            rolled_back = max(job.fetch_attempts - 1, 0)
            checks = job.extra_time_checks + 1
            conn.execute(
                """
                UPDATE scrape_jobs
                SET status = 'pending',
                    fetch_attempts = ?,
                    extra_time_checks = ?,
                    started_at = NULL,
                    next_check_at = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE whoscored_match_id = ?
                """,
                (
                    rolled_back,
                    checks,
                    to_iso(next_check_at),
                    error_code,
                    now_iso,
                    whoscored_match_id,
                ),
            )
            self._event(
                conn,
                whoscored_match_id,
                "in_progress",
                "pending",
                rolled_back,
                error_code,
                now_iso,
            )
        return self.get_job(whoscored_match_id)

    def mark_match_timeout(
        self,
        whoscored_match_id: int,
        *,
        now: datetime | None = None,
        error_code: str = "match_timeout",
    ) -> Job:
        """Fail a match that stayed unfinished beyond the extra-time check cap."""
        now_iso = to_iso(now or utc_now())
        with self._immediate() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (whoscored_match_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown match {whoscored_match_id}")
            job = _row_to_job(row)
            if job.status != "in_progress":
                raise ValueError(f"cannot time out from status {job.status!r}")
            rolled_back = max(job.fetch_attempts - 1, 0)
            conn.execute(
                """
                UPDATE scrape_jobs
                SET status = 'failed',
                    fetch_attempts = ?,
                    started_at = NULL,
                    next_check_at = NULL,
                    last_error = ?,
                    updated_at = ?
                WHERE whoscored_match_id = ?
                """,
                (rolled_back, error_code, now_iso, whoscored_match_id),
            )
            self._event(
                conn,
                whoscored_match_id,
                "in_progress",
                "failed",
                rolled_back,
                error_code,
                now_iso,
            )
        return self.get_job(whoscored_match_id)

    def mark_retry(
        self,
        whoscored_match_id: int,
        *,
        next_check_at: datetime,
        error_code: str,
        now: datetime | None = None,
    ) -> Job:
        """Return a retryable fetch failure to ``pending`` with a backoff timestamp."""
        now_iso = to_iso(now or utc_now())
        with self._immediate() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (whoscored_match_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown match {whoscored_match_id}")
            job = _row_to_job(row)
            if job.status != "in_progress":
                raise ValueError(f"cannot retry from status {job.status!r}")
            conn.execute(
                """
                UPDATE scrape_jobs
                SET status = 'pending',
                    started_at = NULL,
                    next_check_at = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE whoscored_match_id = ?
                """,
                (to_iso(next_check_at), error_code, now_iso, whoscored_match_id),
            )
            self._event(
                conn,
                whoscored_match_id,
                "in_progress",
                "pending",
                job.fetch_attempts,
                error_code,
                now_iso,
            )
        return self.get_job(whoscored_match_id)

    def mark_failed(
        self,
        whoscored_match_id: int,
        *,
        error_code: str,
        now: datetime | None = None,
    ) -> Job:
        """Move an in-flight job to terminal ``failed`` and log the reason."""
        now_iso = to_iso(now or utc_now())
        with self._immediate() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (whoscored_match_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown match {whoscored_match_id}")
            job = _row_to_job(row)
            if job.status == "failed":
                raise ValueError("job is already failed")
            if job.status == "parsed":
                raise ValueError("cannot fail an already parsed job")
            if job.status not in {"in_progress", "fetched"}:
                raise ValueError(f"cannot fail from status {job.status!r}")
            attempt = job.parse_attempts if job.status == "fetched" else job.fetch_attempts
            conn.execute(
                """
                UPDATE scrape_jobs
                SET status = 'failed',
                    started_at = NULL,
                    next_check_at = NULL,
                    last_error = ?,
                    updated_at = ?
                WHERE whoscored_match_id = ?
                """,
                (error_code, now_iso, whoscored_match_id),
            )
            self._event(
                conn,
                whoscored_match_id,
                job.status,
                "failed",
                attempt,
                error_code,
                now_iso,
            )
        return self.get_job(whoscored_match_id)

    def _requeue_row(
        self,
        conn: sqlite3.Connection,
        job: Job,
        now_iso: str,
    ) -> None:
        conn.execute(
            """
            UPDATE scrape_jobs
            SET status = 'pending',
                fetch_attempts = 0,
                parse_attempts = 0,
                extra_time_checks = 0,
                started_at = NULL,
                next_check_at = NULL,
                raw_path = NULL,
                raw_sha256 = NULL,
                fetched_at = NULL,
                parsed_at = NULL,
                last_error = NULL,
                updated_at = ?
            WHERE whoscored_match_id = ?
            """,
            (now_iso, job.whoscored_match_id),
        )
        self._event(
            conn,
            job.whoscored_match_id,
            "failed",
            "pending",
            0,
            "manual_requeue",
            now_iso,
        )

    def requeue(
        self,
        whoscored_match_id: int,
        *,
        now: datetime | None = None,
    ) -> Job:
        """Move one terminal ``failed`` job back to ``pending`` with an event."""
        now_iso = to_iso(now or utc_now())
        with self._immediate() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
                (whoscored_match_id,),
            ).fetchone()
            if row is None:
                raise KeyError(whoscored_match_id)
            job = _row_to_job(row)
            if job.status != "failed":
                raise ValueError(f"cannot requeue job in status {job.status!r}")
            self._requeue_row(conn, job, now_iso)
        return self.get_job(whoscored_match_id)

    def requeue_all_failed(
        self,
        *,
        now: datetime | None = None,
    ) -> list[Job]:
        """Requeue every terminal failed job in one transaction."""
        now_iso = to_iso(now or utc_now())
        with self._immediate() as conn:
            rows = conn.execute(
                """
                SELECT * FROM scrape_jobs
                WHERE status = 'failed'
                ORDER BY kickoff_time, whoscored_match_id
                """
            ).fetchall()
            match_ids = [_row_to_job(row).whoscored_match_id for row in rows]
            for row in rows:
                self._requeue_row(conn, _row_to_job(row), now_iso)
        return [self.get_job(match_id) for match_id in match_ids]

    def get_job(self, whoscored_match_id: int) -> Job:
        """Return one job or raise ``KeyError`` if it is unknown."""
        row = self._conn.execute(
            "SELECT * FROM scrape_jobs WHERE whoscored_match_id = ?",
            (whoscored_match_id,),
        ).fetchone()
        if row is None:
            raise KeyError(whoscored_match_id)
        return _row_to_job(row)

    def list_jobs(self) -> list[Job]:
        """Return all jobs ordered by kickoff time and source match id."""
        rows = self._conn.execute(
            "SELECT * FROM scrape_jobs ORDER BY kickoff_time, whoscored_match_id"
        ).fetchall()
        return [_row_to_job(row) for row in rows]

    def list_failed_jobs(self) -> list[Job]:
        """Return terminal failed jobs ordered by match id."""
        rows = self._conn.execute(
            "SELECT * FROM scrape_jobs WHERE status = 'failed' ORDER BY whoscored_match_id"
        ).fetchall()
        return [_row_to_job(row) for row in rows]

    def list_events(self, whoscored_match_id: int | None = None) -> list[JobEvent]:
        """Return transition events, optionally filtered to one match."""
        if whoscored_match_id is None:
            rows = self._conn.execute(
                "SELECT * FROM scrape_job_events ORDER BY event_id"
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM scrape_job_events
                WHERE whoscored_match_id = ?
                ORDER BY event_id
                """,
                (whoscored_match_id,),
            ).fetchall()
        return [
            JobEvent(
                event_id=int(row["event_id"]),
                whoscored_match_id=int(row["whoscored_match_id"]),
                old_status=row["old_status"],
                new_status=str(row["new_status"]),
                attempt=int(row["attempt"]),
                error_code=row["error_code"],
                created_at=str(row["created_at"]),
            )
            for row in rows
        ]

    def counts(self) -> dict[str, int]:
        """Return the number of jobs in each status."""
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS n FROM scrape_jobs GROUP BY status"
        ).fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}

    def get_season_feed_checkpoint(
        self,
        *,
        snapshot_date: str,
        stage_id: int,
        feed_kind: str,
        field: str,
        filter_key: str,
        named_state: str,
    ) -> SeasonFeedCheckpoint | None:
        """Return one season-feed checkpoint keyed by its snapshot slice."""
        row = self._conn.execute(
            """
            SELECT * FROM season_feed_checkpoints
            WHERE snapshot_date = ?
              AND stage_id = ?
              AND feed_kind = ?
              AND field = ?
              AND filter_key = ?
              AND named_state = ?
            """,
            (snapshot_date, stage_id, feed_kind, field, filter_key, named_state),
        ).fetchone()
        return None if row is None else _row_to_season_feed_checkpoint(row)

    def start_season_feed_checkpoint(
        self,
        *,
        snapshot_date: str,
        stage_id: int,
        feed_kind: str,
        field: str,
        filter_key: str,
        named_state: str,
        now: datetime,
    ) -> SeasonFeedCheckpoint:
        """Insert a pending checkpoint once and return the current row."""
        stamp = to_iso(now)
        with self._immediate() as conn:
            conn.execute(
                """
                INSERT INTO season_feed_checkpoints (
                    snapshot_date,
                    stage_id,
                    feed_kind,
                    field,
                    filter_key,
                    named_state,
                    status,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT (
                    snapshot_date,
                    stage_id,
                    feed_kind,
                    field,
                    filter_key,
                    named_state
                ) DO NOTHING
                """,
                (
                    snapshot_date,
                    stage_id,
                    feed_kind,
                    field,
                    filter_key,
                    named_state,
                    stamp,
                    stamp,
                ),
            )
            row = conn.execute(
                """
                SELECT * FROM season_feed_checkpoints
                WHERE snapshot_date = ?
                  AND stage_id = ?
                  AND feed_kind = ?
                  AND field = ?
                  AND filter_key = ?
                  AND named_state = ?
                """,
                (snapshot_date, stage_id, feed_kind, field, filter_key, named_state),
            ).fetchone()
        if row is None:
            raise RuntimeError("failed to create season feed checkpoint")
        return _row_to_season_feed_checkpoint(row)

    def mark_season_feed_fetched(
        self,
        *,
        snapshot_date: str,
        stage_id: int,
        feed_kind: str,
        field: str,
        filter_key: str,
        named_state: str,
        raw_path: str,
        raw_sha256: str,
        now: datetime,
    ) -> SeasonFeedCheckpoint:
        """Record verified Bronze evidence and move ``pending`` to ``fetched``."""
        stamp = to_iso(now)
        with self._immediate() as conn:
            row = conn.execute(
                """
                SELECT * FROM season_feed_checkpoints
                WHERE snapshot_date = ?
                  AND stage_id = ?
                  AND feed_kind = ?
                  AND field = ?
                  AND filter_key = ?
                  AND named_state = ?
                """,
                (snapshot_date, stage_id, feed_kind, field, filter_key, named_state),
            ).fetchone()
            if row is None:
                raise ValueError("unknown season feed checkpoint")
            checkpoint = _row_to_season_feed_checkpoint(row)
            if checkpoint.status != "pending":
                raise ValueError(
                    f"cannot mark season feed fetched from status {checkpoint.status!r}"
                )
            conn.execute(
                """
                UPDATE season_feed_checkpoints
                SET status = 'fetched',
                    raw_path = ?,
                    raw_sha256 = ?,
                    updated_at = ?
                WHERE snapshot_date = ?
                  AND stage_id = ?
                  AND feed_kind = ?
                  AND field = ?
                  AND filter_key = ?
                  AND named_state = ?
                """,
                (
                    raw_path,
                    raw_sha256,
                    stamp,
                    snapshot_date,
                    stage_id,
                    feed_kind,
                    field,
                    filter_key,
                    named_state,
                ),
            )
            updated = conn.execute(
                """
                SELECT * FROM season_feed_checkpoints
                WHERE snapshot_date = ?
                  AND stage_id = ?
                  AND feed_kind = ?
                  AND field = ?
                  AND filter_key = ?
                  AND named_state = ?
                """,
                (snapshot_date, stage_id, feed_kind, field, filter_key, named_state),
            ).fetchone()
        if updated is None:
            raise RuntimeError("failed to update season feed checkpoint")
        return _row_to_season_feed_checkpoint(updated)

    def mark_season_feed_done(
        self,
        *,
        snapshot_date: str,
        stage_id: int,
        feed_kind: str,
        field: str,
        filter_key: str,
        named_state: str,
        rows_upserted: int,
        now: datetime,
    ) -> SeasonFeedCheckpoint:
        """Record the parsed row count and move ``fetched`` to ``done``."""
        stamp = to_iso(now)
        with self._immediate() as conn:
            row = conn.execute(
                """
                SELECT * FROM season_feed_checkpoints
                WHERE snapshot_date = ?
                  AND stage_id = ?
                  AND feed_kind = ?
                  AND field = ?
                  AND filter_key = ?
                  AND named_state = ?
                """,
                (snapshot_date, stage_id, feed_kind, field, filter_key, named_state),
            ).fetchone()
            if row is None:
                raise ValueError("unknown season feed checkpoint")
            checkpoint = _row_to_season_feed_checkpoint(row)
            if checkpoint.status != "fetched":
                raise ValueError(f"cannot mark season feed done from status {checkpoint.status!r}")
            conn.execute(
                """
                UPDATE season_feed_checkpoints
                SET status = 'done',
                    rows_upserted = ?,
                    updated_at = ?
                WHERE snapshot_date = ?
                  AND stage_id = ?
                  AND feed_kind = ?
                  AND field = ?
                  AND filter_key = ?
                  AND named_state = ?
                """,
                (
                    rows_upserted,
                    stamp,
                    snapshot_date,
                    stage_id,
                    feed_kind,
                    field,
                    filter_key,
                    named_state,
                ),
            )
            updated = conn.execute(
                """
                SELECT * FROM season_feed_checkpoints
                WHERE snapshot_date = ?
                  AND stage_id = ?
                  AND feed_kind = ?
                  AND field = ?
                  AND filter_key = ?
                  AND named_state = ?
                """,
                (snapshot_date, stage_id, feed_kind, field, filter_key, named_state),
            ).fetchone()
        if updated is None:
            raise RuntimeError("failed to update season feed checkpoint")
        return _row_to_season_feed_checkpoint(updated)

    def close(self) -> None:
        """Close the SQLite connection."""
        self._conn.close()
