"""Offline tests for live WhoScored parsers, fetcher classification and replay."""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from dataderby.analytics import AnalyticsStore
from dataderby.bronze import land_gzip_raw, resolve_raw_path
from dataderby.cli import main
from dataderby.identity import PROVIDER_PRIORITY, SourceSystem
from dataderby.live_fetch import (
    LiveFetcherConfig,
    classify_match_page_response,
    detect_gate,
    parse_retry_after_seconds,
)
from dataderby.models import MatchPayload, StandingsPayload
from dataderby.ops import OpsStore
from dataderby.pipeline import FetchResult, process_one
from dataderby.settings import Settings
from dataderby.timeutil import to_iso
from dataderby.whoscored_match import parse_live_match_page
from dataderby.whoscored_parse import (
    MatchCentreDataError,
    extract_match_centre_data,
    parse_live_match_html,
    parse_live_standings_html,
    parse_match_status,
)

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


def _match_data(*, status_code: int = 6, extra_minute: int = 103) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "periodCode": 7 if status_code == 6 else 3,
        "maxPeriod": 2,
        "ftScore": "2 : 1",
        "htScore": "1 : 0",
        "elapsed": "FT" if status_code == 6 else "45",
        "expandedMaxMinute": extra_minute,
        "maxMinute": extra_minute,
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
                    "name": "Keeper {odd} name",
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
                        "shotsOnTarget": {"1": 2, "45": 1},
                        "passesTotal": {"1": 10},
                        "passesAccurate": {"1": 8},
                        "passesKey": {"1": 2},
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
                    "stats": {
                        "shotsTotal": {"10": 1},
                        "tacklesTotal": {"10": 4},
                        "tackleSuccessful": {"10": 3},
                    },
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
                "id": 101,
                "eventId": 1,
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
                "id": 102,
                "eventId": 2,
                "minute": 12,
                "expandedMinute": 12,
                "second": 0,
                "teamId": 4,
                "playerId": 200001,
                "type": {"displayName": "Card"},
                "cardType": {"displayName": "Yellow"},
            },
            {
                "id": 103,
                "eventId": 3,
                "minute": 60,
                "expandedMinute": 60,
                "second": 0,
                "teamId": 4,
                "playerId": 200002,
                "type": {"displayName": "SubstitutionOn"},
            },
        ],
    }


def _match_html(match_data: dict[str, Any] | None = None) -> bytes:
    data = match_data if match_data is not None else _match_data()
    return (
        "<!doctype html><html><head><title>Live</title></head><body><script>"
        "window.matchCentreData : "
        + json.dumps(data, ensure_ascii=False)
        + ";</script></body></html>"
    ).encode("utf-8")


def _standings_html(*, stage_id: int = 25544, rows: int = 10) -> bytes:
    row_html = []
    for index in range(1, rows + 1):
        row_html.append(
            f'<tr data-team-id="{100 + index}">'
            f'<td class="team"><span class="box">{index}</span>'
            f'<a class="team-link">Team {index}</a></td>'
            f'<td class="p">{16 - index}</td><td class="w">10</td><td class="d">3</td>'
            f'<td class="l">3</td><td class="gf">30</td><td class="ga">12</td>'
            f'<td class="gd">18</td><td class="pts">{40 - index}</td>'
            f'<td class="form"><a class="form">W</a><a class="form">D</a>'
            f'<a class="form">L</a><a class="form">W</a><a class="form">W</a></td></tr>'
        )
    return (
        f'<html><body><table id="standings-{stage_id}-grid">'
        f"<thead><tr><th>Pos</th><th>Team</th><th>P</th></tr></thead>"
        f'<tbody id="standings-{stage_id}-content">{"".join(row_html)}</tbody>'
        "</table></body></html>"
    ).encode()


