"""Capture standings pages and season feeds into gzipped Bronze + analytics."""

from __future__ import annotations

import gzip
import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, Protocol

from dataderby.analytics import AnalyticsStore
from dataderby.bronze import (
    land_named_gzip_raw,
    read_raw,
    resolve_raw_path,
    validate_nonempty_bytes,
    validate_payload_bytes,
)
from dataderby.ops import OpsStore, SeasonFeedCheckpoint
from dataderby.settings import Settings
from dataderby.whoscored_feeds import (
    parse_player_summary_rows,
    parse_player_xg_rows,
    parse_team_xg_rows,
)
from dataderby.whoscored_parse import parse_live_standings_html


@dataclass(frozen=True)
class StandingsCaptureRequest:
    """Inputs for one rendered standings-table capture."""

    url: str
    stage_id: int
    competition_id: int
    season_id: int
    snapshot_date: date


@dataclass(frozen=True)
class StandingsCaptureResult:
    """Persisted Bronze evidence and row count for one standings capture."""

    raw_path: str
    raw_sha256: str
    standings_rows: int
    table_id: str


@dataclass(frozen=True)
class SeasonFeedRequest:
    """Inputs for one WhoScored season-feed slice capture."""

    stage_id: int
    snapshot_date: date
    feed_kind: Literal["team_xg", "player_xg", "player_summary"]
    field: str
    filter_key: str
    named_state: str
    url: str


@dataclass(frozen=True)
class SeasonFeedCaptureResult:
    """Outcome of one season-feed capture, including Bronze-resume evidence."""

    raw_path: str
    raw_sha256: str
    rows_upserted: int
    resumed_from_bronze: bool


class CaptureFetcher(Protocol):
    """Fetcher surface used by capture helpers for pages and season feeds."""

    def capture_page_html(
        self, url: str, *, dom_selector: str | None = None
    ) -> tuple[int | None, bytes]:
        """Return HTTP status and raw rendered HTML for one page."""
        ...

    def fetch_feed_bytes(self, url: str) -> tuple[int | None, bytes]:
        """Return HTTP status and raw JSON bytes for one season feed."""
        ...


@dataclass(frozen=True)
class _FeedKey:
    """Normalized SQLite checkpoint key for one season-feed slice."""

    snapshot_date: str
    stage_id: int
    feed_kind: str
    field: str
    filter_key: str
    named_state: str


def _utc_stamp(now: datetime) -> str:
    """Render a UTC instant as a sortable filesystem-safe timestamp."""
    return now.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def _safe_segment(value: str) -> str:
    """Map arbitrary text to one safe path segment."""
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
    cleaned = "".join(character if character in allowed else "_" for character in value)
    cleaned = cleaned.strip("_")
    return (cleaned or "value")[:48]


def _standings_relative_path(request: StandingsCaptureRequest, now: datetime) -> Path:
    """Return the immutable gzip Bronze path for one standings HTML page."""
    return (
        Path("bronze")
        / "whoscored"
        / "standings"
        / f"stage_id={request.stage_id}"
        / f"{_utc_stamp(now)}.html.gz"
    )


def _feed_key(request: SeasonFeedRequest) -> _FeedKey:
    """Build the durable checkpoint key for a season-feed request."""
    return _FeedKey(
        snapshot_date=request.snapshot_date.isoformat(),
        stage_id=request.stage_id,
        feed_kind=request.feed_kind,
        field=request.field,
        filter_key=request.filter_key,
        named_state=request.named_state,
    )


def _feed_relative_path(request: SeasonFeedRequest, now: datetime) -> Path:
    """Return the gzip Bronze path for one season-feed slice."""
    key_material = "\x1f".join(
        (
            request.snapshot_date.isoformat(),
            str(request.stage_id),
            request.feed_kind,
            request.field,
            request.filter_key,
            request.named_state,
        )
    )
    key_digest = hashlib.sha256(key_material.encode("utf-8")).hexdigest()[:12]
    safe_key = f"{_utc_stamp(now)}-{_safe_segment(request.field)}-{key_digest}"
    return (
        Path("bronze")
        / "whoscored"
        / "season_feed"
        / f"stage_id={request.stage_id}"
        / request.feed_kind
        / f"snapshot_date={request.snapshot_date.isoformat()}"
        / f"{safe_key}.json.gz"
    )


def _get_checkpoint(ops: OpsStore, key: _FeedKey) -> SeasonFeedCheckpoint | None:
    """Read one checkpoint row for the supplied feed key."""
    return ops.get_season_feed_checkpoint(
        snapshot_date=key.snapshot_date,
        stage_id=key.stage_id,
        feed_kind=key.feed_kind,
        field=key.field,
        filter_key=key.filter_key,
        named_state=key.named_state,
    )


