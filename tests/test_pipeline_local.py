"""Local pipeline crash-safety, failure-classification, and scheduling tests."""

import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from dataderby.analytics import AnalyticsStore
from dataderby.bronze import land_raw, resolve_raw_path
from dataderby.ops import OpsStore
from dataderby.pipeline import (
    DirectoryFetcher,
    FetchResult,
    WorkerLocked,
    parse_payload,
    process_one,
    run_due,
    worker_lock,
)
from dataderby.settings import Settings

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def _payload_dict(match_id: int = 142) -> dict[str, object]:
    return {
        "schema_version": 1,
        "whoscored_match_id": match_id,
        "players": [
            {
                "whoscored_player_id": 7,
                "whoscored_team_id": 10,
                "player_name": "O'Neil",
                "shots": 3,
                "xg": 0.42,
                "xa": 0.18,
            }
        ],
    }


def _payload_bytes(match_id: int = 142) -> bytes:
    return json.dumps(_payload_dict(match_id)).encode("utf-8")


@pytest.fixture
def stores(tmp_path: Path) -> Iterator[tuple[Settings, OpsStore, AnalyticsStore]]:
    settings = Settings(data_dir=tmp_path / "data")
    ops = OpsStore(
        settings.ops_db,
        post_match_offset_minutes=settings.initial_post_match_offset_minutes,
    )
    analytics = AnalyticsStore(settings.analytics_db)
    yield settings, ops, analytics
    analytics.close()
    ops.close()


def test_valid_payload_lands_parses_and_records_events(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    outcome = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="valid", payload=_payload_bytes()),
        now=NOW,
    )
    assert outcome is not None
    assert outcome.action == "parsed"
    assert outcome.status == "parsed"
    assert outcome.player_rows == 1 and outcome.standings_rows == 0
    job = ops.get_job(142)
    assert job.status == "parsed"
    assert job.raw_path is not None and not Path(job.raw_path).is_absolute()
    assert resolve_raw_path(settings.data_dir, job.raw_path).exists()
    assert job.raw_sha256 is not None
    assert analytics.row_count("player_match_stats") == 1
    assert analytics.row_count("standings_snapshots") == 0
    sequence = [(event.old_status, event.new_status) for event in ops.list_events(142)]
    assert sequence == [
        (None, "pending"),
        ("pending", "in_progress"),
        ("in_progress", "fetched"),
        ("fetched", "parsed"),
    ]


def test_crash_after_fetched_resumes_parse_without_refetching(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    artifact = land_raw(settings.data_dir, 142, _payload_bytes(), captured_at=NOW)
    ops.mark_fetched(
        142,
        raw_path=artifact.relative_path,
        raw_sha256=artifact.sha256,
        now=NOW,
    )

    def must_not_fetch(job: object) -> FetchResult:
        raise AssertionError("fetched work must be parsed, not refetched")

    outcome = process_one(
        ops,
        analytics,
        settings,
        must_not_fetch,
        now=NOW + timedelta(seconds=1),
    )
    assert outcome is not None and outcome.action == "parsed"
    assert ops.get_job(142).fetch_attempts == 1
    assert analytics.row_count("player_match_stats") == 1


def test_crash_after_duckdb_commit_reupserts_idempotently(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    artifact = land_raw(settings.data_dir, 142, _payload_bytes(), captured_at=NOW)
    ops.mark_fetched(
        142,
        raw_path=artifact.relative_path,
        raw_sha256=artifact.sha256,
        now=NOW,
    )
    parsed = parse_payload(_payload_bytes(), expected_match_id=142)
    analytics.upsert_match(parsed, raw_sha256=artifact.sha256, now=NOW)

    outcome = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="failed", error_code="should_not_fetch"),
        now=NOW,
    )
    assert outcome is not None and outcome.action == "parsed"
    assert analytics.row_count("player_match_stats") == 1


def test_post_commit_mark_parsed_failure_keeps_fetched_and_recovers(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    artifact = land_raw(settings.data_dir, 142, _payload_bytes(), captured_at=NOW)
    ops.mark_fetched(
        142,
        raw_path=artifact.relative_path,
        raw_sha256=artifact.sha256,
        now=NOW,
    )
    original = ops.mark_parsed
    calls = {"n": 0}

    def flaky_mark_parsed(match_id: int, *, now: datetime | None = None) -> object:
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return original(match_id, now=now)

    monkeypatch.setattr(ops, "mark_parsed", flaky_mark_parsed)
    first = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="failed", error_code="should_not_fetch"),
        now=NOW,
    )
    assert first is not None
    assert first.action == "parse_bookkeeping_pending"
    assert first.status == "fetched"
    assert ops.get_job(142).status == "fetched"
    assert ops.get_job(142).last_error is None
    assert analytics.row_count("player_match_stats") == 1
    assert all(event.new_status != "failed" for event in ops.list_events(142))

    second = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="failed", error_code="should_not_fetch"),
        now=NOW + timedelta(seconds=1),
    )
    assert second is not None and second.action == "parsed"
    assert ops.get_job(142).status == "parsed"
    assert analytics.row_count("player_match_stats") == 1
    assert calls["n"] == 2


