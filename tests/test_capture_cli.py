"""Offline CLI tests for standings and season-feed capture commands."""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from dataderby.analytics import AnalyticsStore
from dataderby.cli import _build_feed_url, main
from dataderby.live_fetch import LiveFetcherConfig
from dataderby.ops import OpsStore
from dataderby.settings import Settings
from dataderby.whoscored_feeds import build_team_stats_url

STAGE_ID = 25544
COMPETITION_ID = 2
SEASON_ID = 11141
SNAPSHOT_DATE = "2026-12-23"
STAGE_URL = (
    "https://www.whoscored.com/regions/252/tournaments/2/seasons/11141/"
    "stages/25544/show/england-premier-league-2026-2027"
)


def _standings_html(*, stage_id: int = STAGE_ID, rows: int = 10) -> bytes:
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


def _team_xg_feed() -> bytes:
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


@dataclass
class FakeFetcherState:
    """Mutable scripted responses and call records shared with the fake class."""

    page_status: int | None = 200
    page_body: bytes = b""
    feed_status: int | None = 200
    feed_body: bytes = b""
    forbid_fetch: bool = False
    page_calls: list[tuple[str, str | None]] = field(default_factory=list)
    feed_calls: list[str] = field(default_factory=list)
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
            if state.forbid_fetch:
                raise AssertionError("unexpected page fetch")
            return state.page_status, state.page_body

        def fetch_feed_bytes(self, url: str) -> tuple[int | None, bytes]:
            state.feed_calls.append(url)
            if state.forbid_fetch:
                raise AssertionError("unexpected feed fetch")
            return state.feed_status, state.feed_body

    monkeypatch.setattr("dataderby.cli.LiveWhoScoredFetcher", FakeLiveFetcher)


def _bronze_gz_files(data_dir: Path) -> list[Path]:
    bronze_dir = data_dir / "bronze"
    if not bronze_dir.exists():
        return []
    return sorted(bronze_dir.rglob("*.gz"))


def test_cli_capture_standings_writes_bronze_and_upserts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    html = _standings_html()
    state = FakeFetcherState(page_status=200, page_body=html)
    _install_fake_fetcher(monkeypatch, state)

    code = main(
        [
            "--data-dir",
            str(data_dir),
            "capture-standings",
            "--url",
            STAGE_URL,
            "--stage-id",
            str(STAGE_ID),
            "--competition-id",
            str(COMPETITION_ID),
            "--season-id",
            str(SEASON_ID),
            "--snapshot-date",
            SNAPSHOT_DATE,
        ]
    )

    assert code == 0
    captured = capsys.readouterr()
    assert "standings_captured: rows=10" in captured.out
    assert "table=standings-25544-grid" in captured.out
    assert "raw=bronze/whoscored/standings/stage_id=25544/" in captured.out
    assert state.page_calls == [(STAGE_URL, "#standings-25544-content tr[data-team-id]")]
    assert state.closed == 1
    assert state.configs and state.configs[0].pause_seconds == 4.5

    settings = Settings(data_dir=data_dir)
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        assert analytics.row_count("standings_snapshots") == 10
        resolved = analytics.connection.execute(
            "SELECT COUNT(*) FROM standings_snapshots WHERE dataderby_team_id IS NOT NULL"
        ).fetchone()
        assert resolved is not None and resolved[0] == 10
    finally:
        analytics.close()

    gz_files = _bronze_gz_files(data_dir)
    assert len(gz_files) == 1
    assert gz_files[0].suffix == ".gz"
    assert gzip.decompress(gz_files[0].read_bytes()) == html


