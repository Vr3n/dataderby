"""Strict UTC timestamp tests."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from dataderby.timeutil import from_iso, to_iso, utc_now


def test_to_iso_is_fixed_width_utc_seconds() -> None:
    value = datetime(2026, 12, 22, 10, 30, 45, 123456, tzinfo=UTC)
    assert to_iso(value) == "2026-12-22T10:30:45Z"


def test_from_iso_normalizes_offsets_to_utc() -> None:
    assert from_iso("2026-12-22T15:30:00+05:30") == datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    assert from_iso("2026-12-22T11:30:00+01:00") == datetime(2026, 12, 22, 10, 30, tzinfo=UTC)
    assert from_iso("2026-12-22T10:00:00Z") == datetime(2026, 12, 22, 10, 0, tzinfo=UTC)


def test_from_iso_rejects_naive_and_invalid_values() -> None:
    for bad in ("", "not-a-date", "2026-12-22T10:00:00", "2026-13-40T99:00:00Z"):
        with pytest.raises(ValueError):
            from_iso(bad)


def test_to_iso_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        to_iso(datetime(2026, 12, 22, 10, 0))


def test_utc_now_round_trips() -> None:
    now = utc_now()
    assert now.tzinfo is not None
    assert from_iso(to_iso(now)) == now.replace(microsecond=0)
    assert from_iso(
        to_iso(now.astimezone(timezone(timedelta(hours=5, minutes=30))))
    ) == now.replace(microsecond=0)
