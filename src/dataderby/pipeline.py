"""Local-only, crash-safe WhoScored V1 processing pipeline."""

import gzip
import importlib
import json
import os
import sqlite3
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import BinaryIO, Literal, Protocol

import duckdb
from pydantic import ValidationError

from dataderby.analytics import AnalyticsStore
from dataderby.bronze import (
    land_gzip_raw,
    land_raw,
    read_raw,
    resolve_raw_path,
    validate_payload_bytes,
)
from dataderby.metrics import collect_essential_run_metrics
from dataderby.models import MatchPayload
from dataderby.ops import Job, OpsStore
from dataderby.settings import Settings
from dataderby.timeutil import to_iso, utc_now
from dataderby.whoscored_match import ParsedMatchCentre, parse_live_match_page
from dataderby.whoscored_parse import parse_live_match_html

FetchKind = Literal["valid", "not_finished", "retryable", "failed"]
ExtraPhase = Literal["stoppage", "extra_time", "penalties"]


@dataclass(frozen=True)
class FetchResult:
    """Outcome of one post-match fetch attempt returned by a fetcher."""

    kind: FetchKind
    payload: bytes | None = None
    error_code: str | None = None
    next_check_at: datetime | None = None
    extra_minutes: int | None = None
    phase: ExtraPhase | None = None
    message: str | None = None
    payload_format: Literal["json", "html"] = "json"


class Fetcher(Protocol):
    """Callable that attempts to fetch one claimed match job."""

    def __call__(self, job: Job) -> FetchResult:
        """Return a fetch outcome without mutating the operational store."""


@dataclass(frozen=True)
class ProcessOutcome:
    """What one claimed work item did, for logs and tests."""

    whoscored_match_id: int
    action: str
    status: str
    error_code: str | None = None
    player_rows: int = 0
    standings_rows: int = 0
    raw_path: str | None = None
    message: str | None = None


class WorkerLocked(RuntimeError):
    """Raised when another process already holds the single-writer lock."""


class DirectoryFetcher:
    """Local payload-directory fetcher used for replay and offline verification."""

    def __init__(self, payload_dir: Path) -> None:
        """Read payloads named ``<whoscored_match_id>.json`` from ``payload_dir``."""
        self.payload_dir = payload_dir

    def __call__(self, job: Job) -> FetchResult:
        """Load the match payload from disk or report a retryable miss."""
        path = self.payload_dir / f"{job.whoscored_match_id}.json"
        try:
            payload = path.read_bytes()
        except FileNotFoundError:
            return FetchResult(
                kind="retryable",
                error_code="payload_missing",
                message=str(path),
            )
        stripped = payload.lstrip(b"\xef\xbb\xbf").lstrip()
        if stripped[:1] == b"<":
            return FetchResult(kind="retryable", error_code="gate_page")
        return FetchResult(kind="valid", payload=payload)