def _start_checkpoint(ops: OpsStore, key: _FeedKey, *, now: datetime) -> SeasonFeedCheckpoint:
    """Create or return the pending checkpoint row for the supplied key."""
    return ops.start_season_feed_checkpoint(
        snapshot_date=key.snapshot_date,
        stage_id=key.stage_id,
        feed_kind=key.feed_kind,
        field=key.field,
        filter_key=key.filter_key,
        named_state=key.named_state,
        now=now,
    )


def _mark_checkpoint_fetched(
    ops: OpsStore,
    key: _FeedKey,
    *,
    raw_path: str,
    raw_sha256: str,
    now: datetime,
) -> SeasonFeedCheckpoint:
    """Persist verified Bronze evidence while moving to ``fetched``."""
    return ops.mark_season_feed_fetched(
        snapshot_date=key.snapshot_date,
        stage_id=key.stage_id,
        feed_kind=key.feed_kind,
        field=key.field,
        filter_key=key.filter_key,
        named_state=key.named_state,
        raw_path=raw_path,
        raw_sha256=raw_sha256,
        now=now,
    )


def _mark_checkpoint_done(
    ops: OpsStore,
    key: _FeedKey,
    *,
    rows_upserted: int,
    now: datetime,
) -> SeasonFeedCheckpoint:
    """Persist the analysis row count while moving to ``done``."""
    return ops.mark_season_feed_done(
        snapshot_date=key.snapshot_date,
        stage_id=key.stage_id,
        feed_kind=key.feed_kind,
        field=key.field,
        filter_key=key.filter_key,
        named_state=key.named_state,
        rows_upserted=rows_upserted,
        now=now,
    )


def _done_result(checkpoint: SeasonFeedCheckpoint) -> SeasonFeedCaptureResult:
    """Reconstruct a cached result from one terminal ``done`` checkpoint."""
    if (
        checkpoint.raw_path is None
        or checkpoint.raw_sha256 is None
        or checkpoint.rows_upserted is None
    ):
        raise RuntimeError("done season feed checkpoint lacks persisted result fields")
    return SeasonFeedCaptureResult(
        raw_path=checkpoint.raw_path,
        raw_sha256=checkpoint.raw_sha256,
        rows_upserted=checkpoint.rows_upserted,
        resumed_from_bronze=True,
    )


def _read_verified_bronze(settings: Settings, *, raw_path: str, raw_sha256: str) -> bytes:
    """Resolve, hash-verify and gunzip one stored Bronze artifact."""
    stored_path = resolve_raw_path(settings.data_dir, raw_path)
    return gzip.decompress(read_raw(stored_path, expected_sha256=raw_sha256))


def _parse_and_upsert_feed(
    *,
    analytics: AnalyticsStore,
    request: SeasonFeedRequest,
    raw: bytes,
    raw_sha256: str,
    now: datetime,
) -> int:
    """Parse verified feed JSON and upsert the rows into the matching table."""
    if request.feed_kind == "team_xg":
        team_rows = parse_team_xg_rows(raw)
        return analytics.upsert_team_season_stats(
            snapshot_date=request.snapshot_date,
            stage_id=request.stage_id,
            field=request.field,
            filter_key=request.filter_key,
            named_state=request.named_state,
            rows=team_rows,
            raw_sha256=raw_sha256,
            now=now,
        )
    if request.feed_kind == "player_xg":
        player_rows = parse_player_xg_rows(raw)
        return analytics.upsert_player_season_stats(
            snapshot_date=request.snapshot_date,
            stage_id=request.stage_id,
            field=request.field,
            filter_key=request.filter_key,
            named_state=request.named_state,
            rows=player_rows,
            raw_sha256=raw_sha256,
            now=now,
        )
    if request.feed_kind == "player_summary":
        summary_rows = parse_player_summary_rows(raw)
        return analytics.upsert_player_season_summary(
            snapshot_date=request.snapshot_date,
            stage_id=request.stage_id,
            field=request.field,
            rows=summary_rows,
            raw_sha256=raw_sha256,
            now=now,
        )
    raise ValueError(f"unsupported season feed kind: {request.feed_kind!r}")