def test_transient_parse_storage_error_retries_and_succeeds(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    artifact = land_raw(settings.data_dir, 142, _payload_bytes(), captured_at=NOW)
    ops.mark_fetched(
        142,
        raw_path=artifact.relative_path,
        raw_sha256=artifact.sha256,
        now=NOW,
    )
    original_upsert = analytics.upsert_match
    calls = {"n": 0}

    def flaky_upsert(*args: object, **kwargs: object) -> object:
        calls["n"] += 1
        if calls["n"] == 1:
            raise duckdb.IOException("simulated DuckDB lock")
        return original_upsert(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(analytics, "upsert_match", flaky_upsert)
    first = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="failed", error_code="should_not_fetch"),
        now=NOW,
    )
    assert first is not None and first.action == "parse_retried"
    job = ops.get_job(142)
    assert job.status == "fetched"
    assert job.parse_attempts == 1
    assert job.next_check_at == "2026-12-22T12:01:00Z"
    assert (
        process_one(
            ops,
            analytics,
            settings,
            lambda job: FetchResult(kind="failed", error_code="should_not_fetch"),
            now=NOW,
        )
        is None
    )

    second = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="failed", error_code="should_not_fetch"),
        now=NOW + timedelta(minutes=1),
    )
    assert second is not None and second.action == "parsed"
    assert ops.get_job(142).status == "parsed"
    assert ops.get_job(142).parse_attempts == 1
    assert analytics.row_count("player_match_stats") == 1


def test_transient_parse_error_exhausts_budget(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    artifact = land_raw(settings.data_dir, 142, _payload_bytes(), captured_at=NOW)
    ops.mark_fetched(
        142,
        raw_path=artifact.relative_path,
        raw_sha256=artifact.sha256,
        now=NOW,
    )

    def always_fail(*args: object, **kwargs: object) -> object:
        raise duckdb.IOException("still locked")

    monkeypatch.setattr(analytics, "upsert_match", always_fail)
    for current in (NOW, NOW + timedelta(minutes=1), NOW + timedelta(minutes=3)):
        outcome = process_one(
            ops,
            analytics,
            settings,
            lambda job: FetchResult(kind="failed", error_code="should_not_fetch"),
            now=current,
        )
        assert outcome is not None
    job = ops.get_job(142)
    assert job.status == "failed"
    assert job.parse_attempts == 3
    assert job.last_error == "parse_retries_exhausted"
    assert analytics.row_count("player_match_stats") == 0


def test_extra_time_reschedule_schedules_next_scrape_and_parses_on_full_time(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    first = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="not_finished", extra_minutes=4),
        now=NOW,
    )
    assert first is not None
    assert first.action == "rescheduled"
    assert first.status == "pending"
    job = ops.get_job(142)
    assert job.fetch_attempts == 0
    assert job.extra_time_checks == 1
    assert job.next_check_at == "2026-12-22T12:09:00Z"  # now + 4' extra + 5' buffer
    assert ops.list_events(142)[-1].error_code == "extra_time_wait"
    assert (
        process_one(
            ops,
            analytics,
            settings,
            lambda job: FetchResult(kind="valid", payload=_payload_bytes()),
            now=NOW,
        )
        is None
    )

    second = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="valid", payload=_payload_bytes()),
        now=NOW + timedelta(minutes=9),
    )
    assert second is not None and second.action == "parsed"
    assert ops.get_job(142).status == "parsed"
    assert ops.get_job(142).fetch_attempts == 1
    assert ops.get_job(142).extra_time_checks == 1


def test_extra_time_phase_uses_remaining_phase_minutes(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    outcome = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="not_finished", phase="extra_time"),
        now=NOW,
    )
    assert outcome is not None and outcome.action == "rescheduled"
    assert ops.get_job(142).next_check_at == "2026-12-22T12:35:00Z"  # 30' + 5' buffer