def test_extract_match_centre_data_handles_nested_braces_and_missing_marker() -> None:
    raw = _match_html()
    data = extract_match_centre_data(raw)
    assert data["home"]["teamId"] == 15
    assert data["home"]["players"][0]["name"] == "Keeper {odd} name"
    with pytest.raises(MatchCentreDataError, match="marker not found"):
        extract_match_centre_data(b"<html>no data</html>")
    with pytest.raises(MatchCentreDataError, match="not an object"):
        extract_match_centre_data(b"<script>matchCentreData: null;</script>")
    with pytest.raises(MatchCentreDataError, match="unterminated"):
        extract_match_centre_data(b'<script>matchCentreData: {"a": 1')


def test_parse_live_match_html_maps_players_and_rejects_unfinished() -> None:
    payload = parse_live_match_html(_match_html(), expected_match_id=1983703)
    assert isinstance(payload, MatchPayload)
    assert payload.whoscored_match_id == 1983703
    assert len(payload.players) == 4
    by_id = {row.whoscored_player_id: row for row in payload.players}
    assert by_id[102248].whoscored_team_id == 15
    assert by_id[102248].shots is None
    assert by_id[102249].shots == 3
    assert by_id[200001].whoscored_team_id == 4
    assert by_id[200001].shots == 1
    assert by_id[200002].shots is None

    unfinished = _match_html(_match_data(status_code=3, extra_minute=95))
    with pytest.raises(ValueError, match="not full-time"):
        parse_live_match_html(unfinished, expected_match_id=1983703)
    status = parse_match_status(_match_data(status_code=3, extra_minute=95))
    assert not status.is_finished
    assert status.extra_minutes == 5

    rich = parse_live_match_page(_match_html(), expected_match_id=1983703)
    assert rich.details.home_team_name == "Chelsea"
    assert rich.details.away_team_name == "Aston Villa"
    assert rich.details.ft_score == "2 : 1"
    assert rich.details.kickoff_utc == "2026-12-21T20:00:00Z"
    assert rich.details.venue_name == "Stamford Bridge"
    assert rich.details.whoscored_referee_id == 99
    assert rich.details.home_formation == "4-2-3-1"
    assert len(rich.events) == 3
    goal_event = rich.events[0]
    assert goal_event.event_type == "Goal"
    assert goal_event.is_goal is True
    assert goal_event.whoscored_player_id == 102249
    assert goal_event.related_whoscored_player_id == 102248
    stats_by_id = {line.whoscored_player_id: line for line in rich.player_stats}
    shooter = stats_by_id[102249]
    assert shooter.goals == 1
    assert shooter.minutes_played == 90
    assert shooter.appeared is True
    assert shooter.additive_stats["shots_total"] == 3
    assert shooter.additive_stats["shots_on_target"] == 3
    assert shooter.additive_stats["passes_total"] == 10
    assert shooter.additive_stats["passes_accurate"] == 8
    assert shooter.ratio_stats["pass_success_pct"] == 80.0
    assert shooter.possession_count == 4
    assert stats_by_id[102248].assists == 1
    assert stats_by_id[200001].yellow_cards == 1
    assert stats_by_id[200002].minutes_played == 30
    assert stats_by_id[200002].is_starter is False


def test_parse_live_match_html_rejects_duplicate_player_ids() -> None:
    data = _match_data()
    data["away"]["players"][0]["playerId"] = 102249
    with pytest.raises(ValueError, match="duplicate playerId"):
        parse_live_match_html(_match_html(data), expected_match_id=1983703)


def test_parse_live_standings_html_returns_team_qualified_payload() -> None:
    result = parse_live_standings_html(
        _standings_html(),
        stage_id=25544,
        competition_id=2,
        season_id=11141,
        snapshot_date=date(2026, 12, 23),
    )
    assert isinstance(result.payload, StandingsPayload)
    assert result.table_id == "standings-25544-grid"
    assert result.tbody_ids == ("standings-25544-content",)
    assert result.row_count == 10
    assert result.header_cells == ("Pos", "Team", "P")
    first = result.payload.rows[0]
    assert first.whoscored_team_id == 101
    assert first.team_name == "Team 1"
    assert first.rank == 1
    assert first.points == 39
    assert first.form == "w d l w w"
    with pytest.raises(ValueError, match="missing standings-999-grid"):
        parse_live_standings_html(
            _standings_html(),
            stage_id=999,
            competition_id=2,
            season_id=11141,
            snapshot_date=date(2026, 12, 23),
        )


