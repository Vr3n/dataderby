"""Explicit lifecycle statecharts and implicit-state detection for V1 runs.

The SQLite job table stores the explicit lifecycle state. Before/after run
analysis also detects implicit substates encoded in timestamps and counters so
operators can see hidden lifecycle phases that are not explicit status values.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from dataderby.ops import Job, JobEvent
from dataderby.timeutil import from_iso


class MatchJobState(StrEnum):
    """Explicit match-job lifecycle states stored in ``scrape_jobs.status``."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    FETCHED = "fetched"
    PARSED = "parsed"
    FAILED = "failed"


class MatchJobTrigger(StrEnum):
    """Declared triggers for match-job lifecycle transitions."""

    ENQUEUED = "enqueued"
    LEASE_CLAIMED = "lease_claimed"
    RAW_LANDED = "raw_landed"
    PARSE_COMMITTED = "parse_committed"
    PARSE_RETRY_SCHEDULED = "parse_retry_scheduled"
    PARSE_FAILED_FINAL = "parse_failed_final"
    FETCH_RETRY_SCHEDULED = "fetch_retry_scheduled"
    EXTRA_TIME_DEFERRED = "extra_time_deferred"
    STALE_LEASE_RECOVERED = "stale_lease_recovered"
    FETCH_FAILED_FINAL = "fetch_failed_final"
    MATCH_TIMEOUT = "match_timeout"
    OPERATOR_REQUEUED = "operator_requeued"


@dataclass(frozen=True)
class DeclaredTransition:
    """One allowed edge in the explicit match-job statechart."""

    from_state: MatchJobState | None
    to_state: MatchJobState
    trigger: MatchJobTrigger


DECLARED_MATCH_JOB_TRANSITIONS: tuple[DeclaredTransition, ...] = (
    DeclaredTransition(None, MatchJobState.PENDING, MatchJobTrigger.ENQUEUED),
    DeclaredTransition(
        MatchJobState.PENDING, MatchJobState.IN_PROGRESS, MatchJobTrigger.LEASE_CLAIMED
    ),
    DeclaredTransition(
        MatchJobState.IN_PROGRESS, MatchJobState.FETCHED, MatchJobTrigger.RAW_LANDED
    ),
    DeclaredTransition(
        MatchJobState.FETCHED, MatchJobState.PARSED, MatchJobTrigger.PARSE_COMMITTED
    ),
    DeclaredTransition(
        MatchJobState.FETCHED, MatchJobState.FETCHED, MatchJobTrigger.PARSE_RETRY_SCHEDULED
    ),
    DeclaredTransition(
        MatchJobState.FETCHED, MatchJobState.FAILED, MatchJobTrigger.PARSE_FAILED_FINAL
    ),
    DeclaredTransition(
        MatchJobState.IN_PROGRESS, MatchJobState.PENDING, MatchJobTrigger.FETCH_RETRY_SCHEDULED
    ),
    DeclaredTransition(
        MatchJobState.IN_PROGRESS, MatchJobState.PENDING, MatchJobTrigger.EXTRA_TIME_DEFERRED
    ),
    DeclaredTransition(
        MatchJobState.IN_PROGRESS, MatchJobState.PENDING, MatchJobTrigger.STALE_LEASE_RECOVERED
    ),
    DeclaredTransition(
        MatchJobState.IN_PROGRESS, MatchJobState.FAILED, MatchJobTrigger.FETCH_FAILED_FINAL
    ),
    DeclaredTransition(
        MatchJobState.IN_PROGRESS, MatchJobState.FAILED, MatchJobTrigger.MATCH_TIMEOUT
    ),
    DeclaredTransition(
        MatchJobState.FAILED, MatchJobState.PENDING, MatchJobTrigger.OPERATOR_REQUEUED
    ),
)


class ImplicitMatchJobSubstate(StrEnum):
    """Hidden lifecycle phases inferred from timestamps and counters."""

    PENDING_DUE = "pending_due"
    PENDING_SCHEDULED_FUTURE = "pending_scheduled_future"
    IN_PROGRESS_ACTIVE_LEASE = "in_progress_active_lease"
    IN_PROGRESS_STALE_LEASE = "in_progress_stale_lease"
    FETCHED_READY_TO_PARSE = "fetched_ready_to_parse"
    FETCHED_PARSE_RETRY_SCHEDULED = "fetched_parse_retry_scheduled"
    PARSED_COMPLETE = "parsed_complete"
    FAILED_MATCH_TIMEOUT = "failed_match_timeout"
    FAILED_AFTER_FETCH_ATTEMPTS = "failed_after_fetch_attempts"
    FAILED_AFTER_PARSE_ATTEMPTS = "failed_after_parse_attempts"
    FAILED_WITHOUT_ATTEMPTS = "failed_without_attempts"


@dataclass(frozen=True)
class ImplicitStateObservation:
    """One job's explicit state and inferred implicit substate."""

    whoscored_match_id: int
    explicit_state: MatchJobState
    implicit_substate: ImplicitMatchJobSubstate
    evidence: str


