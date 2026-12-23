"""Essential run metrics for evaluating every V1 job and identity run."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from datetime import datetime

from dataderby.analytics import AnalyticsStore
from dataderby.identity import IdentityResolver
from dataderby.ops import JobEvent, OpsStore
from dataderby.statecharts import MatchJobState, detect_implicit_match_job_states
from dataderby.timeutil import to_iso

METRICS_SCHEMA_VERSION = "1"


@dataclass(frozen=True)
class EssentialRunMetrics:
    """Compact, checkable metrics emitted after every V1 run/eval."""

    schema_version: str
    run_id: str | None
    generated_at_iso: str
    match_jobs_total: int
    match_jobs_by_explicit_state: dict[str, int]
    match_job_events_total: int
    match_retry_attempts_total: int
    match_parse_attempts_total: int
    observed_transition_counts: dict[str, int]
    unexpected_transition_counts: dict[str, int]
    implicit_substate_counts: dict[str, int]
    internal_team_count: int
    internal_player_count: int
    team_source_key_count: int
    player_source_key_count: int
    player_mappings_needing_review_count: int
    duplicate_source_player_id_group_count: int
    player_match_rows: int
    standings_rows: int
    team_season_rows: int
    player_season_rows: int
    player_season_summary_rows: int

    def to_dict(self) -> dict[str, object]:
        """Serialize metrics to a JSON-safe dictionary."""
        return asdict(self)


ESSENTIAL_RUN_METRIC_KEYS: frozenset[str] = frozenset(
    field.name for field in fields(EssentialRunMetrics)
)


def _count_fetch_retry_events(events: list[JobEvent]) -> int:
    """Count cumulative returns from in_progress to pending in append-only history."""
    return sum(
        1
        for event in events
        if event.old_status == MatchJobState.IN_PROGRESS.value
        and event.new_status == MatchJobState.PENDING.value
    )


def _count_parse_attempt_events(events: list[JobEvent]) -> int:
    """Count cumulative parse attempts from append-only history."""
    return sum(
        1
        for event in events
        if event.old_status == MatchJobState.FETCHED.value
        and event.new_status in {MatchJobState.FETCHED.value, MatchJobState.FAILED.value}
    )


def collect_essential_run_metrics(
    *,
    ops: OpsStore,
    analytics: AnalyticsStore,
    now: datetime,
    stale_lease_minutes: int = 10,
    run_id: str | None = None,
) -> EssentialRunMetrics:
    """Collect explicit lifecycle, quality and identity metrics from live stores."""
    jobs = ops.list_jobs()
    events = ops.list_events()
    report = detect_implicit_match_job_states(
        jobs,
        events,
        now=now,
        stale_lease_minutes=stale_lease_minutes,
    )
    identity_metrics = IdentityResolver(analytics).collect_identity_metrics()
    jobs_by_state: dict[str, int] = {}
    for job in jobs:
        jobs_by_state[job.status] = jobs_by_state.get(job.status, 0) + 1

    return EssentialRunMetrics(
        schema_version=METRICS_SCHEMA_VERSION,
        run_id=run_id,
        generated_at_iso=to_iso(now),
        match_jobs_total=len(jobs),
        match_jobs_by_explicit_state=dict(sorted(jobs_by_state.items())),
        match_job_events_total=len(events),
        match_retry_attempts_total=_count_fetch_retry_events(events),
        match_parse_attempts_total=_count_parse_attempt_events(events),
        observed_transition_counts=report.observed_transition_counts,
        unexpected_transition_counts=report.unexpected_transition_counts,
        implicit_substate_counts=report.implicit_substate_counts,
        internal_team_count=identity_metrics.internal_team_count,
        internal_player_count=identity_metrics.internal_player_count,
        team_source_key_count=identity_metrics.team_source_key_count,
        player_source_key_count=identity_metrics.player_source_key_count,
        player_mappings_needing_review_count=(
            identity_metrics.player_mappings_needing_review_count
        ),
        duplicate_source_player_id_group_count=(
            identity_metrics.duplicate_source_player_id_group_count
        ),
        player_match_rows=analytics.row_count("player_match_stats"),
        standings_rows=analytics.row_count("standings_snapshots"),
        team_season_rows=analytics.row_count("team_season_stats"),
        player_season_rows=analytics.row_count("player_season_stats"),
        player_season_summary_rows=analytics.row_count("player_season_summary"),
    )
