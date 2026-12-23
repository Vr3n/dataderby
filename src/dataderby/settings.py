"""Validated local-only settings for the WhoScored V1 pipeline."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_FULL_TIME_MINUTES = 90
DEFAULT_HALF_TIME_MINUTES = 15
DEFAULT_POST_MATCH_BUFFER_MINUTES = 5
DEFAULT_MAX_EXTRA_TIME_CHECKS = 3
DEFAULT_LIVE_EDGE_PATH = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


class Settings(BaseModel):
    """Runtime paths and retry/scheduling policy for the local pipeline."""

    model_config = ConfigDict(frozen=True)

    data_dir: Path = Field(default=Path("data"))
    stale_lease_minutes: int = Field(default=10, ge=1)
    max_attempts: int = Field(default=5, ge=1)
    max_parse_attempts: int = Field(default=3, ge=1)
    parse_retry_backoff_seconds: int = Field(default=60, ge=1)
    backoff_base_seconds: int = Field(default=60, ge=1)
    full_time_minutes: int = Field(default=DEFAULT_FULL_TIME_MINUTES, ge=1)
    half_time_minutes: int = Field(default=DEFAULT_HALF_TIME_MINUTES, ge=0)
    post_match_buffer_minutes: int = Field(default=DEFAULT_POST_MATCH_BUFFER_MINUTES, ge=0)
    max_extra_time_checks: int = Field(default=DEFAULT_MAX_EXTRA_TIME_CHECKS, ge=1)
    live_edge_path: Path = Field(default=DEFAULT_LIVE_EDGE_PATH)
    live_pause_seconds: float = Field(default=4.5, ge=0.0)
    live_wait_ms: int = Field(default=2500, ge=0)

    @field_validator("data_dir", mode="after")
    @classmethod
    def _absolute_data_dir(cls, value: Path) -> Path:
        return value.expanduser().resolve()

    @property
    def ops_db(self) -> Path:
        """Path to the SQLite operational database."""
        return self.data_dir / "ops.sqlite3"

    @property
    def analytics_db(self) -> Path:
        """Path to the DuckDB analytical database."""
        return self.data_dir / "analytics.duckdb"

    @property
    def bronze_dir(self) -> Path:
        """Root directory for immutable raw payload files."""
        return self.data_dir / "bronze"

    @property
    def worker_lock_path(self) -> Path:
        """Path to the single-writer OS lock file."""
        return self.data_dir / ".worker.lock"

    @property
    def run_metrics_dir(self) -> Path:
        """Directory holding one essential-metrics JSON artifact per worker run."""
        return self.data_dir / "runs"

    def run_metrics_path(self, run_id: str) -> Path:
        """Return the metrics artifact path for one safe run id."""
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
        if not run_id or any(character not in allowed for character in run_id):
            raise ValueError(f"invalid run_id: {run_id!r}")
        return self.run_metrics_dir / f"{run_id}.json"

    @property
    def initial_post_match_offset_minutes(self) -> int:
        """Wall-clock offset from kickoff to the first post-match scrape."""
        return self.full_time_minutes + self.half_time_minutes + self.post_match_buffer_minutes
