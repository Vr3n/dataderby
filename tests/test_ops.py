"""Operational SQLite state machine tests."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dataderby.ops import OpsStore

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


@pytest.fixture
def ops(tmp_path: Path) -> Iterator[OpsStore]:
    store = OpsStore(tmp_path / "ops.sqlite3")
    yield store
    store.close()


def test_schema_is_idempotent_and_uses_wal(tmp_path: Path) -> None:
    path = tmp_path / "ops.sqlite3"
    first = OpsStore(path)
    first.close()
    second = OpsStore(path)
    try:
        mode = second._conn.execute("PRAGMA journal_mode").fetchone()
        assert mode is not None and mode[0].lower() == "wal"
        busy = second._conn.execute("PRAGMA busy_timeout").fetchone()
        assert busy is not None and busy[0] == 5000
        fk = second._conn.execute("PRAGMA foreign_keys").fetchone()
        assert fk is not None and fk[0] == 1
        columns = {
            str(row[1]) for row in second._conn.execute("PRAGMA table_info(scrape_jobs)").fetchall()
        }
        assert {"fetch_attempts", "parse_attempts", "extra_time_checks"} <= columns
        assert "attempts" not in columns
    finally:
        second.close()


def test_enqueue_is_idempotent_and_schedules_after_full_time_window(ops: OpsStore) -> None:
    assert ops.enqueue(
        142,
        "2026-12-22T10:00:00Z",
        whoscored_competition_id=1,
        whoscored_season_id=2,
        now=NOW,
    )
    assert not ops.enqueue(142, "2026-12-22T10:00:00Z", now=NOW)
    job = ops.get_job(142)
    assert job.kickoff_time == "2026-12-22T10:00:00Z"
    assert job.next_check_at == "2026-12-22T11:50:00Z"  # 90' + 15' HT + 5' buffer
    assert ops.counts() == {"pending": 1}
    events = ops.list_events(142)
    assert [(event.old_status, event.new_status, event.attempt) for event in events] == [
        (None, "pending", 0)
    ]


def test_enqueue_normalizes_mixed_timezone_kickoffs_and_orders_chronologically(
    ops: OpsStore,
) -> None:
    ops.enqueue(1, "2026-12-22T15:30:00+05:30", now=NOW)  # 10:00Z
    ops.enqueue(2, "2026-12-22T11:00:00Z", now=NOW)  # 11:00Z
    ops.enqueue(3, "2026-12-22T12:30:00+01:00", now=NOW)  # 11:30Z
    assert ops.get_job(1).kickoff_time == "2026-12-22T10:00:00Z"
    assert ops.get_job(2).kickoff_time == "2026-12-22T11:00:00Z"
    assert ops.get_job(3).kickoff_time == "2026-12-22T11:30:00Z"
    due = datetime(2026, 12, 22, 14, 0, tzinfo=UTC)
    first = ops.claim_next_due(now=due)
    assert first is not None and first.job.whoscored_match_id == 1
    second = ops.claim_next_due(now=due)
    assert second is not None and second.job.whoscored_match_id == 2
    third = ops.claim_next_due(now=due)
    assert third is not None and third.job.whoscored_match_id == 3


def test_enqueue_rejects_invalid_or_naive_kickoff(ops: OpsStore) -> None:
    for bad in ("not-a-date", "2026-12-22T10:00:00"):
        with pytest.raises(ValueError):
            ops.enqueue(142, bad, now=NOW)


def test_claim_orders_by_kickoff_and_logs_attempt(ops: OpsStore) -> None:
    ops.enqueue(200, "2026-12-22T12:00:00Z", now=NOW)
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    item = ops.claim_next_due(now=NOW)
    assert item is not None and item.phase == "fetch"
    assert item.job.whoscored_match_id == 100
    assert item.job.status == "in_progress"
    assert item.job.fetch_attempts == 1
    events = ops.list_events(100)
    assert events[-1].old_status == "pending"
    assert events[-1].new_status == "in_progress"
    assert events[-1].attempt == 1


def test_claim_skips_future_retry_until_due(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    item = ops.claim_next_due(now=NOW)
    assert item is not None
    later = NOW + timedelta(minutes=5)
    ops.mark_retry(100, next_check_at=later, error_code="gate_page", now=NOW)
    assert ops.claim_next_due(now=NOW) is None
    due = ops.claim_next_due(now=later)
    assert due is not None
    assert due.job.whoscored_match_id == 100
    assert due.job.fetch_attempts == 2


def test_claim_prefers_fetched_parse_work_without_reincrementing(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    claimed = ops.claim_next_due(now=NOW)
    assert claimed is not None
    ops.mark_fetched(100, raw_path="bronze/x.json", raw_sha256="abc", now=NOW)
    item = ops.claim_next_due(now=NOW)
    assert item is not None
    assert item.phase == "parse"
    assert item.job.status == "fetched"
    assert item.job.fetch_attempts == 1


def test_claim_respects_fetched_parse_backoff(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    ops.mark_fetched(100, raw_path="bronze/x.json", raw_sha256="abc", now=NOW)
    later = NOW + timedelta(minutes=2)
    ops.retry_parse(100, next_check_at=later, error_code="parse_storage_error", now=NOW)
    assert ops.claim_next_due(now=NOW) is None
    item = ops.claim_next_due(now=later)
    assert item is not None and item.phase == "parse"
    assert item.job.parse_attempts == 1


def test_reset_stale_leases_returns_job_and_logs(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    later = NOW + timedelta(minutes=11)
    assert ops.reset_stale_leases(now=later, stale_after_minutes=10) == 1
    job = ops.get_job(100)
    assert job.status == "pending"
    assert job.started_at is None
    assert job.next_check_at is not None
    events = ops.list_events(100)
    assert events[-1].old_status == "in_progress"
    assert events[-1].new_status == "pending"
    assert events[-1].error_code == "stale_lease"
    assert ops.reset_stale_leases(now=later, stale_after_minutes=10) == 0


def test_extra_time_reschedule_does_not_burn_fetch_attempts(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    claimed = ops.claim_next_due(now=NOW)
    assert claimed is not None
    assert claimed.job.fetch_attempts == 1
    next_check = NOW + timedelta(minutes=9)
    rescheduled = ops.reschedule_extra_time(100, next_check_at=next_check, now=NOW)
    assert rescheduled.status == "pending"
    assert rescheduled.fetch_attempts == 0
    assert rescheduled.extra_time_checks == 1
    assert rescheduled.next_check_at == "2026-12-22T12:09:00Z"
    assert rescheduled.last_error == "extra_time_wait"
    assert ops.claim_next_due(now=NOW) is None
    again = ops.claim_next_due(now=next_check)
    assert again is not None
    assert again.job.fetch_attempts == 1
    assert again.job.extra_time_checks == 1


def test_match_timeout_rolls_back_fetch_attempt(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    timed_out = ops.mark_match_timeout(100, now=NOW)
    assert timed_out.status == "failed"
    assert timed_out.fetch_attempts == 0
    assert timed_out.last_error == "match_timeout"
    assert ops.list_events(100)[-1].error_code == "match_timeout"


def test_parse_retry_and_fail_parse_counters(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    ops.mark_fetched(100, raw_path="bronze/x.json", raw_sha256="abc", now=NOW)
    retried = ops.retry_parse(
        100,
        next_check_at=NOW + timedelta(minutes=1),
        error_code="parse_storage_error",
        now=NOW,
    )
    assert retried.status == "fetched"
    assert retried.parse_attempts == 1
    assert retried.next_check_at == "2026-12-22T12:01:00Z"
    failed = ops.fail_parse(100, error_code="parse_retries_exhausted", now=NOW)
    assert failed.status == "failed"
    assert failed.parse_attempts == 2
    assert ops.list_events(100)[-1].old_status == "fetched"
    assert ops.list_events(100)[-1].new_status == "failed"


def test_retry_and_failure_transitions(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    ops.mark_retry(
        100,
        next_check_at=NOW + timedelta(minutes=5),
        error_code="gate_page",
        now=NOW,
    )
    assert ops.get_job(100).last_error == "gate_page"
    assert ops.claim_next_due(now=NOW + timedelta(minutes=5)) is not None
    failed = ops.mark_failed(100, error_code="max_attempts", now=NOW)
    assert failed.status == "failed"
    assert ops.list_events(100)[-1].new_status == "failed"


def test_requeue_failed_job_resets_counters_and_logs_event(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    ops.mark_fetched(100, raw_path="bronze/x.json", raw_sha256="abc", now=NOW)
    ops.fail_parse(100, error_code="parse_retries_exhausted", now=NOW)
    requeued = ops.requeue(100, now=NOW + timedelta(minutes=1))
    assert requeued.status == "pending"
    assert requeued.fetch_attempts == 0
    assert requeued.parse_attempts == 0
    assert requeued.extra_time_checks == 0
    assert requeued.next_check_at is None
    assert requeued.last_error is None
    assert requeued.raw_path is None
    event = ops.list_events(100)[-1]
    assert event.old_status == "failed"
    assert event.new_status == "pending"
    assert event.error_code == "manual_requeue"
    assert event.attempt == 0


def test_requeue_rejects_non_failed_and_unknown_jobs(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    with pytest.raises(ValueError):
        ops.requeue(100, now=NOW)
    with pytest.raises(KeyError):
        ops.requeue(999, now=NOW)


def test_requeue_all_failed_in_one_transaction(ops: OpsStore) -> None:
    for match_id in (100, 101, 102):
        ops.enqueue(match_id, "2026-12-22T10:00:00Z", now=NOW)
    for match_id in (100, 101):
        assert ops.claim_next_due(now=NOW) is not None
        ops.mark_failed(match_id, error_code="fetch_failed", now=NOW)
    assert ops.counts() == {"failed": 2, "pending": 1}
    jobs = ops.requeue_all_failed(now=NOW)
    assert [job.whoscored_match_id for job in jobs] == [100, 101]
    assert all(job.status == "pending" for job in jobs)
    assert ops.counts() == {"pending": 3}
    for match_id in (100, 101):
        events = ops.list_events(match_id)
        assert events[-1].error_code == "manual_requeue"
        assert any(event.error_code == "fetch_failed" for event in events)


def test_invalid_transitions_raise(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    with pytest.raises(ValueError):
        ops.mark_fetched(100, raw_path="raw.json", raw_sha256="abc", now=NOW)
    with pytest.raises(ValueError):
        ops.mark_parsed(100, now=NOW)
    with pytest.raises(ValueError):
        ops.mark_failed(100, error_code="nope", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    with pytest.raises(ValueError):
        ops.mark_parsed(100, now=NOW)
    failed = ops.mark_failed(100, error_code="nope", now=NOW)
    assert failed.status == "failed"
    with pytest.raises(ValueError):
        ops.mark_failed(100, error_code="again", now=NOW)


def test_mark_fetched_then_parsed_records_full_sequence(ops: OpsStore) -> None:
    ops.enqueue(100, "2026-12-22T10:00:00Z", now=NOW)
    assert ops.claim_next_due(now=NOW) is not None
    fetched = ops.mark_fetched(100, raw_path="bronze/x.json", raw_sha256="abc", now=NOW)
    assert fetched.status == "fetched"
    parsed = ops.mark_parsed(100, now=NOW)
    assert parsed.status == "parsed"
    assert parsed.parsed_at is not None
    sequence = [(event.old_status, event.new_status) for event in ops.list_events(100)]
    assert sequence == [
        (None, "pending"),
        ("pending", "in_progress"),
        ("in_progress", "fetched"),
        ("fetched", "parsed"),
    ]


def test_legacy_attempts_schema_is_rejected(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE scrape_jobs (whoscored_match_id INTEGER PRIMARY KEY, attempts INTEGER)"
    )
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match=r"legacy v0\.1 ops database"):
        OpsStore(path)