@dataclass(frozen=True)
class ImplicitStatechartReport:
    """Observed transition graph plus detected implicit lifecycle substates."""

    declared_states: tuple[str, ...]
    declared_transition_pairs: tuple[tuple[str | None, str], ...]
    observed_transition_counts: dict[str, int]
    unexpected_transition_counts: dict[str, int]
    implicit_substate_counts: dict[str, int]
    observations: tuple[ImplicitStateObservation, ...]

    @property
    def has_unexpected_transitions(self) -> bool:
        return bool(self.unexpected_transition_counts)

    @property
    def has_implicit_substates(self) -> bool:
        return bool(self.observations)

    def to_dict(self) -> dict[str, object]:
        """Serialize report for metrics and eval artifacts."""
        return {
            "declared_states": list(self.declared_states),
            "declared_transition_pairs": [
                {"from": source, "to": target} for source, target in self.declared_transition_pairs
            ],
            "observed_transition_counts": self.observed_transition_counts,
            "unexpected_transition_counts": self.unexpected_transition_counts,
            "implicit_substate_counts": self.implicit_substate_counts,
            "observations": [asdict(item) for item in self.observations],
            "has_unexpected_transitions": self.has_unexpected_transitions,
            "has_implicit_substates": self.has_implicit_substates,
        }


def declared_match_job_transition_pairs() -> frozenset[tuple[str | None, str]]:
    """Return declared edges as ``(old_status, new_status)`` string pairs."""
    return frozenset(
        (
            transition.from_state.value if transition.from_state is not None else None,
            transition.to_state.value,
        )
        for transition in DECLARED_MATCH_JOB_TRANSITIONS
    )


def declared_match_job_transition_triples() -> frozenset[tuple[str | None, str, MatchJobTrigger]]:
    """Return declared edges with their required trigger."""
    return frozenset(
        (
            transition.from_state.value if transition.from_state is not None else None,
            transition.to_state.value,
            transition.trigger,
        )
        for transition in DECLARED_MATCH_JOB_TRANSITIONS
    )


def _infer_match_job_trigger(event: JobEvent) -> MatchJobTrigger | None:
    """Map one persisted event to a declared trigger, or None if unexplained."""
    old_status = event.old_status
    new_status = event.new_status
    error_code = event.error_code
    if old_status is None and new_status == MatchJobState.PENDING.value:
        if error_code is None:
            return MatchJobTrigger.ENQUEUED
        return None
    if old_status == MatchJobState.PENDING.value and new_status == MatchJobState.IN_PROGRESS.value:
        if error_code is None:
            return MatchJobTrigger.LEASE_CLAIMED
        return None
    if old_status == MatchJobState.IN_PROGRESS.value and new_status == MatchJobState.FETCHED.value:
        if error_code is None:
            return MatchJobTrigger.RAW_LANDED
        return None
    if old_status == MatchJobState.FETCHED.value and new_status == MatchJobState.PARSED.value:
        if error_code is None:
            return MatchJobTrigger.PARSE_COMMITTED
        return None
    if old_status == MatchJobState.FETCHED.value and new_status == MatchJobState.FETCHED.value:
        if error_code:
            return MatchJobTrigger.PARSE_RETRY_SCHEDULED
        return None
    if old_status == MatchJobState.FETCHED.value and new_status == MatchJobState.FAILED.value:
        if error_code:
            return MatchJobTrigger.PARSE_FAILED_FINAL
        return None
    if old_status == MatchJobState.IN_PROGRESS.value and new_status == MatchJobState.PENDING.value:
        if error_code == "extra_time_wait":
            return MatchJobTrigger.EXTRA_TIME_DEFERRED
        if error_code == "stale_lease":
            return MatchJobTrigger.STALE_LEASE_RECOVERED
        if error_code:
            return MatchJobTrigger.FETCH_RETRY_SCHEDULED
        return None
    if old_status == MatchJobState.IN_PROGRESS.value and new_status == MatchJobState.FAILED.value:
        if error_code == "match_timeout":
            return MatchJobTrigger.MATCH_TIMEOUT
        if error_code:
            return MatchJobTrigger.FETCH_FAILED_FINAL
        return None
    if old_status == MatchJobState.FAILED.value and new_status == MatchJobState.PENDING.value:
        if error_code == "manual_requeue":
            return MatchJobTrigger.OPERATOR_REQUEUED
        return None
    return None


def observe_match_job_transition_counts(
    events: Iterable[JobEvent],
) -> dict[tuple[str | None, str], int]:
    """Count observed ``(old_status, new_status)`` edges from job events."""
    counts: dict[tuple[str | None, str], int] = {}
    for event in events:
        key = (event.old_status, event.new_status)
        counts[key] = counts.get(key, 0) + 1
    return counts


