"""Production V1 evals: statecharts, identity resolution and run metrics."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from dataderby.analytics import AnalyticsStore
from dataderby.cli import EXIT_OK, main
from dataderby.identity import (
    IdentityResolver,
    IdentityReviewStatus,
    SourceSystem,
)
from dataderby.metrics import ESSENTIAL_RUN_METRIC_KEYS, collect_essential_run_metrics
from dataderby.models import (
    MatchPayload,
    PlayerMatchStat,
    PlayerSeasonStatRow,
    PlayerSeasonSummaryRow,
    StandingsPayload,
    StandingsRow,
    TeamSeasonStatRow,
)
from dataderby.ops import Job, JobEvent, OpsStore
from dataderby.pipeline import DirectoryFetcher, run_due
from dataderby.settings import Settings
from dataderby.statecharts import (
    DECLARED_MATCH_JOB_TRANSITIONS,
    ImplicitMatchJobSubstate,
    MatchJobState,
    declared_match_job_transition_pairs,
    detect_implicit_match_job_states,
    detect_unexpected_match_job_transitions,
)
from dataderby.timeutil import to_iso

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


def _standings(first_team: int = 1, rows: int = 10) -> StandingsPayload:
    return StandingsPayload(
        schema_version=1,
        whoscored_competition_id=1,
        whoscored_season_id=2,
        snapshot_date=date(2026, 12, 23),
        rows=[
            StandingsRow(
                whoscored_team_id=first_team + i,
                team_name=f"Team {first_team + i}",
                rank=i + 1,
                points=30 - i,
                played=16,
                won=10,
                drawn=3,
                lost=3,
                goals_for=30,
                goals_against=12,
                goal_difference=18,
                form="wwdwlw",
            )
            for i in range(rows)
        ],
    )


def test_match_job_statechart_and_implicit_substates(tmp_path: Path) -> None:
    ops = OpsStore(tmp_path / "ops.sqlite3")
    try:
        past = NOW - timedelta(hours=2)
        past_iso = to_iso(past)
        ops.enqueue(101, past_iso, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_fetched(101, raw_path="bronze/101.gz", raw_sha256="a" * 64, now=NOW)
        ops.mark_parsed(101, now=NOW)

        ops.enqueue(102, past_iso, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_retry(
            102,
            next_check_at=NOW + timedelta(hours=1),
            error_code="http_503",
            now=NOW,
        )

        ops.enqueue(103, past_iso, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_fetched(103, raw_path="bronze/103.gz", raw_sha256="c" * 64, now=NOW)
        ops.fail_parse(103, error_code="parse_failed", now=NOW)

        ops.enqueue(105, past_iso, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_match_timeout(105, now=NOW)

        ops.enqueue(104, past_iso, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_fetched(104, raw_path="bronze/104.gz", raw_sha256="b" * 64, now=NOW)
        ops.retry_parse(
            104,
            next_check_at=NOW + timedelta(minutes=30),
            error_code="parse_error",
            now=NOW,
        )

        ops.enqueue(106, to_iso(NOW + timedelta(hours=3)), now=NOW)

        events = ops.list_events()
        assert detect_unexpected_match_job_transitions(events) == {}
        report = detect_implicit_match_job_states(
            ops.list_jobs(),
            events,
            now=NOW + timedelta(minutes=11),
            stale_lease_minutes=10,
        )
        assert not report.has_unexpected_transitions
        assert report.observed_transition_counts["none->pending"] == 6
        assert report.observed_transition_counts["pending->in_progress"] == 5
        by_match = {
            observation.whoscored_match_id: observation.implicit_substate
            for observation in report.observations
        }
        assert by_match[101] == ImplicitMatchJobSubstate.PARSED_COMPLETE
        assert by_match[102] == ImplicitMatchJobSubstate.PENDING_SCHEDULED_FUTURE
        assert by_match[103] == ImplicitMatchJobSubstate.FAILED_AFTER_PARSE_ATTEMPTS
        assert by_match[105] == ImplicitMatchJobSubstate.FAILED_MATCH_TIMEOUT
        assert by_match[104] == ImplicitMatchJobSubstate.FETCHED_PARSE_RETRY_SCHEDULED
        assert by_match[106] == ImplicitMatchJobSubstate.PENDING_SCHEDULED_FUTURE
        assert report.has_implicit_substates
        assert report.implicit_substate_counts["parsed_complete"] == 1
    finally:
        ops.close()


def test_identity_resolver_separates_sources_and_flags_duplicate_player_ids(
    tmp_path: Path,
) -> None:
    analytics = AnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        resolver = IdentityResolver(analytics)
        team_a = resolver.resolve_or_create_team_identity(
            source_system=SourceSystem.WHOSCORED,
            source_team_id=42,
            canonical_team_name="Arsenal",
            now=NOW,
        )
        team_a_repeat = resolver.resolve_or_create_team_identity(
            source_system=SourceSystem.WHOSCORED,
            source_team_id=42,
            canonical_team_name="Arsenal",
            now=NOW,
        )
        team_fotmob = resolver.resolve_or_create_team_identity(
            source_system=SourceSystem.FOTMOB,
            source_team_id=42,
            canonical_team_name="Arsenal",
            now=NOW,
        )
        assert team_a.source_was_created
        assert not team_a_repeat.source_was_created
        assert team_fotmob.dataderby_team_id != team_a.dataderby_team_id

        player_a = resolver.resolve_or_create_player_identity(
            source_system=SourceSystem.WHOSCORED,
            source_player_id=366116,
            source_team_id=31,
            display_name="Iliman Ndiaye",
            now=NOW,
        )
        player_b = resolver.resolve_or_create_player_identity(
            source_system=SourceSystem.WHOSCORED,
            source_player_id=366116,
            source_team_id=167,
            display_name="Iliman Ndiaye",
            now=NOW,
        )
        player_repeat = resolver.resolve_or_create_player_identity(
            source_system=SourceSystem.WHOSCORED,
            source_player_id=366116,
            source_team_id=31,
            display_name="Iliman Ndiaye",
            now=NOW,
        )
        assert player_a.review_status == IdentityReviewStatus.RESOLVED
        assert player_b.review_status == IdentityReviewStatus.NEEDS_REVIEW
        assert player_repeat.review_status == IdentityReviewStatus.NEEDS_REVIEW
        assert player_a.dataderby_player_id != player_b.dataderby_player_id
        assert not player_repeat.source_was_created
        assert player_repeat.dataderby_player_id == player_a.dataderby_player_id
        statuses = [
            row[0]
            for row in analytics.connection.execute(
                "SELECT review_status FROM player_source_key ORDER BY source_team_id"
            ).fetchall()
        ]
        assert statuses == ["needs_review", "needs_review"]
        metrics = resolver.collect_identity_metrics()
        assert metrics.duplicate_source_player_id_group_count == 1
        assert metrics.player_mappings_needing_review_count == 2
        assert metrics.player_source_key_count == 2
        assert metrics.internal_player_count == 2
    finally:
        analytics.close()


def test_analytics_upserts_resolve_internal_ids_and_team_qualified_season_keys(
    tmp_path: Path,
) -> None:
    analytics = AnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        match = MatchPayload(
            schema_version=1,
            whoscored_match_id=1983694,
            players=[
                PlayerMatchStat(
                    whoscored_player_id=422685,
                    whoscored_team_id=10260,
                    player_name="Bruno Fernandes",
                    shots=5,
                    xg=0.8,
                    xa=0.4,
                ),
                PlayerMatchStat(
                    whoscored_player_id=400497,
                    whoscored_team_id=9825,
                    player_name="Second Player",
                    shots=0,
                ),
            ],
        )
        counts = analytics.upsert_match(match, raw_sha256="a" * 64, now=NOW)
        assert counts.player_rows == 2
        rows = analytics.connection.execute(
            "SELECT whoscored_team_id, dataderby_player_id, dataderby_team_id "
            "FROM player_match_stats ORDER BY whoscored_team_id"
        ).fetchall()
        assert len(rows) == 2
        assert rows[0][1] != rows[1][1]
        assert rows[0][2] != rows[1][2]
        assert all(row[1] is not None and row[2] is not None for row in rows)

        standings = analytics.upsert_standings(_standings(), raw_sha256="b" * 64, now=NOW)
        assert standings.standings_rows == 10
        ids = analytics.connection.execute(
            "SELECT COUNT(*) FROM standings_snapshots WHERE dataderby_team_id IS NOT NULL"
        ).fetchone()
        assert ids is not None and ids[0] == 10

        team_rows = [
            TeamSeasonStatRow(
                whoscored_team_id=team_id,
                team_name=f"Team {team_id}",
                matches_played=16,
                xg=30.0 + team_id,
                xg_per_match=2.0,
            )
            for team_id in (1, 2)
        ]
        assert (
            analytics.upsert_team_season_stats(
                snapshot_date=date(2026, 12, 23),
                stage_id=25544,
                field="Overall",
                filter_key="against=0&incPens=1",
                named_state="all_for",
                rows=team_rows,
                raw_sha256="c" * 64,
                now=NOW,
            )
            == 2
        )

        xg_rows = [
            PlayerSeasonStatRow(
                whoscored_player_id=366116,
                whoscored_team_id=team_id,
                player_name="Iliman Ndiaye",
                team_name=f"Team {team_id}",
                position="Forward",
                matches_played=2,
                minutes_played=180,
                xg=0.5,
                xg_per90=0.25,
            )
            for team_id in (31, 167)
        ]
        assert (
            analytics.upsert_player_season_stats(
                snapshot_date=date(2026, 12, 23),
                stage_id=25544,
                field="Overall",
                filter_key="against=0&incPens=1",
                named_state="all",
                rows=xg_rows,
                raw_sha256="d" * 64,
                now=NOW,
            )
            == 2
        )
        summary_rows = [
            PlayerSeasonSummaryRow(
                whoscored_player_id=400496,
                whoscored_team_id=team_id,
                player_name="Daniel Muñoz",
                team_name=f"Team {team_id}",
                position="Defender",
                apps=14,
                mins_played=1116,
                goals=0,
                assists=0,
                yellow_cards=0,
                red_cards=0,
                rating=6.8,
                ranking=101,
                shots_per_game=0.2,
                pass_success=80.0,
                aerial_won_per_game=1.0,
            )
            for team_id in (174, 162)
        ]
        assert (
            analytics.upsert_player_season_summary(
                snapshot_date=date(2026, 12, 23),
                stage_id=25544,
                field="Overall",
                rows=summary_rows,
                raw_sha256="e" * 64,
                now=NOW,
            )
            == 2
        )
        assert analytics.row_count("player_season_stats") == 2
        assert analytics.row_count("player_season_summary") == 2
        assert analytics.row_count("player_season_stats") == 2
        assert analytics.row_count("dim_team") >= 2
        assert analytics.row_count("dim_player") >= 2
    finally:
        analytics.close()


def test_metrics_have_essential_keys_and_cli_emits_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ops = OpsStore(tmp_path / "ops.sqlite3")
    analytics = AnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        ops.enqueue(201, to_iso(NOW - timedelta(hours=2)), now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_fetched(201, raw_path="bronze/201.gz", raw_sha256="f" * 64, now=NOW)
        metrics = collect_essential_run_metrics(
            ops=ops, analytics=analytics, now=NOW + timedelta(minutes=1)
        )
        payload = metrics.to_dict()
        assert set(payload) == set(ESSENTIAL_RUN_METRIC_KEYS)
        assert metrics.run_id is None
        assert metrics.match_jobs_total == 1
        assert metrics.match_jobs_by_explicit_state == {MatchJobState.FETCHED.value: 1}
        assert metrics.implicit_substate_counts == {"fetched_ready_to_parse": 1}
        assert metrics.unexpected_transition_counts == {}
        exit_code = main(["--data-dir", str(tmp_path), "metrics", "--json"])
        assert exit_code == EXIT_OK
        out = capsys.readouterr().out
        assert '"match_jobs_total": 1' in out
        assert '"run_id": null' in out
    finally:
        analytics.close()
        ops.close()


def _direct_job(
    *,
    match_id: int,
    status: str,
    fetch_attempts: int = 0,
    parse_attempts: int = 0,
    started_at: str | None = None,
    next_check_at: str | None = None,
    parsed_at: str | None = None,
    last_error: str | None = None,
) -> Job:
    stamp = to_iso(NOW)
    return Job(
        whoscored_match_id=match_id,
        whoscored_competition_id=None,
        whoscored_season_id=None,
        kickoff_time=stamp,
        status=status,
        fetch_attempts=fetch_attempts,
        parse_attempts=parse_attempts,
        extra_time_checks=0,
        started_at=started_at,
        next_check_at=next_check_at,
        raw_path=None,
        raw_sha256=None,
        fetched_at=None,
        parsed_at=parsed_at,
        last_error=last_error,
        updated_at=stamp,
    )


def test_implicit_substates_cover_all_branches_and_truthful_evidence() -> None:
    jobs = [
        _direct_job(
            match_id=1,
            status="pending",
            next_check_at=to_iso(NOW + timedelta(hours=1)),
        ),
        _direct_job(match_id=2, status="pending"),
        _direct_job(
            match_id=3,
            status="in_progress",
            started_at=to_iso(NOW - timedelta(minutes=5)),
        ),
        _direct_job(
            match_id=4,
            status="in_progress",
            started_at=to_iso(NOW - timedelta(minutes=10)),
        ),
        _direct_job(
            match_id=5,
            status="in_progress",
            started_at=to_iso(NOW - timedelta(minutes=10, seconds=1)),
        ),
        _direct_job(match_id=6, status="fetched", parse_attempts=0),
        _direct_job(
            match_id=7,
            status="fetched",
            parse_attempts=1,
            next_check_at=to_iso(NOW + timedelta(minutes=5)),
        ),
        _direct_job(
            match_id=14,
            status="fetched",
            parse_attempts=0,
            next_check_at=to_iso(NOW + timedelta(minutes=5)),
        ),
        _direct_job(match_id=8, status="parsed", parsed_at=to_iso(NOW)),
        _direct_job(match_id=13, status="parsed", parsed_at=None),
        _direct_job(match_id=9, status="failed", last_error="match_timeout"),
        _direct_job(match_id=10, status="failed", parse_attempts=1, last_error="parse_failed"),
        _direct_job(match_id=11, status="failed", fetch_attempts=2, last_error="http_503"),
        _direct_job(match_id=12, status="failed"),
    ]
    report = detect_implicit_match_job_states(jobs, [], now=NOW, stale_lease_minutes=10)
    by_match = {observation.whoscored_match_id: observation for observation in report.observations}
    expected = {
        1: ImplicitMatchJobSubstate.PENDING_SCHEDULED_FUTURE,
        2: ImplicitMatchJobSubstate.PENDING_DUE,
        3: ImplicitMatchJobSubstate.IN_PROGRESS_ACTIVE_LEASE,
        4: ImplicitMatchJobSubstate.IN_PROGRESS_ACTIVE_LEASE,
        5: ImplicitMatchJobSubstate.IN_PROGRESS_STALE_LEASE,
        6: ImplicitMatchJobSubstate.FETCHED_READY_TO_PARSE,
        7: ImplicitMatchJobSubstate.FETCHED_PARSE_RETRY_SCHEDULED,
        14: ImplicitMatchJobSubstate.FETCHED_PARSE_RETRY_SCHEDULED,
        8: ImplicitMatchJobSubstate.PARSED_COMPLETE,
        13: ImplicitMatchJobSubstate.PARSED_COMPLETE,
        9: ImplicitMatchJobSubstate.FAILED_MATCH_TIMEOUT,
        10: ImplicitMatchJobSubstate.FAILED_AFTER_PARSE_ATTEMPTS,
        11: ImplicitMatchJobSubstate.FAILED_AFTER_FETCH_ATTEMPTS,
        12: ImplicitMatchJobSubstate.FAILED_WITHOUT_ATTEMPTS,
    }
    assert {
        match_id: observation.implicit_substate for match_id, observation in by_match.items()
    } == expected
    assert report.implicit_substate_counts == {
        "failed_after_fetch_attempts": 1,
        "failed_after_parse_attempts": 1,
        "failed_match_timeout": 1,
        "failed_without_attempts": 1,
        "fetched_parse_retry_scheduled": 2,
        "fetched_ready_to_parse": 1,
        "in_progress_active_lease": 2,
        "in_progress_stale_lease": 1,
        "parsed_complete": 2,
        "pending_due": 1,
        "pending_scheduled_future": 1,
    }
    assert "parsed_at=None" in by_match[13].evidence
    assert "next_check_at=" in by_match[14].evidence
    assert "no retry schedule" not in by_match[14].evidence


def test_all_declared_transitions_are_produced_and_wrong_triggers_are_unexpected(
    tmp_path: Path,
) -> None:
    ops = OpsStore(tmp_path / "ops.sqlite3")
    try:
        past = to_iso(NOW - timedelta(hours=2))
        ops.enqueue(301, past, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_fetched(301, raw_path="bronze/301.gz", raw_sha256="a" * 64, now=NOW)
        ops.mark_parsed(301, now=NOW)

        ops.enqueue(302, past, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_fetched(302, raw_path="bronze/302.gz", raw_sha256="a" * 64, now=NOW)
        ops.retry_parse(
            302,
            next_check_at=NOW + timedelta(minutes=10),
            error_code="parse_error",
            now=NOW,
        )

        ops.enqueue(303, past, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_fetched(303, raw_path="bronze/303.gz", raw_sha256="a" * 64, now=NOW)
        ops.fail_parse(303, error_code="parse_failed", now=NOW)

        ops.enqueue(304, past, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_retry(
            304,
            next_check_at=NOW + timedelta(hours=1),
            error_code="http_503",
            now=NOW,
        )

        ops.enqueue(305, past, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.reschedule_extra_time(305, next_check_at=NOW + timedelta(minutes=10), now=NOW)

        ops.enqueue(306, past, now=NOW)
        ops.claim_next_due(now=NOW)

        ops.enqueue(307, past, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_failed(307, error_code="blocked_403", now=NOW)

        ops.enqueue(308, past, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_match_timeout(308, now=NOW)

        ops.enqueue(309, past, now=NOW)
        ops.claim_next_due(now=NOW)
        ops.mark_failed(309, error_code="fetch_failed", now=NOW)
        ops.requeue(309, now=NOW)

        ops.reset_stale_leases(now=NOW + timedelta(minutes=11), stale_after_minutes=10)

        events = ops.list_events()
        assert detect_unexpected_match_job_transitions(events) == {}
        observed_pairs = {(event.old_status, event.new_status) for event in events}
        assert observed_pairs == set(declared_match_job_transition_pairs())
        assert len(DECLARED_MATCH_JOB_TRANSITIONS) == 12

        unexpected = detect_unexpected_match_job_transitions(
            [
                JobEvent(
                    event_id=1,
                    whoscored_match_id=1,
                    old_status="failed",
                    new_status="pending",
                    attempt=0,
                    error_code="not_manual_requeue",
                    created_at=to_iso(NOW),
                ),
                JobEvent(
                    event_id=2,
                    whoscored_match_id=1,
                    old_status="pending",
                    new_status="failed",
                    attempt=0,
                    error_code="illegal",
                    created_at=to_iso(NOW),
                ),
                JobEvent(
                    event_id=3,
                    whoscored_match_id=1,
                    old_status="in_progress",
                    new_status="pending",
                    attempt=1,
                    error_code=None,
                    created_at=to_iso(NOW),
                ),
            ]
        )
        assert set(unexpected) == {
            ("failed", "pending"),
            ("pending", "failed"),
            ("in_progress", "pending"),
        }

        ops.enqueue(310, past, now=NOW)
        with pytest.raises(ValueError, match="cannot fail from status 'pending'"):
            ops.mark_failed(310, error_code="illegal", now=NOW)
    finally:
        ops.close()


def test_duplicate_player_group_flags_all_mappings_and_metrics(tmp_path: Path) -> None:
    analytics = AnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        resolver = IdentityResolver(analytics)
        first = resolver.resolve_or_create_player_identity(
            source_system=SourceSystem.WHOSCORED,
            source_player_id=7,
            source_team_id=1,
            display_name="Ambig Player",
            now=NOW,
        )
        second = resolver.resolve_or_create_player_identity(
            source_system=SourceSystem.WHOSCORED,
            source_player_id=7,
            source_team_id=2,
            display_name="Ambig Player",
            now=NOW,
        )
        third = resolver.resolve_or_create_player_identity(
            source_system=SourceSystem.WHOSCORED,
            source_player_id=7,
            source_team_id=3,
            display_name="Ambig Player",
            now=NOW,
        )
        assert first.review_status == IdentityReviewStatus.RESOLVED
        assert second.review_status == IdentityReviewStatus.NEEDS_REVIEW
        assert third.review_status == IdentityReviewStatus.NEEDS_REVIEW
        rows = analytics.connection.execute(
            "SELECT source_team_id, review_status FROM player_source_key "
            "WHERE source_player_id = 7 ORDER BY source_team_id"
        ).fetchall()
        assert rows == [(1, "needs_review"), (2, "needs_review"), (3, "needs_review")]
        metrics = resolver.collect_identity_metrics()
        assert metrics.duplicate_source_player_id_group_count == 1
        assert metrics.player_mappings_needing_review_count == 3
        assert metrics.internal_player_count == 3
        assert len(resolver.list_player_mappings_needing_review()) == 3
    finally:
        analytics.close()


def test_retry_metrics_are_cumulative_across_rollbacks_and_requeue(tmp_path: Path) -> None:
    ops = OpsStore(tmp_path / "ops.sqlite3")
    analytics = AnalyticsStore(tmp_path / "analytics.duckdb")
    try:
        ops.enqueue(401, to_iso(NOW - timedelta(hours=2)), now=NOW)
        ops.claim_next_due(now=NOW)
        ops.reschedule_extra_time(401, next_check_at=NOW + timedelta(minutes=5), now=NOW)
        ops.claim_next_due(now=NOW + timedelta(minutes=6))
        ops.mark_failed(401, error_code="blocked_403", now=NOW + timedelta(minutes=6))
        ops.requeue(401, now=NOW + timedelta(minutes=7))
        assert ops.get_job(401).fetch_attempts == 0
        metrics = collect_essential_run_metrics(
            ops=ops,
            analytics=analytics,
            now=NOW + timedelta(minutes=8),
        )
        assert metrics.match_retry_attempts_total == 1
        assert metrics.match_parse_attempts_total == 0
    finally:
        analytics.close()
        ops.close()


def test_run_due_writes_essential_metrics_artifact_for_every_worker_run(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    ops = OpsStore(settings.ops_db)
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        inbox = tmp_path / "inbox"
        inbox.mkdir()
        payload = {
            "schema_version": 1,
            "whoscored_match_id": 501,
            "players": [
                {
                    "whoscored_player_id": 7,
                    "whoscored_team_id": 10,
                    "player_name": "Worker Player",
                    "shots": 2,
                }
            ],
        }
        (inbox / "501.json").write_text(json.dumps(payload), encoding="utf-8")
        ops.enqueue(501, to_iso(NOW - timedelta(hours=2)), now=NOW)
        outcomes = run_due(
            ops,
            analytics,
            settings,
            DirectoryFetcher(inbox),
            now=NOW,
            run_id="worker-run-1",
        )
        assert [outcome.action for outcome in outcomes] == ["parsed"]
        metrics_path = settings.run_metrics_path("worker-run-1")
        assert metrics_path.exists()
        metrics_payload = json.loads(metrics_path.read_text(encoding="utf-8"))
        assert set(metrics_payload) == set(ESSENTIAL_RUN_METRIC_KEYS)
        assert metrics_payload["run_id"] == "worker-run-1"
        assert metrics_payload["match_jobs_total"] == 1
        assert metrics_payload["match_jobs_by_explicit_state"] == {"parsed": 1}
        assert metrics_payload["player_match_rows"] == 1
        assert metrics_payload["unexpected_transition_counts"] == {}

        idle_outcomes = run_due(
            ops,
            analytics,
            settings,
            DirectoryFetcher(inbox),
            now=NOW + timedelta(minutes=1),
            run_id="worker-run-2",
        )
        assert idle_outcomes == []
        idle_metrics_path = settings.run_metrics_path("worker-run-2")
        assert idle_metrics_path.exists()
        idle_payload = json.loads(idle_metrics_path.read_text(encoding="utf-8"))
        assert idle_payload["run_id"] == "worker-run-2"
        assert idle_payload["match_jobs_total"] == 1
        assert idle_payload["match_jobs_by_explicit_state"] == {"parsed": 1}
    finally:
        analytics.close()
        ops.close()