def test_cli_capture_season_team_xg_lands_bronze_and_resumes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    feed = _team_xg_feed()
    state = FakeFetcherState(feed_status=200, feed_body=feed)
    _install_fake_fetcher(monkeypatch, state)
    argv = [
        "--data-dir",
        str(data_dir),
        "capture-season",
        "--stage-id",
        str(STAGE_ID),
        "--snapshot-date",
        SNAPSHOT_DATE,
        "--feed-kind",
        "team_xg",
        "--field",
        "Overall",
        "--filter-key",
        "against=0&incPens=1",
        "--named-state",
        "all",
    ]

    assert main(argv) == 0
    first = capsys.readouterr()
    assert "season_feed_captured: rows=2" in first.out
    assert "resumed_from_bronze=False" in first.out
    expected_url = build_team_stats_url(
        {"field": "Overall", "incPens": "true", "against": "false"},
        stage_id=STAGE_ID,
    )
    assert state.feed_calls == [expected_url]
    assert state.closed == 1

    settings = Settings(data_dir=data_dir)
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        assert analytics.row_count("team_season_stats") == 2
    finally:
        analytics.close()
    ops = OpsStore(settings.ops_db)
    try:
        checkpoint = ops.get_season_feed_checkpoint(
            snapshot_date=SNAPSHOT_DATE,
            stage_id=STAGE_ID,
            feed_kind="team_xg",
            field="Overall",
            filter_key="against=0&incPens=1",
            named_state="all",
        )
        assert checkpoint is not None
        assert checkpoint.status == "done"
        assert checkpoint.rows_upserted == 2
        assert checkpoint.raw_path is not None
    finally:
        ops.close()
    gz_files = _bronze_gz_files(data_dir)
    assert len(gz_files) == 1
    assert gzip.decompress(gz_files[0].read_bytes()) == feed

    state.forbid_fetch = True
    assert main(argv) == 0
    second = capsys.readouterr()
    assert "season_feed_captured: rows=2" in second.out
    assert "resumed_from_bronze=True" in second.out
    assert state.feed_calls == [expected_url]
    assert state.closed == 2
    assert len(_bronze_gz_files(data_dir)) == 1
    analytics = AnalyticsStore(settings.analytics_db)
    try:
        assert analytics.row_count("team_season_stats") == 2
    finally:
        analytics.close()


def test_cli_capture_season_invalid_status_returns_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    state = FakeFetcherState(feed_status=503, feed_body=b"")
    _install_fake_fetcher(monkeypatch, state)

    code = main(
        [
            "--data-dir",
            str(data_dir),
            "capture-season",
            "--stage-id",
            str(STAGE_ID),
            "--snapshot-date",
            SNAPSHOT_DATE,
            "--feed-kind",
            "team_xg",
        ]
    )

    assert code == 1
    captured = capsys.readouterr()
    assert "capture-season failed" in captured.err
    assert "HTTP 503" in captured.err
    assert len(state.feed_calls) == 1
    assert state.closed == 1
    assert _bronze_gz_files(data_dir) == []


def test_cli_capture_standings_invalid_status_returns_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    state = FakeFetcherState(page_status=503, page_body=b"")
    _install_fake_fetcher(monkeypatch, state)

    code = main(
        [
            "--data-dir",
            str(data_dir),
            "capture-standings",
            "--url",
            STAGE_URL,
            "--stage-id",
            str(STAGE_ID),
            "--competition-id",
            str(COMPETITION_ID),
            "--season-id",
            str(SEASON_ID),
            "--snapshot-date",
            SNAPSHOT_DATE,
        ]
    )

    assert code == 1
    captured = capsys.readouterr()
    assert "capture-standings failed" in captured.err
    assert "HTTP 503" in captured.err
    assert len(state.page_calls) == 1
    assert state.closed == 1
    assert _bronze_gz_files(data_dir) == []


def test_build_feed_url_matches_feed_kind_parameters() -> None:
    team_url = _build_feed_url(
        feed_kind="team_xg",
        stage_id=STAGE_ID,
        field="Home",
        filter_key="against=0&incPens=1",
    )
    team_query = parse_qs(urlsplit(team_url).query)
    assert team_url.startswith("https://www.whoscored.com/statisticsfeed/1/getteamstatistics?")
    assert team_query["category"] == ["xg-teamstats"]
    assert team_query["field"] == ["Home"]
    assert team_query["stageId"] == [str(STAGE_ID)]
    assert team_query["incPens"] == ["true"]
    assert team_query["against"] == ["false"]

    player_xg_url = _build_feed_url(
        feed_kind="player_xg",
        stage_id=STAGE_ID,
        field="Overall",
        filter_key="against=0&incPens=0",
    )
    xg_query = parse_qs(urlsplit(player_xg_url).query)
    assert player_xg_url.startswith(
        "https://www.whoscored.com/statisticsfeed/1/getplayerstatistics?"
    )
    assert xg_query["category"] == ["xg-stats"]
    assert xg_query["subcategory"] == ["summary"]
    assert xg_query["field"] == ["Overall"]
    assert xg_query["incPens"] == ["false"]
    assert xg_query["isMinApp"] == ["false"]
    assert xg_query["numberOfPlayersToPick"] == ["1000"]

    summary_url = _build_feed_url(
        feed_kind="player_summary",
        stage_id=STAGE_ID,
        field="Overall",
        filter_key="against=0&incPens=1",
    )
    summary_query = parse_qs(urlsplit(summary_url).query)
    assert summary_query["category"] == ["summary"]
    assert summary_query["subcategory"] == ["all"]
    assert summary_query["field"] == ["Overall"]
    assert summary_query["isMinApp"] == ["false"]
    assert summary_query["numberOfPlayersToPick"] == ["1000"]