def test_extra_time_checks_cap_marks_match_timeout(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    fetcher = lambda job: FetchResult(kind="not_finished", extra_minutes=1)  # noqa: E731
    for offset in (0, 6, 12):
        outcome = process_one(
            ops,
            analytics,
            settings,
            fetcher,
            now=NOW + timedelta(minutes=offset),
        )
        assert outcome is not None and outcome.action == "rescheduled"
    assert ops.get_job(142).extra_time_checks == 3
    assert ops.get_job(142).fetch_attempts == 0
    final = process_one(
        ops,
        analytics,
        settings,
        fetcher,
        now=NOW + timedelta(minutes=18),
    )
    assert final is not None
    assert final.action == "failed"
    assert final.error_code == "match_timeout"
    job = ops.get_job(142)
    assert job.status == "failed"
    assert job.extra_time_checks == 3
    assert job.fetch_attempts == 0
    assert job.last_error == "match_timeout"


def test_invalid_payload_is_rejected_before_landing(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    bad = _payload_dict()
    bad["unknown_drift"] = True
    outcome = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="valid", payload=json.dumps(bad).encode("utf-8")),
        now=NOW,
    )
    assert outcome is not None
    assert outcome.action == "failed"
    assert outcome.error_code == "invalid_payload"
    assert ops.get_job(142).status == "failed"
    assert not settings.bronze_dir.exists()


def test_parse_checksum_failure_keeps_raw_evidence(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    artifact = land_raw(settings.data_dir, 142, _payload_bytes(), captured_at=NOW)
    ops.mark_fetched(
        142,
        raw_path=artifact.relative_path,
        raw_sha256=artifact.sha256,
        now=NOW,
    )
    artifact.path.write_bytes(_payload_bytes(999))
    outcome = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="failed", error_code="should_not_fetch"),
        now=NOW,
    )
    assert outcome is not None
    assert outcome.action == "parse_failed"
    assert outcome.error_code == "raw_checksum_mismatch"
    assert ops.get_job(142).status == "failed"
    assert artifact.path.exists()
    assert analytics.row_count("player_match_stats") == 0


def test_retryable_fetch_backs_off_then_fails_at_max_attempts(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    settings = settings.model_copy(update={"max_attempts": 2})
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    fetcher = lambda job: FetchResult(kind="retryable", error_code="gate_page")  # noqa: E731
    first = process_one(ops, analytics, settings, fetcher, now=NOW)
    assert first is not None and first.action == "retried"
    job = ops.get_job(142)
    assert job.status == "pending"
    assert job.fetch_attempts == 1
    assert job.next_check_at == "2026-12-22T12:01:00Z"

    later = NOW + timedelta(minutes=1)
    second = process_one(ops, analytics, settings, fetcher, now=later)
    assert second is not None and second.action == "failed"
    assert ops.get_job(142).status == "failed"
    assert ops.get_job(142).fetch_attempts == 2


def test_run_due_resets_stale_lease_and_processes_queue(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    ops.enqueue(143, "2026-12-22T11:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None

    later = NOW + timedelta(minutes=60)
    outcomes = run_due(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="valid", payload=_payload_bytes(job.whoscored_match_id)),
        now=later,
    )
    assert len(outcomes) == 2
    assert all(outcome.action == "parsed" for outcome in outcomes)
    assert ops.counts() == {"parsed": 2}
    assert any(event.error_code == "stale_lease" for event in ops.list_events(142))
    assert settings.worker_lock_path.exists()


def test_process_from_different_working_directory_resolves_relative_raw_path(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, ops, analytics = stores
    ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    artifact = land_raw(settings.data_dir, 142, _payload_bytes(), captured_at=NOW)
    ops.mark_fetched(
        142,
        raw_path=artifact.relative_path,
        raw_sha256=artifact.sha256,
        now=NOW,
    )
    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()
    monkeypatch.chdir(other_dir)
    outcome = process_one(
        ops,
        analytics,
        settings,
        lambda job: FetchResult(kind="failed", error_code="should_not_fetch"),
        now=NOW,
    )
    assert outcome is not None and outcome.action == "parsed"
    assert ops.get_job(142).status == "parsed"


def test_worker_lock_contention_raises_worker_locked(
    stores: tuple[Settings, OpsStore, AnalyticsStore],
) -> None:
    settings, _, _ = stores
    with (
        worker_lock(settings.worker_lock_path),
        pytest.raises(WorkerLocked),
        worker_lock(settings.worker_lock_path),
    ):
        pass


def test_directory_fetcher_classifies_missing_gate_and_valid(tmp_path: Path) -> None:
    payload_dir = tmp_path / "inbox"
    payload_dir.mkdir()
    settings = Settings(data_dir=tmp_path / "data")
    ops = OpsStore(settings.ops_db, post_match_offset_minutes=110)
    try:
        ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
        item = ops.claim_next_due(now=NOW)
        assert item is not None
        fetcher = DirectoryFetcher(payload_dir)
        missing = fetcher(item.job)
        assert missing.kind == "retryable" and missing.error_code == "payload_missing"

        (payload_dir / "142.json").write_bytes(b"<html>gate</html>")
        gate = fetcher(item.job)
        assert gate.kind == "retryable" and gate.error_code == "gate_page"

        (payload_dir / "142.json").write_bytes(_payload_bytes())
        valid = fetcher(item.job)
        assert valid.kind == "valid" and valid.payload == _payload_bytes()
    finally:
        ops.close()