def capture_standings(
    *,
    settings: Settings,
    analytics: AnalyticsStore,
    fetcher: CaptureFetcher,
    request: StandingsCaptureRequest,
    now: datetime,
) -> StandingsCaptureResult:
    """Capture, parse, land and upsert one rendered standings table.

    Args:
        settings: Runtime paths including the local ``data_dir`` root.
        analytics: DuckDB analytics store receiving resolved standings rows.
        fetcher: Browser-backed page capture implementation.
        request: Standings URL, identifiers and snapshot date.
        now: Observation instant recorded with the analytics rows.

    Returns:
        The landed Bronze path/checksum, row count and parsed table id.

    Raises:
        RuntimeError: If the page response status is not HTTP 200.
        ValueError: If the page is empty or fails standings parsing.
    """
    selector = f"#standings-{request.stage_id}-content tr[data-team-id]"
    status, raw = fetcher.capture_page_html(request.url, dom_selector=selector)
    if status != 200:
        raise RuntimeError(f"standings HTTP {status}")
    if not raw.strip():
        raise ValueError("empty standings HTML")
    parsed = parse_live_standings_html(
        raw,
        stage_id=request.stage_id,
        competition_id=request.competition_id,
        season_id=request.season_id,
        snapshot_date=request.snapshot_date,
    )
    relative_path = _standings_relative_path(request, now)
    artifact = land_named_gzip_raw(
        settings.data_dir,
        relative_path,
        raw,
        validator=validate_nonempty_bytes,
    )
    analytics.upsert_standings(parsed.payload, raw_sha256=artifact.sha256, now=now)
    return StandingsCaptureResult(
        raw_path=artifact.relative_path,
        raw_sha256=artifact.sha256,
        standings_rows=parsed.row_count,
        table_id=parsed.table_id,
    )


def capture_season_feed(
    *,
    settings: Settings,
    analytics: AnalyticsStore,
    fetcher: CaptureFetcher,
    request: SeasonFeedRequest,
    now: datetime,
) -> SeasonFeedCaptureResult:
    """Capture one season-feed slice with SQLite checkpoints and Bronze resume.

    The SQLite checkpoint follows ``pending -> fetched -> done``. A ``fetched``
    checkpoint is resumed by reading hash-verified gzip Bronze without calling
    the fetcher again; a ``done`` checkpoint returns its cached result.

    Args:
        settings: Runtime paths including ``data_dir`` and ``ops_db``.
        analytics: DuckDB analytics store receiving parsed season rows.
        fetcher: Feed fetch implementation returning status and raw JSON bytes.
        request: Feed slice key, URL and snapshot date.
        now: Capture instant used in the Bronze path and update timestamps.

    Returns:
        Bronze path/checksum, upserted row count and whether Bronze was resumed.

    Raises:
        RuntimeError: If the feed status is not HTTP 200.
        ValueError: If the response is empty or fails JSON/feed parsing.
        GateError: Propagated unchanged from the fetcher on gate responses.
    """
    key = _feed_key(request)
    ops = OpsStore(settings.ops_db)
    try:
        checkpoint = _get_checkpoint(ops, key)
        if checkpoint is None:
            checkpoint = _start_checkpoint(ops, key, now=now)
        if checkpoint.status == "done":
            return _done_result(checkpoint)

        resumed_from_bronze = checkpoint.status == "fetched"
        if checkpoint.status == "pending":
            status, raw = fetcher.fetch_feed_bytes(request.url)
            if status != 200:
                raise RuntimeError(f"season feed HTTP {status}")
            if not raw.strip():
                raise ValueError("empty season feed payload")
            relative_path = _feed_relative_path(request, now)
            artifact = land_named_gzip_raw(
                settings.data_dir,
                relative_path,
                raw,
                validator=validate_payload_bytes,
            )
            checkpoint = _mark_checkpoint_fetched(
                ops,
                key,
                raw_path=artifact.relative_path,
                raw_sha256=artifact.sha256,
                now=now,
            )
            resumed_from_bronze = False

        if checkpoint.raw_path is None or checkpoint.raw_sha256 is None:
            raise RuntimeError("fetched season feed checkpoint lacks Bronze evidence")
        verified_raw = _read_verified_bronze(
            settings,
            raw_path=checkpoint.raw_path,
            raw_sha256=checkpoint.raw_sha256,
        )
        rows_upserted = _parse_and_upsert_feed(
            analytics=analytics,
            request=request,
            raw=verified_raw,
            raw_sha256=checkpoint.raw_sha256,
            now=now,
        )
        done = _mark_checkpoint_done(
            ops,
            key,
            rows_upserted=rows_upserted,
            now=now,
        )
        result = _done_result(done)
        return SeasonFeedCaptureResult(
            raw_path=result.raw_path,
            raw_sha256=result.raw_sha256,
            rows_upserted=result.rows_upserted,
            resumed_from_bronze=resumed_from_bronze,
        )
    finally:
        ops.close()