def test_classify_match_page_response_contract() -> None:
    html = _match_html()
    valid = classify_match_page_response(200, html, expected_match_id=1983703, now=NOW)
    assert valid.kind == "valid"
    assert valid.payload_format == "html"
    assert valid.payload == html

    forbidden = classify_match_page_response(403, b"", expected_match_id=1983703, now=NOW)
    assert forbidden.kind == "failed" and forbidden.error_code == "gate_403"

    rate_limited = classify_match_page_response(
        429,
        b"",
        expected_match_id=1983703,
        now=NOW,
        retry_after_seconds=120,
    )
    assert rate_limited.kind == "retryable"
    assert rate_limited.error_code == "http_429"
    assert rate_limited.next_check_at == NOW + timedelta(seconds=60)

    gate = classify_match_page_response(
        200,
        b"<html>Checking your browser</html>",
        expected_match_id=1983703,
        now=NOW,
    )
    assert gate.kind == "retryable" and gate.error_code == "gate_page"

    server_error = classify_match_page_response(503, b"", expected_match_id=1983703, now=NOW)
    assert server_error.kind == "retryable" and server_error.error_code == "http_503"

    not_found = classify_match_page_response(404, b"", expected_match_id=1983703, now=NOW)
    assert not_found.kind == "failed" and not_found.error_code == "http_404"

    drift = classify_match_page_response(
        200, b"<html>no embedded data</html>", expected_match_id=1983703, now=NOW
    )
    assert drift.kind == "failed" and drift.error_code == "schema_drift"

    unfinished = classify_match_page_response(
        200,
        _match_html(_match_data(status_code=3, extra_minute=96)),
        expected_match_id=1983703,
        now=NOW,
    )
    assert unfinished.kind == "not_finished"
    assert unfinished.extra_minutes == 6


def test_gate_and_retry_after_helpers() -> None:
    assert parse_retry_after_seconds("15") == 15
    assert parse_retry_after_seconds("") is None
    assert parse_retry_after_seconds(None) is None
    assert parse_retry_after_seconds("soon") is None
    with pytest.raises(Exception, match="HTTP 403"):
        detect_gate(403, b"")
    with pytest.raises(Exception, match="gate marker"):
        detect_gate(200, b"captcha challenge")
    detect_gate(200, _match_html())


def test_live_fetcher_config_defaults_are_explicit() -> None:
    config = LiveFetcherConfig()
    assert config.pause_seconds == 4.5
    assert config.navigation_timeout_ms == 60_000
    assert config.headless is False
    assert config.edge_path.name == "msedge.exe"


def test_provider_priority_is_explicitly_declared() -> None:
    assert PROVIDER_PRIORITY == (
        SourceSystem.WHOSCORED,
        SourceSystem.FOTMOB,
        SourceSystem.SOFASCORE,
    )


