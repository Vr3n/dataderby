"""Local settings validation tests."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from dataderby.settings import Settings


def test_settings_paths_are_absolute_and_derived(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    assert settings.data_dir.is_absolute()
    assert settings.ops_db == settings.data_dir / "ops.sqlite3"
    assert settings.analytics_db == settings.data_dir / "analytics.duckdb"
    assert settings.bronze_dir == settings.data_dir / "bronze"
    assert settings.worker_lock_path == settings.data_dir / ".worker.lock"


def test_settings_default_post_match_schedule() -> None:
    settings = Settings()
    assert settings.full_time_minutes == 90
    assert settings.half_time_minutes == 15
    assert settings.post_match_buffer_minutes == 5
    assert settings.initial_post_match_offset_minutes == 110
    assert settings.max_parse_attempts == 3
    assert settings.max_extra_time_checks == 3


def test_settings_rejects_invalid_policy() -> None:
    with pytest.raises(ValidationError):
        Settings(max_attempts=0)
    with pytest.raises(ValidationError):
        Settings(stale_lease_minutes=0)
    with pytest.raises(ValidationError):
        Settings(max_parse_attempts=0)
    with pytest.raises(ValidationError):
        Settings(max_extra_time_checks=0)
    with pytest.raises(ValidationError):
        Settings(post_match_buffer_minutes=-1)


def test_settings_is_frozen() -> None:
    settings = Settings()
    with pytest.raises(ValidationError):
        settings.max_attempts = 99
