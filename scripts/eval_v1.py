#!/usr/bin/env python3
"""Deterministic V1 production evals with audit metrics and implicit-state detection.

Run with:
    uv run python scripts/eval_v1.py --out C:/Users/Viren/AppData/Local/Temp/opencode/v1_eval

The script creates fresh SQLite/DuckDB databases under ``--out`` (or a temp
directory), runs lifecycle, identity, analytics and metrics checks, and writes
``eval_report.json``. It exits non-zero if any eval fails.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from dataderby.analytics import AnalyticsStore
from dataderby.bronze import resolve_raw_path
from dataderby.capture import (
    CaptureFetcher,
    SeasonFeedRequest,
    StandingsCaptureRequest,
    capture_season_feed,
    capture_standings,
)
from dataderby.identity import (
    PROVIDER_PRIORITY,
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
from dataderby.ops import OpsStore
from dataderby.pipeline import DirectoryFetcher, FetchResult, process_one, run_due
from dataderby.settings import Settings
from dataderby.statecharts import (
    ImplicitMatchJobSubstate,
    MatchJobState,
    detect_implicit_match_job_states,
    detect_unexpected_match_job_transitions,
)
from dataderby.timeutil import to_iso
from dataderby.whoscored_feeds import build_team_stats_url
from dataderby.whoscored_parse import parse_live_match_html, parse_live_standings_html

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


@dataclass(frozen=True)
class EvalCheck:
    """One named eval check and its audit detail."""

    name: str
    passed: bool
    detail: str


def standings_payload() -> StandingsPayload:
    return StandingsPayload(
        schema_version=1,
        whoscored_competition_id=1,
        whoscored_season_id=2,
        snapshot_date=date(2026, 12, 23),
        rows=[
            StandingsRow(
                whoscored_team_id=team,
                team_name=f"Team {team}",
                rank=team,
                points=40 - team,
                played=16,
                won=10,
                drawn=3,
                lost=3,
                goals_for=30,
                goals_against=12,
                goal_difference=18,
                form="wwdwlw",
            )
            for team in range(1, 11)
        ],
    )


def run_lifecycle_scenario(ops: OpsStore) -> list[EvalCheck]:
    checks: list[EvalCheck] = []
    past_iso = to_iso(NOW - timedelta(hours=2))

    ops.enqueue(101, past_iso, now=NOW)
    ops.claim_next_due(now=NOW)
    ops.mark_fetched(101, raw_path="bronze/101.gz", raw_sha256="a" * 64, now=NOW)
    ops.mark_parsed(101, now=NOW)

    ops.enqueue(102, past_iso, now=NOW)
    ops.claim_next_due(now=NOW)
    ops.mark_retry(102, next_check_at=NOW + timedelta(hours=1), error_code="http_503", now=NOW)

    ops.enqueue(103, past_iso, now=NOW)
    ops.claim_next_due(now=NOW)
    ops.mark_fetched(103, raw_path="bronze/103.gz", raw_sha256="c" * 64, now=NOW)
    ops.fail_parse(103, error_code="parse_failed", now=NOW)

    ops.enqueue(105, past_iso, now=NOW)
    ops.claim_next_due(now=NOW)
    ops.mark_match_timeout(105, now=NOW)

    ops.enqueue(104, past_iso, now=NOW)
    ops.claim_next_due(now=NOW)
    ops.mark_fetched(104, raw_path="bronze/104.gz", raw_sha256="d" * 64, now=NOW)
    ops.retry_parse(
        104,
        next_check_at=NOW + timedelta(minutes=30),
        error_code="parse_error",
        now=NOW,
    )

    ops.enqueue(106, to_iso(NOW + timedelta(hours=3)), now=NOW)

    ops.enqueue(108, past_iso, now=NOW)
    ops.claim_next_due(now=NOW)

    ops.enqueue(107, past_iso, now=NOW)
    ops.claim_next_due(now=NOW + timedelta(minutes=10))

    ops.enqueue(111, past_iso, now=NOW)
    ops.claim_next_due(now=NOW + timedelta(minutes=10))
    ops.mark_failed(111, error_code="blocked_403", now=NOW + timedelta(minutes=10))

    ops.enqueue(110, past_iso, now=NOW)
    ops.claim_next_due(now=NOW + timedelta(minutes=10))
    ops.mark_fetched(
        110,
        raw_path="bronze/110.gz",
        raw_sha256="e" * 64,
        now=NOW + timedelta(minutes=10),
    )

    ops.enqueue(109, past_iso, now=NOW)

    events = ops.list_events()
    unexpected = detect_unexpected_match_job_transitions(events)
    checks.append(
        EvalCheck(
            name="statechart_declared_edges_only",
            passed=not unexpected,
            detail=f"unexpected_transitions={unexpected}",
        )
    )

    report = detect_implicit_match_job_states(
        ops.list_jobs(),
        events,
        now=NOW + timedelta(minutes=11),
        stale_lease_minutes=10,
    )
    by_match = {
        observation.whoscored_match_id: observation.implicit_substate
        for observation in report.observations
    }
    expected_states = {
        101: ImplicitMatchJobSubstate.PARSED_COMPLETE,
        102: ImplicitMatchJobSubstate.PENDING_SCHEDULED_FUTURE,
        103: ImplicitMatchJobSubstate.FAILED_AFTER_PARSE_ATTEMPTS,
        104: ImplicitMatchJobSubstate.FETCHED_PARSE_RETRY_SCHEDULED,
        105: ImplicitMatchJobSubstate.FAILED_MATCH_TIMEOUT,
        106: ImplicitMatchJobSubstate.PENDING_SCHEDULED_FUTURE,
        107: ImplicitMatchJobSubstate.IN_PROGRESS_ACTIVE_LEASE,
        108: ImplicitMatchJobSubstate.IN_PROGRESS_STALE_LEASE,
        109: ImplicitMatchJobSubstate.PENDING_DUE,
        110: ImplicitMatchJobSubstate.FETCHED_READY_TO_PARSE,
        111: ImplicitMatchJobSubstate.FAILED_AFTER_FETCH_ATTEMPTS,
    }
    checks.append(
        EvalCheck(
            name="implicit_statechart_detected",
            passed=by_match == expected_states and report.has_implicit_substates,
            detail=f"implicit_substate_counts={report.implicit_substate_counts}",
        )
    )
    checks.append(
        EvalCheck(
            name="declared_statechart_explicit",
            passed=report.declared_states == tuple(state.value for state in MatchJobState),
            detail=f"declared_states={report.declared_states}",
        )
    )
    return checks


def run_identity_scenario(analytics: AnalyticsStore) -> tuple[list[EvalCheck], IdentityResolver]:
    resolver = IdentityResolver(analytics)
    checks: list[EvalCheck] = []
    team_source = resolver.resolve_or_create_team_identity(
        source_system=SourceSystem.WHOSCORED,
        source_team_id=42,
        canonical_team_name="Arsenal",
        now=NOW,
    )
    team_repeat = resolver.resolve_or_create_team_identity(
        source_system=SourceSystem.WHOSCORED,
        source_team_id=42,
        canonical_team_name="Arsenal",
        now=NOW,
    )
    team_other_source = resolver.resolve_or_create_team_identity(
        source_system=SourceSystem.FOTMOB,
        source_team_id=42,
        canonical_team_name="Arsenal",
        now=NOW,
    )
    checks.append(
        EvalCheck(
            name="team_identity_multi_source_and_idempotent",
            passed=(
                team_source.source_was_created
                and not team_repeat.source_was_created
                and team_other_source.dataderby_team_id != team_source.dataderby_team_id
            ),
            detail=(
                f"whoscored_internal={team_source.dataderby_team_id}, "
                f"fotmob_internal={team_other_source.dataderby_team_id}"
            ),
        )
    )

    first = resolver.resolve_or_create_player_identity(
        source_system=SourceSystem.WHOSCORED,
        source_player_id=366116,
        source_team_id=31,
        display_name="Iliman Ndiaye",
        now=NOW,
    )
    duplicate_team = resolver.resolve_or_create_player_identity(
        source_system=SourceSystem.WHOSCORED,
        source_player_id=366116,
        source_team_id=167,
        display_name="Iliman Ndiaye",
        now=NOW,
    )
    repeat = resolver.resolve_or_create_player_identity(
        source_system=SourceSystem.WHOSCORED,
        source_player_id=366116,
        source_team_id=31,
        display_name="Iliman Ndiaye",
        now=NOW,
    )
    identity_metrics = resolver.collect_identity_metrics()
    checks.append(
        EvalCheck(
            name="duplicate_source_player_id_flagged_for_review",
            passed=(
                first.review_status == IdentityReviewStatus.RESOLVED
                and duplicate_team.review_status == IdentityReviewStatus.NEEDS_REVIEW
                and repeat.review_status == IdentityReviewStatus.NEEDS_REVIEW
                and first.dataderby_player_id != duplicate_team.dataderby_player_id
                and not repeat.source_was_created
                and repeat.dataderby_player_id == first.dataderby_player_id
                and identity_metrics.duplicate_source_player_id_group_count == 1
                and identity_metrics.player_mappings_needing_review_count == 2
            ),
            detail=f"identity_metrics={identity_metrics}",
        )
    )
    return checks, resolver


def run_analytics_scenario(
    analytics: AnalyticsStore, resolver: IdentityResolver
) -> list[EvalCheck]:
    checks: list[EvalCheck] = []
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
    first = analytics.upsert_match(match, raw_sha256="a" * 64, now=NOW)
    second = analytics.upsert_match(match, raw_sha256="a" * 64, now=NOW)
    match_rows = analytics.connection.execute(
        "SELECT whoscored_team_id, dataderby_team_id, dataderby_player_id "
        "FROM player_match_stats ORDER BY whoscored_team_id"
    ).fetchall()
    checks.append(
        EvalCheck(
            name="match_upsert_internal_ids_and_team_qualified_pk",
            passed=(
                first.player_rows == 2
                and second.player_rows == 2
                and len(match_rows) == 2
                and match_rows[0][1] != match_rows[1][1]
                and match_rows[0][2] != match_rows[1][2]
                and all(row[1] is not None and row[2] is not None for row in match_rows)
            ),
            detail=f"rows={match_rows}",
        )
    )

    standings = analytics.upsert_standings(standings_payload(), raw_sha256="b" * 64, now=NOW)
    standing_ids = analytics.connection.execute(
        "SELECT COUNT(*) FROM standings_snapshots WHERE dataderby_team_id IS NOT NULL"
    ).fetchone()
    checks.append(
        EvalCheck(
            name="standings_upsert_resolves_internal_team_ids",
            passed=standings.standings_rows == 10
            and standing_ids is not None
            and standing_ids[0] == 10,
            detail=f"standings_rows={standings.standings_rows}, resolved_ids={standing_ids}",
        )
    )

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
    team_count = analytics.upsert_team_season_stats(
        snapshot_date=date(2026, 12, 23),
        stage_id=25544,
        field="Overall",
        filter_key="against=0&incPens=1",
        named_state="all_for",
        rows=team_rows,
        raw_sha256="c" * 64,
        now=NOW,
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
    xg_count = analytics.upsert_player_season_stats(
        snapshot_date=date(2026, 12, 23),
        stage_id=25544,
        field="Overall",
        filter_key="against=0&incPens=1",
        named_state="all",
        rows=xg_rows,
        raw_sha256="d" * 64,
        now=NOW,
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
    summary_count = analytics.upsert_player_season_summary(
        snapshot_date=date(2026, 12, 23),
        stage_id=25544,
        field="Overall",
        rows=summary_rows,
        raw_sha256="e" * 64,
        now=NOW,
    )
    checks.append(
        EvalCheck(
            name="season_tables_team_qualified_and_internal_ids",
            passed=(
                team_count == 2
                and xg_count == 2
                and summary_count == 2
                and analytics.row_count("player_season_stats") == 2
                and analytics.row_count("player_season_summary") == 2
            ),
            detail=(
                f"team={team_count}, player_xg={xg_count}, summary={summary_count}, "
                f"db_counts={{player_season_stats:{analytics.row_count('player_season_stats')}, "
                f"player_season_summary:{analytics.row_count('player_season_summary')}}}"
            ),
        )
    )
    checks.append(
        EvalCheck(
            name="identity_internal_ids_are_populated",
            passed=all(row[1] is not None and row[2] is not None for row in match_rows)
            and resolver.collect_identity_metrics().internal_player_count >= 2,
            detail=f"identity_metrics={resolver.collect_identity_metrics()}",
        )
    )
    return checks


def run_worker_metrics_scenario(out_dir: Path) -> EvalCheck:
    settings = Settings(data_dir=out_dir / "worker_run")
    inbox = out_dir / "worker_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "whoscored_match_id": 900,
        "players": [
            {
                "whoscored_player_id": 700,
                "whoscored_team_id": 70,
                "player_name": "Worker Eval Player",
                "shots": 2,
                "xg": 0.2,
            }
        ],
    }
    (inbox / "900.json").write_text(json.dumps(payload), encoding="utf-8")
    ops = OpsStore(settings.ops_db)
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        ops.enqueue(900, to_iso(NOW - timedelta(hours=2)), now=NOW)
        outcomes = run_due(
            ops,
            analytics,
            settings,
            DirectoryFetcher(inbox),
            now=NOW,
            run_id="eval-worker-run",
        )
        metrics_path = settings.run_metrics_path("eval-worker-run")
        written = json.loads(metrics_path.read_text(encoding="utf-8"))
        passed = (
            [outcome.action for outcome in outcomes] == ["parsed"]
            and metrics_path.exists()
            and set(written) == set(ESSENTIAL_RUN_METRIC_KEYS)
            and written["run_id"] == "eval-worker-run"
            and written["match_jobs_total"] == 1
            and written["match_jobs_by_explicit_state"] == {"parsed": 1}
            and written["player_match_rows"] == 1
            and written["unexpected_transition_counts"] == {}
        )
        return EvalCheck(
            name="worker_run_emits_essential_metrics_artifact",
            passed=passed,
            detail=f"metrics_path={metrics_path}, run_id={written.get('run_id')}",
        )
    finally:
        analytics.close()
        ops.close()


def _eval_live_match_html() -> bytes:
    match_data = {
        "statusCode": 6,
        "periodCode": 7,
        "maxPeriod": 2,
        "ftScore": "2 : 1",
        "htScore": "1 : 0",
        "elapsed": "FT",
        "expandedMaxMinute": 103,
        "startDate": "2026-12-21",
        "startTime": "2026-12-21T20:00:00",
        "attendance": 40000,
        "venueName": "Stamford Bridge",
        "referee": {"officialId": 99, "name": "Referee One"},
        "home": {
            "teamId": 15,
            "name": "Chelsea",
            "managerName": "Home Manager",
            "formations": [{"formationName": "4-2-3-1"}],
            "players": [
                {
                    "playerId": 102248,
                    "name": "Keeper",
                    "shirtNo": 1,
                    "position": "GK",
                    "isFirstEleven": True,
                    "stats": {"passesTotal": {"1": 5}},
                },
                {
                    "playerId": 102249,
                    "name": "Shooter",
                    "shirtNo": 9,
                    "position": "FW",
                    "isFirstEleven": True,
                    "stats": {
                        "shotsTotal": {"1": 2, "45": 1},
                        "passesTotal": {"1": 10},
                        "passesAccurate": {"1": 8},
                        "possession": {"1": 4},
                    },
                },
            ],
        },
        "away": {
            "teamId": 4,
            "name": "Aston Villa",
            "managerName": "Away Manager",
            "formations": [{"formationName": "4-4-2"}],
            "players": [
                {
                    "playerId": 200001,
                    "name": "Away One",
                    "shirtNo": 10,
                    "position": "MF",
                    "isFirstEleven": True,
                    "stats": {"shotsTotal": {"10": 1}},
                },
                {
                    "playerId": 200002,
                    "name": "Away Bench",
                    "shirtNo": 20,
                    "position": "FW",
                    "stats": {},
                },
            ],
        },
        "events": [
            {
                "id": 1,
                "eventId": 101,
                "minute": 10,
                "expandedMinute": 10,
                "second": 0,
                "teamId": 15,
                "playerId": 102249,
                "relatedPlayerId": 102248,
                "type": {"displayName": "Goal"},
                "outcomeType": {"displayName": "Successful"},
                "isGoal": True,
                "isShot": True,
                "x": 0.8,
                "y": 0.4,
            },
            {
                "id": 2,
                "eventId": 102,
                "minute": 12,
                "expandedMinute": 12,
                "second": 0,
                "teamId": 4,
                "playerId": 200001,
                "type": {"displayName": "Card"},
                "cardType": {"displayName": "Yellow"},
            },
        ],
    }
    return (
        "<!doctype html><html><body><script>window.matchCentreData : "
        + json.dumps(match_data)
        + ";</script></body></html>"
    ).encode("utf-8")


def run_live_match_parser_scenario(out_dir: Path) -> EvalCheck:
    settings = Settings(data_dir=out_dir / "live_parser_run")
    html = _eval_live_match_html()
    parsed_payload = parse_live_match_html(html, expected_match_id=1983703)
    ops = OpsStore(settings.ops_db)
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        ops.enqueue(1983703, to_iso(NOW - timedelta(hours=2)), now=NOW)
        outcome = process_one(
            ops,
            analytics,
            settings,
            lambda job: FetchResult(kind="valid", payload=html, payload_format="html"),
            now=NOW,
        )
        job = ops.get_job(1983703)
        assert job.raw_path is not None
        stored = resolve_raw_path(settings.data_dir, job.raw_path).read_bytes()
        shots_row = analytics.connection.execute(
            "SELECT shots FROM player_match_stats WHERE whoscored_player_id = 102249"
        ).fetchone()
        passed = (
            outcome is not None
            and outcome.action == "parsed"
            and len(parsed_payload.players) == 4
            and job.status == "parsed"
            and job.raw_path.endswith(".html.gz")
            and gzip.decompress(stored) == html
            and analytics.row_count("player_match_stats") == 4
            and analytics.row_count("match_details") == 1
            and analytics.row_count("match_events") == 2
            and analytics.row_count("player_match_centre_stats") == 4
            and shots_row is not None
            and shots_row[0] == 3
        )
        return EvalCheck(
            name="live_match_html_parser_and_gzip_replay",
            passed=passed,
            detail=(
                f"players={len(parsed_payload.players)}, raw_path={job.raw_path}, "
                f"fact_rows={analytics.row_count('player_match_stats')}, "
                f"details={analytics.row_count('match_details')}, "
                f"events={analytics.row_count('match_events')}, "
                f"centre_rows={analytics.row_count('player_match_centre_stats')}"
            ),
        )
    finally:
        analytics.close()
        ops.close()


def _eval_standings_html() -> bytes:
    rows: list[str] = []
    for index in range(1, 11):
        rows.append(
            f'<tr data-team-id="{100 + index}"><td class="team">'
            f'<span class="box">{index}</span><a class="team-link">Team {index}</a></td>'
            f'<td class="p">{16 - index}</td><td class="w">10</td><td class="d">3</td>'
            f'<td class="l">3</td><td class="gf">30</td><td class="ga">12</td>'
            f'<td class="gd">18</td><td class="pts">{40 - index}</td>'
            f'<td class="form"><a class="form">W</a><a class="form">D</a>'
            f'<a class="form">L</a><a class="form">W</a><a class="form">W</a></td></tr>'
        )
    return (
        '<html><body><table id="standings-25544-grid">'
        "<thead><tr><th>Pos</th><th>Team</th><th>P</th></tr></thead>"
        f'<tbody id="standings-25544-content">{"".join(rows)}</tbody>'
        "</table></body></html>"
    ).encode()


def _eval_team_xg_feed() -> bytes:
    return json.dumps(
        {
            "teamTableStats": [
                {
                    "teamId": 101,
                    "teamName": "Team 101",
                    "matchesPlayed": 16,
                    "xG": 30.5,
                    "xGPerMatch": 1.90625,
                },
                {
                    "teamId": 102,
                    "teamName": "Team 102",
                    "matchesPlayed": 16,
                    "xG": 28.25,
                    "xGPerMatch": 1.765625,
                },
            ]
        }
    ).encode("utf-8")


class EvalCaptureFetcher:
    """Scripted offline CaptureFetcher for deterministic capture evals."""

    def __init__(
        self,
        *,
        pages: dict[str, tuple[int | None, bytes]] | None = None,
        feeds: dict[str, tuple[int | None, bytes]] | None = None,
        forbidden: bool = False,
    ) -> None:
        self.pages = pages or {}
        self.feeds = feeds or {}
        self.forbidden = forbidden
        self.page_calls: list[str] = []
        self.feed_calls: list[str] = []

    def capture_page_html(
        self, url: str, *, dom_selector: str | None = None
    ) -> tuple[int | None, bytes]:
        self.page_calls.append(url)
        if self.forbidden:
            raise AssertionError(f"unexpected page fetch during Bronze resume: {url}")
        _ = dom_selector
        return self.pages[url]

    def fetch_feed_bytes(self, url: str) -> tuple[int | None, bytes]:
        self.feed_calls.append(url)
        if self.forbidden:
            raise AssertionError(f"unexpected feed fetch during Bronze resume: {url}")
        return self.feeds[url]


def run_standings_capture_scenario(out_dir: Path) -> EvalCheck:
    settings = Settings(data_dir=out_dir / "standings_capture_run")
    url = (
        "https://www.whoscored.com/regions/252/tournaments/2/seasons/11141/"
        "stages/25544/show/england-premier-league-2026-2027"
    )
    raw_html = _eval_standings_html()
    fetcher: CaptureFetcher = EvalCaptureFetcher(pages={url: (200, raw_html)})
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        result = capture_standings(
            settings=settings,
            analytics=analytics,
            fetcher=fetcher,
            request=StandingsCaptureRequest(
                url=url,
                stage_id=25544,
                competition_id=2,
                season_id=11141,
                snapshot_date=date(2026, 12, 23),
            ),
            now=NOW,
        )
        raw_file = resolve_raw_path(settings.data_dir, result.raw_path)
        stored = raw_file.read_bytes() if raw_file.exists() else b""
        decompressed = gzip.decompress(stored) if stored else b""
        bronze_dir = settings.data_dir / "bronze"
        bronze_files = sorted(bronze_dir.rglob("*.gz")) if bronze_dir.exists() else []
        page_calls = fetcher.page_calls if isinstance(fetcher, EvalCaptureFetcher) else []
        db_rows = analytics.row_count("standings_snapshots")
        passed = (
            result.standings_rows == 10
            and result.table_id == "standings-25544-grid"
            and db_rows == 10
            and len(bronze_files) == 1
            and raw_file.exists()
            and raw_file.suffix == ".gz"
            and decompressed == raw_html
            and result.raw_sha256 == hashlib.sha256(stored).hexdigest()
            and page_calls == [url]
        )
        return EvalCheck(
            name="standings_capture_bronze_and_upsert",
            passed=passed,
            detail=(
                f"rows={result.standings_rows}, db_rows={db_rows}, "
                f"bronze={result.raw_path}, bronze_files={len(bronze_files)}, "
                f"table={result.table_id}"
            ),
        )
    finally:
        analytics.close()


def run_season_feed_capture_scenario(out_dir: Path) -> EvalCheck:
    settings = Settings(data_dir=out_dir / "season_feed_capture_run")
    feed_url = build_team_stats_url(
        {"field": "Overall", "incPens": "true", "against": "false"},
        stage_id=25544,
    )
    raw_feed = _eval_team_xg_feed()
    request = SeasonFeedRequest(
        stage_id=25544,
        snapshot_date=date(2026, 12, 23),
        feed_kind="team_xg",
        field="Overall",
        filter_key="against=0&incPens=1",
        named_state="all",
        url=feed_url,
    )
    ops = OpsStore(settings.ops_db)
    ops.close()
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        first_fetcher: CaptureFetcher = EvalCaptureFetcher(feeds={feed_url: (200, raw_feed)})
        first = capture_season_feed(
            settings=settings,
            analytics=analytics,
            fetcher=first_fetcher,
            request=request,
            now=NOW,
        )
        raw_file = resolve_raw_path(settings.data_dir, first.raw_path)
        stored = raw_file.read_bytes() if raw_file.exists() else b""
        bronze_dir = settings.data_dir / "bronze"
        bronze_files = sorted(bronze_dir.rglob("*.gz")) if bronze_dir.exists() else []
        db_rows_first = analytics.row_count("team_season_stats")

        replay_fetcher = EvalCaptureFetcher(forbidden=True)
        replay_error = ""
        replay = None
        try:
            replay = capture_season_feed(
                settings=settings,
                analytics=analytics,
                fetcher=replay_fetcher,
                request=request,
                now=NOW + timedelta(minutes=5),
            )
        except AssertionError as exc:
            replay_error = str(exc)

        db_rows_after = analytics.row_count("team_season_stats")
        bronze_after = sorted(bronze_dir.rglob("*.gz")) if bronze_dir.exists() else []
        first_calls = (
            first_fetcher.feed_calls if isinstance(first_fetcher, EvalCaptureFetcher) else []
        )
        passed = (
            replay is not None
            and first.rows_upserted == 2
            and not first.resumed_from_bronze
            and replay.rows_upserted == 2
            and replay.resumed_from_bronze is True
            and first_calls == [feed_url]
            and replay_fetcher.feed_calls == []
            and replay_fetcher.page_calls == []
            and db_rows_first == 2
            and db_rows_after == 2
            and raw_file.exists()
            and raw_file.suffix == ".gz"
            and stored != b""
            and gzip.decompress(stored) == raw_feed
            and len(bronze_files) == 1
            and len(bronze_after) == 1
            and first.raw_sha256 == hashlib.sha256(stored).hexdigest()
            and replay.raw_path == first.raw_path
        )
        return EvalCheck(
            name="season_feed_checkpoint_resume",
            passed=passed,
            detail=(
                f"first_rows={first.rows_upserted}, "
                f"resumed={replay.resumed_from_bronze if replay else None}, "
                f"replay_rows={replay.rows_upserted if replay else None}, "
                f"feed_calls_first={len(first_calls)}, "
                f"feed_calls_replay={len(replay_fetcher.feed_calls)}, "
                f"db_rows_first={db_rows_first}, db_rows_after={db_rows_after}, "
                f"bronze_files={len(bronze_files)}/{len(bronze_after)}, "
                f"bronze={first.raw_path}, error={replay_error!r}"
            ),
        )
    finally:
        analytics.close()


def run_live_standings_priority_scenario() -> EvalCheck:
    raw = _eval_standings_html()
    result = parse_live_standings_html(
        raw,
        stage_id=25544,
        competition_id=2,
        season_id=11141,
        snapshot_date=date(2026, 12, 23),
    )
    first = result.payload.rows[0]
    priority_matches = PROVIDER_PRIORITY == (
        SourceSystem.WHOSCORED,
        SourceSystem.FOTMOB,
        SourceSystem.SOFASCORE,
    )
    return EvalCheck(
        name="live_standings_dom_parser_and_provider_priority",
        passed=(
            result.table_id == "standings-25544-grid"
            and result.row_count == 10
            and first.whoscored_team_id == 101
            and first.points == 39
            and first.form == "w d l w w"
            and priority_matches
        ),
        detail=(
            f"rows={result.row_count}, table={result.table_id}, "
            f"priority={[source.value for source in PROVIDER_PRIORITY]}"
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(r"C:\Users\Viren\AppData\Local\Temp\opencode\v1_eval"),
    )
    args = parser.parse_args(argv)
    out_dir = args.out.expanduser().resolve()
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    ops = OpsStore(out_dir / "ops.sqlite3")
    analytics = AnalyticsStore(out_dir / "analytics.duckdb")
    try:
        checks = run_lifecycle_scenario(ops)
        identity_checks, resolver = run_identity_scenario(analytics)
        checks.extend(identity_checks)
        checks.extend(run_analytics_scenario(analytics, resolver))
        metrics = collect_essential_run_metrics(
            ops=ops,
            analytics=analytics,
            now=NOW + timedelta(minutes=11),
            stale_lease_minutes=10,
            run_id="eval-v1",
        )
        metric_payload = metrics.to_dict()
        expected_jobs_by_state = {
            "failed": 3,
            "fetched": 2,
            "in_progress": 2,
            "parsed": 1,
            "pending": 3,
        }
        checks.append(
            EvalCheck(
                name="essential_run_metrics_complete",
                passed=(
                    set(metric_payload) == set(ESSENTIAL_RUN_METRIC_KEYS)
                    and metrics.run_id == "eval-v1"
                    and metrics.match_jobs_total == 11
                    and metrics.match_jobs_by_explicit_state == expected_jobs_by_state
                    and metrics.match_job_events_total == 30
                    and metrics.match_retry_attempts_total == 1
                    and metrics.match_parse_attempts_total == 2
                    and metrics.unexpected_transition_counts == {}
                    and metrics.internal_team_count == 18
                    and metrics.internal_player_count == 6
                    and metrics.team_source_key_count == 18
                    and metrics.player_source_key_count == 6
                    and metrics.player_mappings_needing_review_count == 4
                    and metrics.duplicate_source_player_id_group_count == 2
                    and metrics.player_match_rows == 2
                    and metrics.standings_rows == 10
                    and metrics.team_season_rows == 2
                    and metrics.player_season_rows == 2
                    and metrics.player_season_summary_rows == 2
                ),
                detail=json.dumps(metric_payload, sort_keys=True, default=str),
            )
        )
        checks.append(run_worker_metrics_scenario(out_dir))
        checks.append(run_live_match_parser_scenario(out_dir))
        checks.append(run_live_standings_priority_scenario())
        checks.append(run_standings_capture_scenario(out_dir))
        checks.append(run_season_feed_capture_scenario(out_dir))
        implicit_report = detect_implicit_match_job_states(
            ops.list_jobs(),
            ops.list_events(),
            now=NOW + timedelta(minutes=11),
            stale_lease_minutes=10,
        )
        report = {
            "eval_schema_version": "1",
            "run_at_utc": to_iso(NOW),
            "all_passed": all(check.passed for check in checks),
            "checks": [
                {"name": check.name, "passed": check.passed, "detail": check.detail}
                for check in checks
            ],
            "essential_metrics": metric_payload,
            "implicit_statechart": implicit_report.to_dict(),
        }
        report_path = out_dir / "eval_report.json"
        report_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
        )
    finally:
        analytics.close()
        ops.close()

    for check in checks:
        print(f"{'PASS' if check.passed else 'FAIL'} {check.name}: {check.detail}")
    print(f"all_passed={report['all_passed']} report={report_path}")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