def _try_lock(handle: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl = importlib.import_module("fcntl")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl = importlib.import_module("fcntl")
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def worker_lock(path: Path) -> Iterator[None]:
    """Acquire the single-writer OS lock non-blockingly around process work."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        try:
            _try_lock(handle)
        except OSError as exc:
            raise WorkerLocked(f"worker lock held: {path}") from exc
        try:
            yield
        finally:
            with suppress(OSError):
                _unlock(handle)
    finally:
        handle.close()


def parse_payload(raw: bytes, *, expected_match_id: int) -> MatchPayload:
    """Validate canonical match payload bytes and enforce match-level invariants."""
    validate_payload_bytes(raw)
    stripped = raw.lstrip(b"\xef\xbb\xbf").lstrip()
    data = json.loads(stripped.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("payload root must be a JSON object")
    payload = MatchPayload.model_validate(data)
    if payload.whoscored_match_id != expected_match_id:
        raise ValueError(
            f"payload match {payload.whoscored_match_id} != claimed match {expected_match_id}"
        )
    player_ids = [row.whoscored_player_id for row in payload.players]
    if len(player_ids) != len(set(player_ids)):
        raise ValueError("duplicate whoscored_player_id in payload")
    return payload


def _parse_error_code(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "invalid_payload"
    if isinstance(exc, ValueError) and "checksum mismatch" in str(exc):
        return "raw_checksum_mismatch"
    return "parse_error"


def _is_transient_parse_error(exc: Exception) -> bool:
    if isinstance(exc, duckdb.ConstraintException):
        return False
    if isinstance(exc, duckdb.Error):
        return True
    return isinstance(exc, (OSError, sqlite3.OperationalError, TimeoutError))


def _retry_or_fail_parse(
    job: Job,
    *,
    ops: OpsStore,
    settings: Settings,
    now: datetime,
    error_code: str,
    message: str,
) -> ProcessOutcome:
    new_attempts = job.parse_attempts + 1
    if new_attempts >= settings.max_parse_attempts:
        failed = ops.fail_parse(
            job.whoscored_match_id,
            error_code="parse_retries_exhausted",
            now=now,
        )
        return ProcessOutcome(
            whoscored_match_id=job.whoscored_match_id,
            action="parse_failed",
            status=failed.status,
            error_code="parse_retries_exhausted",
            message=message,
        )
    next_check = now + timedelta(
        seconds=settings.parse_retry_backoff_seconds * (2**job.parse_attempts)
    )
    retried = ops.retry_parse(
        job.whoscored_match_id,
        next_check_at=next_check,
        error_code=error_code,
        now=now,
    )
    return ProcessOutcome(
        whoscored_match_id=job.whoscored_match_id,
        action="parse_retried",
        status=retried.status,
        error_code=error_code,
        raw_path=job.raw_path,
        message=message,
    )


def _parse_and_commit(
    job: Job,
    *,
    ops: OpsStore,
    analytics: AnalyticsStore,
    settings: Settings,
    now: datetime,
) -> ProcessOutcome:
    try:
        if job.raw_path is None or job.raw_sha256 is None:
            raise ValueError("fetched job has no raw artifact metadata")
        raw_sha256 = job.raw_sha256
        raw_file = resolve_raw_path(settings.data_dir, job.raw_path)
        raw = read_raw(raw_file, expected_sha256=raw_sha256)
        live_parsed: ParsedMatchCentre | None = None
        parsed_payload: MatchPayload | None = None
        if job.raw_path.endswith(".html.gz") or job.raw_path.endswith(".html"):
            raw_html = gzip.decompress(raw) if job.raw_path.endswith(".html.gz") else raw
            live_parsed = parse_live_match_page(
                raw_html,
                expected_match_id=job.whoscored_match_id,
            )
        else:
            parsed_payload = parse_payload(raw, expected_match_id=job.whoscored_match_id)
    except Exception as exc:
        if _is_transient_parse_error(exc):
            return _retry_or_fail_parse(
                job,
                ops=ops,
                settings=settings,
                now=now,
                error_code="parse_storage_error",
                message=str(exc),
            )
        code = _parse_error_code(exc)
        failed = ops.fail_parse(job.whoscored_match_id, error_code=code, now=now)
        return ProcessOutcome(
            whoscored_match_id=job.whoscored_match_id,
            action="parse_failed",
            status=failed.status,
            error_code=code,
            raw_path=job.raw_path,
            message=str(exc),
        )

    try:
        if live_parsed is not None:
            counts = analytics.upsert_live_match(live_parsed, raw_sha256=raw_sha256, now=now)
        else:
            assert parsed_payload is not None
            counts = analytics.upsert_match(parsed_payload, raw_sha256=raw_sha256, now=now)
    except Exception as exc:
        if _is_transient_parse_error(exc):
            return _retry_or_fail_parse(
                job,
                ops=ops,
                settings=settings,
                now=now,
                error_code="parse_storage_error",
                message=str(exc),
            )
        failed = ops.fail_parse(job.whoscored_match_id, error_code="parse_error", now=now)
        return ProcessOutcome(
            whoscored_match_id=job.whoscored_match_id,
            action="parse_failed",
            status=failed.status,
            error_code="parse_error",
            raw_path=job.raw_path,
            message=str(exc),
        )

    # DuckDB committed. Split boundary: bookkeeping failure must NEVER mark failed.
    try:
        final = ops.mark_parsed(job.whoscored_match_id, now=now)
    except Exception as exc:
        return ProcessOutcome(
            whoscored_match_id=job.whoscored_match_id,
            action="parse_bookkeeping_pending",
            status="fetched",
            error_code="bookkeeping_pending",
            player_rows=counts.player_rows,
            standings_rows=counts.standings_rows,
            raw_path=job.raw_path,
            message=str(exc),
        )

    return ProcessOutcome(
        whoscored_match_id=job.whoscored_match_id,
        action="parsed",
        status=final.status,
        player_rows=counts.player_rows,
        standings_rows=counts.standings_rows,
        raw_path=job.raw_path,
    )


def _retry_or_fail_fetch(
    job: Job,
    *,
    ops: OpsStore,
    settings: Settings,
    now: datetime,
    error_code: str,
    message: str | None,
    requested_next_check: datetime | None = None,
) -> ProcessOutcome:
    if job.fetch_attempts >= settings.max_attempts:
        failed = ops.mark_failed(job.whoscored_match_id, error_code=error_code, now=now)
        return ProcessOutcome(
            whoscored_match_id=job.whoscored_match_id,
            action="failed",
            status=failed.status,
            error_code=error_code,
            message=message,
        )
    next_check = requested_next_check or now + timedelta(
        seconds=settings.backoff_base_seconds * (2 ** (job.fetch_attempts - 1))
    )
    if next_check <= now:
        next_check = now + timedelta(
            seconds=settings.backoff_base_seconds * (2 ** (job.fetch_attempts - 1))
        )
    retried = ops.mark_retry(
        job.whoscored_match_id,
        next_check_at=next_check,
        error_code=error_code,
        now=now,
    )
    return ProcessOutcome(
        whoscored_match_id=job.whoscored_match_id,
        action="retried",
        status=retried.status,
        error_code=error_code,
        message=message,
    )


def _remaining_extra_minutes(result: FetchResult) -> int:
    if result.extra_minutes is not None:
        return max(0, result.extra_minutes)
    if result.phase == "extra_time":
        return 30
    if result.phase == "penalties":
        return 15
    return 0


def process_one(
    ops: OpsStore,
    analytics: AnalyticsStore,
    settings: Settings,
    fetcher: Fetcher,
    *,
    now: datetime | None = None,
) -> ProcessOutcome | None:
    """Claim and process one unit of work, or return None when idle."""
    current = now or utc_now()
    item = ops.claim_next_due(now=current)
    if item is None:
        return None
    job = item.job
    if item.phase == "parse":
        return _parse_and_commit(job, ops=ops, analytics=analytics, settings=settings, now=current)

    try:
        result = fetcher(job)
    except Exception as exc:
        result = FetchResult(
            kind="retryable",
            error_code="fetch_exception",
            message=str(exc),
        )

    if result.kind == "valid":
        if result.payload is None:
            failed = ops.mark_failed(
                job.whoscored_match_id, error_code="empty_payload", now=current
            )
            return ProcessOutcome(
                whoscored_match_id=job.whoscored_match_id,
                action="failed",
                status=failed.status,
                error_code="empty_payload",
            )

        def _strict_validator(raw: bytes) -> None:
            if result.payload_format == "html":
                parse_live_match_html(raw, expected_match_id=job.whoscored_match_id)
            else:
                parse_payload(raw, expected_match_id=job.whoscored_match_id)

        try:
            if result.payload_format == "html":
                artifact = land_gzip_raw(
                    settings.data_dir,
                    job.whoscored_match_id,
                    result.payload,
                    captured_at=current,
                    validator=_strict_validator,
                )
            else:
                artifact = land_raw(
                    settings.data_dir,
                    job.whoscored_match_id,
                    result.payload,
                    captured_at=current,
                    validator=_strict_validator,
                )
        except (ValueError, FileExistsError) as exc:
            code = "invalid_payload" if isinstance(exc, ValueError) else "raw_exists"
            failed = ops.mark_failed(job.whoscored_match_id, error_code=code, now=current)
            return ProcessOutcome(
                whoscored_match_id=job.whoscored_match_id,
                action="failed",
                status=failed.status,
                error_code=code,
                message=str(exc),
            )
        except OSError as exc:
            return _retry_or_fail_fetch(
                job,
                ops=ops,
                settings=settings,
                now=current,
                error_code="storage_error",
                message=str(exc),
            )
        fetched = ops.mark_fetched(
            job.whoscored_match_id,
            raw_path=artifact.relative_path,
            raw_sha256=artifact.sha256,
            now=current,
        )
        return _parse_and_commit(
            fetched, ops=ops, analytics=analytics, settings=settings, now=current
        )

    if result.kind == "not_finished":
        if job.extra_time_checks >= settings.max_extra_time_checks:
            failed = ops.mark_match_timeout(job.whoscored_match_id, now=current)
            return ProcessOutcome(
                whoscored_match_id=job.whoscored_match_id,
                action="failed",
                status=failed.status,
                error_code="match_timeout",
                message=result.message,
            )
        wait_minutes = _remaining_extra_minutes(result) + settings.post_match_buffer_minutes
        if wait_minutes <= 0:
            wait_minutes = max(1, settings.post_match_buffer_minutes)
        next_check = result.next_check_at or current + timedelta(minutes=wait_minutes)
        if next_check <= current:
            next_check = current + timedelta(minutes=wait_minutes)
        rescheduled = ops.reschedule_extra_time(
            job.whoscored_match_id,
            next_check_at=next_check,
            now=current,
        )
        return ProcessOutcome(
            whoscored_match_id=job.whoscored_match_id,
            action="rescheduled",
            status=rescheduled.status,
            error_code="extra_time_wait",
            message=f"next_check_at={to_iso(next_check)}",
        )

    code = result.error_code or ("fetch_failed" if result.kind == "failed" else "retryable")
    if result.kind == "retryable":
        return _retry_or_fail_fetch(
            job,
            ops=ops,
            settings=settings,
            now=current,
            error_code=code,
            message=result.message,
            requested_next_check=result.next_check_at,
        )

    failed = ops.mark_failed(job.whoscored_match_id, error_code=code, now=current)
    return ProcessOutcome(
        whoscored_match_id=job.whoscored_match_id,
        action="failed",
        status=failed.status,
        error_code=code,
        message=result.message,
    )


def new_run_id(now: datetime) -> str:
    """Build a filename-safe unique run id from a UTC timestamp."""
    return f"run-{now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


def run_due(
    ops: OpsStore,
    analytics: AnalyticsStore,
    settings: Settings,
    fetcher: Fetcher,
    *,
    now: datetime | None = None,
    max_jobs: int | None = None,
    run_id: str | None = None,
) -> Sequence[ProcessOutcome]:
    """Acquire the worker lock, process due jobs and persist run metrics."""
    current = now or utc_now()
    resolved_run_id = run_id or new_run_id(current)
    with worker_lock(settings.worker_lock_path):
        try:
            ops.reset_stale_leases(now=current, stale_after_minutes=settings.stale_lease_minutes)
            outcomes: list[ProcessOutcome] = []
            while max_jobs is None or len(outcomes) < max_jobs:
                outcome = process_one(
                    ops,
                    analytics,
                    settings,
                    fetcher,
                    now=current,
                )
                if outcome is None:
                    break
                outcomes.append(outcome)
            return outcomes
        finally:
            metrics = collect_essential_run_metrics(
                ops=ops,
                analytics=analytics,
                now=current,
                stale_lease_minutes=settings.stale_lease_minutes,
                run_id=resolved_run_id,
            )
            metrics_path = settings.run_metrics_path(resolved_run_id)
            metrics_path.parent.mkdir(parents=True, exist_ok=True)
            metrics_path.write_text(
                json.dumps(metrics.to_dict(), indent=2, sort_keys=True, ensure_ascii=False),
                encoding="utf-8",
            )
