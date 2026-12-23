"""Offline tests for monthly WhoScored fixture discovery and CLI enqueueing."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from dataderby.cli import main
from dataderby.live_fetch import LiveFetcherConfig
from dataderby.ops import OpsStore
from dataderby.settings import Settings
from dataderby.whoscored_parse import FixtureMatch, parse_finished_fixtures_for_month

FIXTURES_URL = (
    "https://www.whoscored.com/regions/206/tournaments/4/seasons/11213/"
    "stages/25662/show/spain-laliga-2026-2027"
)


def _fixtures_json_html(matches: list[dict[str, Any]]) -> bytes:
    payload = {"tournaments": [{"tournamentId": 4, "matches": matches}]}
    body = json.dumps(payload)
    return (
        '<html><body><script type="application/json" '
        'data-hypernova-key="tournamentfixtures" data-hypernova-id="abc">'
        f"<!--{body}--></script></body></html>"
    ).encode()


def _json_match(
    match_id: int,
    *,
    start_time_utc: str | None,
    home: str,
    away: str,
    home_score: int | None,
    away_score: int | None,
    elapsed: str | None = "FT",
    status: int = 6,
    start_time: str | None = None,
) -> dict[str, Any]:
    match: dict[str, Any] = {
        "id": match_id,
        "status": status,
        "elapsed": elapsed,
        "homeTeamName": home,
        "awayTeamName": away,
        "homeScore": home_score,
        "awayScore": away_score,
    }
    if start_time_utc is not None:
        match["startTimeUtc"] = start_time_utc
    if start_time is not None:
        match["startTime"] = start_time
    return match


def _anchor_match_html(
    *,
    match_id: int,
    score_html: str,
    home: str,
    away: str,
    finished: bool,
) -> str:
    status_class = "Match-module_FT__x" if finished else "Match-module_NS__x"
    status_text = "FT" if finished else "NS"
    return (
        '<div class="Match-module_match__x">'
        f'<div class="Match-module_left__x"><span class="{status_class}">'
        f"{status_text}</span></div>"
        '<div class="Match-module_scoreBoard__x">'
        '<div class="Match-module_scores__x">'
        f'<a id="scoresBtn-{match_id}" class="Match-module_score__x" '
        f'href="/matches/{match_id}/live/test">{score_html}</a>'
        "</div>"
        '<div class="Match-module_teams__x">'
        '<div class="Match-module_teamName__x">'
        f'<a href="/teams/1/show/home" class="Match-module_teamNameText__x">{home}</a>'
        "</div>"
        '<div class="Match-module_teamName__x">'
        f'<a href="/teams/2/show/away" class="Match-module_teamNameText__x">{away}</a>'
        "</div>"
        "</div></div></div>"
    )


def _anchor_fixtures_html() -> bytes:
    filler = " " * 2000
    finished = _anchor_match_html(
        match_id=1983703,
        score_html="<span>2</span><span>1</span>",
        home="Arsenal",
        away="Chelsea",
        finished=True,
    )
    unfinished = _anchor_match_html(
        match_id=1983704,
        score_html="<span>0</span><span>0</span>",
        home="Liverpool",
        away="Everton",
        finished=False,
    )
    return (
        "<html><body>"
        '<div class="Accordion-module_header__x"><div><span>'
        "Monday, Dec 21 2026</span></div></div>"
        f"{finished}{filler}"
        '<div class="Accordion-module_header__x"><div><span>'
        "Tuesday, Dec 22 2026</span></div></div>"
        f"{unfinished}"
        "</body></html>"
    ).encode()


def test_parse_embedded_json_filters_finished_month_and_sorts() -> None:
    matches = [
        _json_match(
            300,
            start_time_utc="2026-12-20T15:00:00Z",
            home="Home C",
            away="Away C",
            home_score=2,
            away_score=1,
        ),
        _json_match(
            100,
            start_time_utc="2026-12-02T18:00:00Z",
            home="Real Sociedad",
            away="Real Madrid",
            home_score=0,
            away_score=4,
        ),
        _json_match(
            200,
            start_time_utc="2026-12-10T20:00:00+01:00",
            home="Home B",
            away="Away B",
            home_score=1,
            away_score=1,
        ),
        _json_match(
            400,
            start_time_utc="2027-01-03T18:00:00Z",
            home="January Home",
            away="January Away",
            home_score=3,
            away_score=0,
        ),
        _json_match(
            500,
            start_time_utc="2026-12-18T18:00:00Z",
            home="Unfinished Home",
            away="Unfinished Away",
            home_score=1,
            away_score=0,
            elapsed="45",
            status=3,
        ),
        _json_match(
            100,
            start_time_utc="2026-12-02T18:00:00Z",
            home="Duplicate Home",
            away="Duplicate Away",
            home_score=9,
            away_score=9,
        ),
    ]

    result = parse_finished_fixtures_for_month(_fixtures_json_html(matches), month="2026-12")

    assert result == (
        FixtureMatch(
            whoscored_match_id=100,
            kickoff_utc="2026-12-02T18:00:00Z",
            home_team_name="Real Sociedad",
            away_team_name="Real Madrid",
            score="0-4",
        ),
        FixtureMatch(
            whoscored_match_id=200,
            kickoff_utc="2026-12-10T19:00:00Z",
            home_team_name="Home B",
            away_team_name="Away B",
            score="1-1",
        ),
        FixtureMatch(
            whoscored_match_id=300,
            kickoff_utc="2026-12-20T15:00:00Z",
            home_team_name="Home C",
            away_team_name="Away C",
            score="2-1",
        ),
    )


def test_parse_embedded_json_accepts_start_time_fallback_and_status_finish() -> None:
    matches = [
        _json_match(
            250,
            start_time_utc=None,
            start_time="2026-12-15T20:00:00",
            home="Fallback Home",
            away="Fallback Away",
            home_score=1,
            away_score=0,
            elapsed=None,
            status=6,
        )
    ]

    result = parse_finished_fixtures_for_month(_fixtures_json_html(matches), month="2026-12")

    assert result == (
        FixtureMatch(
            whoscored_match_id=250,
            kickoff_utc="2026-12-15T20:00:00Z",
            home_team_name="Fallback Home",
            away_team_name="Fallback Away",
            score="1-0",
        ),
    )


def test_parse_anchor_html_fallback_requires_full_time() -> None:
    result = parse_finished_fixtures_for_month(_anchor_fixtures_html(), month="2026-12")

    assert result == (
        FixtureMatch(
            whoscored_match_id=1983703,
            kickoff_utc="2026-12-21T00:00:00Z",
            home_team_name="Arsenal",
            away_team_name="Chelsea",
            score="2-1",
        ),
    )


@pytest.mark.parametrize("raw_html", [b"", b"   \n", b"<html><body></body></html>"])
def test_parse_missing_or_empty_fixtures_html_raises(raw_html: bytes) -> None:
    with pytest.raises(ValueError):
        parse_finished_fixtures_for_month(raw_html, month="2026-12")


def test_parse_invalid_month_raises() -> None:
    with pytest.raises(ValueError):
        parse_finished_fixtures_for_month(_fixtures_json_html([]), month="2026-13")


@dataclass
class FakeFetcherState:
    """Scripted fixtures page response and call records for the CLI fake."""

    status: int | None = 200
    body: bytes = b""
    page_calls: list[tuple[str, str | None]] = field(default_factory=list)
    configs: list[LiveFetcherConfig] = field(default_factory=list)
    closed: int = 0


def _install_fake_fetcher(monkeypatch: pytest.MonkeyPatch, state: FakeFetcherState) -> None:
    class FakeLiveFetcher:
        def __init__(self, config: LiveFetcherConfig | None = None) -> None:
            if config is not None:
                state.configs.append(config)

        def __enter__(self) -> FakeLiveFetcher:
            return self

        def __exit__(self, *_exc: object) -> None:
            state.closed += 1

        def capture_page_html(
            self, url: str, *, dom_selector: str | None = None
        ) -> tuple[int | None, bytes]:
            state.page_calls.append((url, dom_selector))
            return state.status, state.body

    monkeypatch.setattr("dataderby.cli.LiveWhoScoredFetcher", FakeLiveFetcher)


def test_cli_discover_fixtures_enqueues_pending_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    matches = [
        _json_match(
            300,
            start_time_utc="2026-12-20T15:00:00Z",
            home="Home C",
            away="Away C",
            home_score=2,
            away_score=1,
        ),
        _json_match(
            100,
            start_time_utc="2026-12-02T18:00:00Z",
            home="Real Sociedad",
            away="Real Madrid",
            home_score=0,
            away_score=4,
        ),
        _json_match(
            400,
            start_time_utc="2027-01-03T18:00:00Z",
            home="January Home",
            away="January Away",
            home_score=3,
            away_score=0,
        ),
    ]
    state = FakeFetcherState(status=200, body=_fixtures_json_html(matches))
    _install_fake_fetcher(monkeypatch, state)

    assert main(["--data-dir", str(data_dir), "init"]) == 0
    capsys.readouterr()

    code = main(
        [
            "--data-dir",
            str(data_dir),
            "discover-fixtures",
            "--url",
            FIXTURES_URL,
            "--month",
            "2026-12",
        ]
    )

    assert code == 0
    captured = capsys.readouterr()
    assert "discovered: count=2" in captured.out
    assert "enqueued: 2" in captured.out
    assert "match_id=100 kickoff=2026-12-02T18:00:00Z" in captured.out
    assert "home=Real Sociedad away=Real Madrid score=0-4" in captured.out
    assert "match_id=300 kickoff=2026-12-20T15:00:00Z" in captured.out
    assert state.page_calls == [(FIXTURES_URL, None)]
    assert state.closed == 1
    assert state.configs and state.configs[0].pause_seconds == 4.5

    settings = Settings(data_dir=data_dir)
    ops = OpsStore(settings.ops_db)
    try:
        jobs = ops.list_jobs()
        assert [job.whoscored_match_id for job in jobs] == [100, 300]
        assert all(job.status == "pending" for job in jobs)
        assert jobs[0].kickoff_time == "2026-12-02T18:00:00Z"
        assert jobs[1].kickoff_time == "2026-12-20T15:00:00Z"
    finally:
        ops.close()


def test_cli_discover_fixtures_non_200_returns_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    state = FakeFetcherState(status=503, body=b"")
    _install_fake_fetcher(monkeypatch, state)

    code = main(
        [
            "--data-dir",
            str(data_dir),
            "discover-fixtures",
            "--url",
            FIXTURES_URL,
            "--month",
            "2026-12",
        ]
    )

    assert code == 1
    captured = capsys.readouterr()
    assert "discover-fixtures failed" in captured.err
    assert "HTTP 503" in captured.err
    assert state.page_calls == [(FIXTURES_URL, None)]
    assert state.closed == 1