def test_pipeline_lands_live_html_gzip_and_resumes_parse_without_refetch(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    ops = OpsStore(settings.ops_db)
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        html = _match_html()
        ops.enqueue(1983703, to_iso(NOW - timedelta(hours=2)), now=NOW)
        outcome = process_one(
            ops,
            analytics,
            settings,
            lambda job: FetchResult(kind="valid", payload=html, payload_format="html"),
            now=NOW,
        )
        assert outcome is not None and outcome.action == "parsed"
        job = ops.get_job(1983703)
        assert job.status == "parsed"
        assert job.raw_path is not None and job.raw_path.endswith(".html.gz")
        raw_file = resolve_raw_path(settings.data_dir, job.raw_path)
        stored = raw_file.read_bytes()
        assert job.raw_sha256 == hashlib.sha256(stored).hexdigest()
        assert gzip.decompress(stored) == html
        assert analytics.row_count("player_match_stats") == 4
        shots = analytics.connection.execute(
            "SELECT shots FROM player_match_stats WHERE whoscored_player_id = 102249"
        ).fetchone()
        assert shots is not None and shots[0] == 3
        assert analytics.row_count("match_details") == 1
        assert analytics.row_count("match_events") == 3
        assert analytics.row_count("player_match_centre_stats") == 4
        details_row = analytics.connection.execute(
            "SELECT home_team_name, away_team_name, venue_name FROM match_details"
        ).fetchone()
        assert details_row == ("Chelsea", "Aston Villa", "Stamford Bridge")
        event_row = analytics.connection.execute(
            "SELECT event_type, is_goal FROM match_events WHERE whoscored_event_id = 101"
        ).fetchone()
        assert event_row == ("Goal", True)
        wide_row = analytics.connection.execute(
            "SELECT goals, assists, passes_total, pass_success_pct, shots_total "
            "FROM player_match_centre_stats WHERE whoscored_player_id = 102249"
        ).fetchone()
        assert wide_row == (1, 0, 10, 80.0, 3)

        # Crash after Bronze landing: a fetched job must parse raw HTML, not refetch.
        ops.enqueue(1983704, to_iso(NOW - timedelta(hours=2)), now=NOW)
        assert ops.claim_next_due(now=NOW) is not None

        def validator(raw: bytes) -> None:
            parse_live_match_html(raw, expected_match_id=1983704)

        artifact = land_gzip_raw(
            settings.data_dir,
            1983704,
            html,
            captured_at=NOW,
            validator=validator,
        )
        ops.mark_fetched(
            1983704,
            raw_path=artifact.relative_path,
            raw_sha256=artifact.sha256,
            now=NOW,
        )

        def must_not_fetch(job: object) -> FetchResult:
            raise AssertionError("fetched live job must parse raw HTML without refetch")

        resumed = process_one(
            ops,
            analytics,
            settings,
            must_not_fetch,
            now=NOW + timedelta(seconds=1),
        )
        assert resumed is not None and resumed.action == "parsed"
        assert analytics.row_count("player_match_stats") == 8
        assert analytics.row_count("match_details") == 2
        assert analytics.row_count("match_events") == 6
        assert analytics.row_count("player_match_centre_stats") == 8
    finally:
        analytics.close()
        ops.close()


def test_pipeline_rejects_invalid_live_html_before_landing(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    ops = OpsStore(settings.ops_db)
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        ops.enqueue(1983705, to_iso(NOW - timedelta(hours=2)), now=NOW)
        outcome = process_one(
            ops,
            analytics,
            settings,
            lambda job: FetchResult(
                kind="valid", payload=b"<html>not a match page</html>", payload_format="html"
            ),
            now=NOW,
        )
        assert outcome is not None
        assert outcome.action == "failed"
        assert outcome.error_code == "invalid_payload"
        assert ops.get_job(1983705).status == "failed"
        assert not settings.bronze_dir.exists()
        assert analytics.row_count("player_match_stats") == 0
    finally:
        analytics.close()
        ops.close()


def test_cli_process_live_wires_fake_fetcher_and_writes_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    html = _match_html()

    class FakeLiveFetcher:
        def __init__(self, config: LiveFetcherConfig | None = None) -> None:
            self.config = config
            self.closed = False

        def __call__(self, job: Any) -> FetchResult:
            return FetchResult(kind="valid", payload=html, payload_format="html")

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("dataderby.cli.LiveWhoScoredFetcher", FakeLiveFetcher)
    assert main(["--data-dir", str(data_dir), "init"]) == 0
    assert (
        main(
            [
                "--data-dir",
                str(data_dir),
                "enqueue",
                "--match-id",
                "1983703",
                "--kickoff-time",
                "2026-12-20T08:00:00Z",
            ]
        )
        == 0
    )
    code = main(["--data-dir", str(data_dir), "process", "--live"])
    assert code == 0
    out = capsys.readouterr().out
    assert "processed: 1" in out
    assert "metrics:" in out
    assert main(["--data-dir", str(data_dir), "status", "--json"]) == 0
    status_output = capsys.readouterr().out
    status_payload = json.loads(status_output[status_output.index("{") :])
    assert status_payload["counts"] == {"parsed": 1}