def detect_unexpected_match_job_transitions(
    events: Iterable[JobEvent],
) -> dict[tuple[str | None, str], int]:
    """Return observed edges/triggers absent from the declared statechart."""
    declared = declared_match_job_transition_triples()
    unexpected: dict[tuple[str | None, str], int] = {}
    for event in events:
        trigger = _infer_match_job_trigger(event)
        key = (event.old_status, event.new_status)
        if trigger is None or (event.old_status, event.new_status, trigger) not in declared:
            unexpected[key] = unexpected.get(key, 0) + 1
    return unexpected


def detect_implicit_match_job_states(
    jobs: Iterable[Job],
    events: Iterable[JobEvent],
    *,
    now: datetime,
    stale_lease_minutes: int = 10,
) -> ImplicitStatechartReport:
    """Detect implicit substates hidden inside explicit statuses."""
    observations: list[ImplicitStateObservation] = []
    for job in jobs:
        state = MatchJobState(job.status)
        substate, evidence = _classify_implicit_substate(
            job=job,
            now=now,
            stale_lease_minutes=stale_lease_minutes,
        )
        observations.append(
            ImplicitStateObservation(
                whoscored_match_id=job.whoscored_match_id,
                explicit_state=state,
                implicit_substate=substate,
                evidence=evidence,
            )
        )

    observed_transitions = observe_match_job_transition_counts(events)
    unexpected = detect_unexpected_match_job_transitions(events)
    implicit_counts: dict[str, int] = {}
    for observation in observations:
        key = observation.implicit_substate.value
        implicit_counts[key] = implicit_counts.get(key, 0) + 1
    return ImplicitStatechartReport(
        declared_states=tuple(state.value for state in MatchJobState),
        declared_transition_pairs=tuple(
            sorted(
                declared_match_job_transition_pairs(),
                key=lambda pair: ("" if pair[0] is None else pair[0], pair[1]),
            )
        ),
        observed_transition_counts={
            f"{_edge_label(source)}->{target}": count
            for (source, target), count in observed_transitions.items()
        },
        unexpected_transition_counts={
            f"{_edge_label(source)}->{target}": count
            for (source, target), count in unexpected.items()
        },
        implicit_substate_counts=dict(sorted(implicit_counts.items())),
        observations=tuple(observations),
    )


def _edge_label(source: str | None) -> str:
    return "none" if source is None else source


def _classify_implicit_substate(
    *,
    job: Job,
    now: datetime,
    stale_lease_minutes: int,
) -> tuple[ImplicitMatchJobSubstate, str]:
    if job.status == MatchJobState.PENDING.value:
        if job.next_check_at is not None and from_iso(job.next_check_at) > now:
            return (
                ImplicitMatchJobSubstate.PENDING_SCHEDULED_FUTURE,
                f"next_check_at {job.next_check_at} is in the future",
            )
        return (ImplicitMatchJobSubstate.PENDING_DUE, "no future next_check_at is set")

    if job.status == MatchJobState.IN_PROGRESS.value:
        if job.started_at is not None:
            stale_at = from_iso(job.started_at) + timedelta(minutes=stale_lease_minutes)
            if now > stale_at:
                return (
                    ImplicitMatchJobSubstate.IN_PROGRESS_STALE_LEASE,
                    f"started_at {job.started_at} is older than {stale_lease_minutes} minutes",
                )
        return (
            ImplicitMatchJobSubstate.IN_PROGRESS_ACTIVE_LEASE,
            "lease is still fresh or has no started_at",
        )

    if job.status == MatchJobState.FETCHED.value:
        if job.next_check_at is not None:
            return (
                ImplicitMatchJobSubstate.FETCHED_PARSE_RETRY_SCHEDULED,
                f"parse_attempts={job.parse_attempts}, next_check_at={job.next_check_at}",
            )
        return (
            ImplicitMatchJobSubstate.FETCHED_READY_TO_PARSE,
            f"parse_attempts={job.parse_attempts}, next_check_at=None",
        )

    if job.status == MatchJobState.PARSED.value:
        return (
            ImplicitMatchJobSubstate.PARSED_COMPLETE,
            f"status=parsed, parsed_at={job.parsed_at}",
        )

    if job.status == MatchJobState.FAILED.value:
        if job.last_error == "match_timeout":
            return (
                ImplicitMatchJobSubstate.FAILED_MATCH_TIMEOUT,
                f"last_error=match_timeout, fetch_attempts={job.fetch_attempts}",
            )
        if job.parse_attempts > 0:
            return (
                ImplicitMatchJobSubstate.FAILED_AFTER_PARSE_ATTEMPTS,
                f"parse_attempts={job.parse_attempts}, last_error={job.last_error}",
            )
        if job.fetch_attempts > 0:
            return (
                ImplicitMatchJobSubstate.FAILED_AFTER_FETCH_ATTEMPTS,
                f"fetch_attempts={job.fetch_attempts}, last_error={job.last_error}",
            )
        return (
            ImplicitMatchJobSubstate.FAILED_WITHOUT_ATTEMPTS,
            f"last_error={job.last_error}",
        )

    raise ValueError(f"unknown match job status: {job.status!r}")
