"""Offline tests for standings/season-feed capture and Bronze checkpoints."""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

import pytest

from dataderby.analytics import AnalyticsStore
from dataderby.bronze import land_named_gzip_raw, read_raw, resolve_raw_path
from dataderby.capture import (
    SeasonFeedCaptureResult,
    SeasonFeedRequest,
    StandingsCaptureRequest,
    capture_season_feed,
    capture_standings,
)
from dataderby.live_fetch import GateError
from dataderby.ops import OpsStore
from dataderby.settings import Settings

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
SNAPSHOT_DATE = date(2026, 12, 23)
STAGE_ID = 25544
COMPETITION_ID = 2
SEASON_ID = 11141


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


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


TEAM_XG_PAYLOAD = _json_bytes(
    {
        "teamTableStats": [
            {
                "teamId": 101,
                "teamName": "Team 1",
                "matchesPlayed": 16,
                "xG": 25.5,
            },
            {
                "teamId": 102,
                "teamName": "Team 2",
                "matchesPlayed": 16,
                "xG": 21.25,
                "xGPerMatch": 1.328125,
            },
        ]
    }
)

PLAYER_XG_PAYLOAD = _json_bytes(
    {
        "playerTableStats": [
            {
                "playerId": 5001,
                "teamId": 101,
                "playerName": "Player One",
                "teamName": "Team 1",
                "position": "FW",
                "apps": 15,
                "minsPlayed": 1200,
                "xG": 8.5,
                "xGPerNinety": 0.64,
            },
            {
                "playerId": 5002,
                "teamId": 102,
                "playerName": "Player Two",
                "teamName": "Team 2",
                "position": "MF",
                "apps": 16,
                "minsPlayed": 1400,
                "xG": 4.25,
                "xGPer90": 0.27,
            },
        ]
    }
)

PLAYER_SUMMARY_PAYLOAD = _json_bytes(
    {
        "playerTableStats": [
            {
                "playerId": 5003,
                "teamId": 101,
                "playerName": "Player Three",
                "teamName": "Team 1",
                "positionText": "MF",
                "apps": 16,
                "minsPlayed": 1320,
                "goal": 5,
                "assistTotal": 3,
                "yellowCard": 2,
                "redCard": 0,
                "rating": 7.25,
                "ranking": 12,
                "shotsPerGame": 1.5,
                "passSuccess": 84.2,
                "aerialWonPerGame": 0.8,
            }
        ]
    }
)


class FakeFetcher:
    """Offline fake fetcher recording page and feed requests."""

    def __init__(
        self,
        *,
        page_status: int | None = 200,
        page_bytes: bytes = b"",
        feed_status: int | None = 200,
        feed_bytes: bytes = b"{}",
    ) -> None:
        self.page_status = page_status
        self.page_bytes = page_bytes
        self.feed_status = feed_status
        self.feed_bytes = feed_bytes
        self.page_calls: list[tuple[str, str | None]] = []
        self.feed_calls: list[str] = []

    def capture_page_html(
        self, url: str, *, dom_selector: str | None = None
    ) -> tuple[int | None, bytes]:
        self.page_calls.append((url, dom_selector))
        return self.page_status, self.page_bytes

    def fetch_feed_bytes(self, url: str) -> tuple[int | None, bytes]:
        self.feed_calls.append(url)
        return self.feed_status, self.feed_bytes


class NoFetchFetcher:
    """Fetcher that fails the test if any fetch method is called."""

    def capture_page_html(
        self, url: str, *, dom_selector: str | None = None
    ) -> tuple[int | None, bytes]:
        raise AssertionError("capture_page_html must not be called")

    def fetch_feed_bytes(self, url: str) -> tuple[int | None, bytes]:
        raise AssertionError("fetch_feed_bytes must not be called")


FeedKind = Literal["team_xg", "player_xg", "player_summary"]


def _feed_request(
    feed_kind: FeedKind = "team_xg",
    *,
    field: str = "Overall",
    filter_key: str = "Overall",
    named_state: str = "Overall",
) -> SeasonFeedRequest:
    return SeasonFeedRequest(
        stage_id=STAGE_ID,
        snapshot_date=SNAPSHOT_DATE,
        feed_kind=feed_kind,
        field=field,
        filter_key=filter_key,
        named_state=named_state,
        url=f"https://www.whoscored.com/statisticsfeed/1/{feed_kind}?stageId={STAGE_ID}",
    )


def _bronze_files(settings: Settings) -> list[Path]:
    if not settings.bronze_dir.exists():
        return []
    return sorted(path for path in settings.bronze_dir.rglob("*") if path.is_file())


def test_land_named_gzip_raw_validates_and_blocks_path_escape(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    raw = _json_bytes({"ok": True})
    with pytest.raises(ValueError, match="escapes data_dir"):
        land_named_gzip_raw(data_dir, "../escape.json.gz", raw)
    with pytest.raises(ValueError, match="absolute"):
        land_named_gzip_raw(data_dir, data_dir / "absolute.json.gz", raw)
    with pytest.raises(ValueError, match=r"end with \.gz"):
        land_named_gzip_raw(data_dir, "bronze/not-gzip.json", raw)
    for bad in (b"", b"   ", b"<html>gate</html>", b"{not json", b'{"xg": NaN}'):
        with pytest.raises(ValueError):
            land_named_gzip_raw(data_dir, "bronze/whoscored/bad.json.gz", bad)
    assert not data_dir.exists()

    artifact = land_named_gzip_raw(data_dir, "bronze/whoscored/good.json.gz", raw)
    stored = artifact.path.read_bytes()
    assert gzip.decompress(stored) == raw
    assert artifact.sha256 == hashlib.sha256(stored).hexdigest()
    assert read_raw(artifact.path, expected_sha256=artifact.sha256) == stored

    def reject(payload: bytes) -> None:
        raise ValueError(f"rejected {len(payload)} bytes")

    with pytest.raises(ValueError, match="rejected"):
        land_named_gzip_raw(
            data_dir,
            "bronze/whoscored/rejected.json.gz",
            raw,
            validator=reject,
        )
    assert not (data_dir / "bronze/whoscored/rejected.json.gz").exists()


def test_capture_standings_lands_gzip_bronze_and_upserts_rows(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    analytics = AnalyticsStore(settings.analytics_db)
    html = _standings_html()
    fetcher = FakeFetcher(page_bytes=html)
    request = StandingsCaptureRequest(
        url="https://www.whoscored.com/Regions/1/Tournaments/2/Standings",
        stage_id=STAGE_ID,
        competition_id=COMPETITION_ID,
        season_id=SEASON_ID,
        snapshot_date=SNAPSHOT_DATE,
    )
    try:
        result = capture_standings(
            settings=settings,
            analytics=analytics,
            fetcher=fetcher,
            request=request,
            now=NOW,
        )
        assert fetcher.page_calls == [
            (
                request.url,
                f"#standings-{STAGE_ID}-content tr[data-team-id]",
            )
        ]
        assert result.standings_rows == 10
        assert result.table_id == f"standings-{STAGE_ID}-grid"
        assert result.raw_path == (
            f"bronze/whoscored/standings/stage_id={STAGE_ID}/20261223T120000000000Z.html.gz"
        )
        bronze_path = resolve_raw_path(settings.data_dir, result.raw_path)
        stored = bronze_path.read_bytes()
        assert gzip.decompress(stored) == html
        assert result.raw_sha256 == hashlib.sha256(stored).hexdigest()
        assert analytics.row_count("standings_snapshots") == 10
        rows = analytics.connection.execute(
            """
            SELECT snapshot_date, raw_sha256, whoscored_competition_id,
                   whoscored_season_id, COUNT(*)
            FROM standings_snapshots
            GROUP BY 1, 2, 3, 4
            """
        ).fetchall()
        assert rows == [
            (
                SNAPSHOT_DATE,
                result.raw_sha256,
                COMPETITION_ID,
                SEASON_ID,
                10,
            )
        ]
    finally:
        analytics.close()


def test_capture_standings_rejects_non_200_and_empty_html(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    analytics = AnalyticsStore(settings.analytics_db)
    request = StandingsCaptureRequest(
        url="https://www.whoscored.com/Standings",
        stage_id=STAGE_ID,
        competition_id=COMPETITION_ID,
        season_id=SEASON_ID,
        snapshot_date=SNAPSHOT_DATE,
    )
    try:
        with pytest.raises(RuntimeError, match="standings HTTP 503"):
            capture_standings(
                settings=settings,
                analytics=analytics,
                fetcher=FakeFetcher(page_status=503, page_bytes=_standings_html()),
                request=request,
                now=NOW,
            )
        with pytest.raises(ValueError, match="empty standings HTML"):
            capture_standings(
                settings=settings,
                analytics=analytics,
                fetcher=FakeFetcher(page_status=200, page_bytes=b"  \n"),
                request=request,
                now=NOW,
            )
        assert not settings.bronze_dir.exists()
        assert analytics.row_count("standings_snapshots") == 0
    finally:
        analytics.close()


@pytest.mark.parametrize(
    ("feed_kind", "payload", "table", "expected_rows"),
    [
        ("team_xg", TEAM_XG_PAYLOAD, "team_season_stats", 2),
        ("player_xg", PLAYER_XG_PAYLOAD, "player_season_stats", 2),
        ("player_summary", PLAYER_SUMMARY_PAYLOAD, "player_season_summary", 1),
    ],
)
def test_capture_season_feed_lands_bronze_and_upserts_each_kind(
    tmp_path: Path,
    feed_kind: FeedKind,
    payload: bytes,
    table: str,
    expected_rows: int,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    analytics = AnalyticsStore(settings.analytics_db)
    fetcher = FakeFetcher(feed_bytes=payload)
    request = _feed_request(feed_kind)
    ops = OpsStore(settings.ops_db)
    try:
        result = capture_season_feed(
            settings=settings,
            analytics=analytics,
            fetcher=fetcher,
            request=request,
            now=NOW,
        )
        assert result.resumed_from_bronze is False
        assert result.rows_upserted == expected_rows
        assert result.raw_path.startswith(
            "bronze/whoscored/season_feed/"
            f"stage_id={STAGE_ID}/{feed_kind}/snapshot_date={SNAPSHOT_DATE.isoformat()}/"
        )
        assert result.raw_path.endswith(".json.gz")
        bronze_path = resolve_raw_path(settings.data_dir, result.raw_path)
        stored = bronze_path.read_bytes()
        assert gzip.decompress(stored) == payload
        assert result.raw_sha256 == hashlib.sha256(stored).hexdigest()
        assert fetcher.feed_calls == [request.url]
        assert analytics.row_count(table) == expected_rows

        checkpoint = ops.get_season_feed_checkpoint(
            snapshot_date=SNAPSHOT_DATE.isoformat(),
            stage_id=STAGE_ID,
            feed_kind=feed_kind,
            field="Overall",
            filter_key="Overall",
            named_state="Overall",
        )
        assert checkpoint is not None
        assert checkpoint.status == "done"
        assert checkpoint.raw_path == result.raw_path
        assert checkpoint.raw_sha256 == result.raw_sha256
        assert checkpoint.rows_upserted == expected_rows
        assert len(_bronze_files(settings)) == 1
    finally:
        ops.close()
        analytics.close()


def test_season_feed_resumes_fetched_bronze_then_done_is_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    analytics = AnalyticsStore(settings.analytics_db)
    request = _feed_request(
        "player_xg",
        field="Overall",
        filter_key="Overall",
        named_state="Overall",
    )
    fetcher = FakeFetcher(feed_bytes=PLAYER_XG_PAYLOAD)
    ops = OpsStore(settings.ops_db)
    try:
        original_upsert = analytics.upsert_player_season_stats
        attempts = {"count": 0}

        def flaky_upsert(*args: Any, **kwargs: Any) -> int:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("simulated parse/upsert crash")
            return original_upsert(*args, **kwargs)

        monkeypatch.setattr(analytics, "upsert_player_season_stats", flaky_upsert)
        with pytest.raises(RuntimeError, match="simulated parse/upsert crash"):
            capture_season_feed(
                settings=settings,
                analytics=analytics,
                fetcher=fetcher,
                request=request,
                now=NOW,
            )

        checkpoint = ops.get_season_feed_checkpoint(
            snapshot_date=SNAPSHOT_DATE.isoformat(),
            stage_id=STAGE_ID,
            feed_kind="player_xg",
            field="Overall",
            filter_key="Overall",
            named_state="Overall",
        )
        assert checkpoint is not None
        assert checkpoint.status == "fetched"
        assert checkpoint.raw_path is not None
        assert checkpoint.raw_sha256 is not None
        assert checkpoint.rows_upserted is None
        bronze_path = resolve_raw_path(settings.data_dir, checkpoint.raw_path)
        stored = bronze_path.read_bytes()
        assert gzip.decompress(stored) == PLAYER_XG_PAYLOAD
        assert checkpoint.raw_sha256 == hashlib.sha256(stored).hexdigest()
        assert fetcher.feed_calls == [request.url]
        assert len(_bronze_files(settings)) == 1
        assert analytics.row_count("player_season_stats") == 0

        # Second call must parse the existing Bronze bytes without refetching.
        monkeypatch.setattr(analytics, "upsert_player_season_stats", original_upsert)
        resumed = capture_season_feed(
            settings=settings,
            analytics=analytics,
            fetcher=NoFetchFetcher(),
            request=request,
            now=NOW,
        )
        assert resumed.resumed_from_bronze is True
        assert resumed.raw_path == checkpoint.raw_path
        assert resumed.raw_sha256 == checkpoint.raw_sha256
        assert resumed.rows_upserted == 2
        assert fetcher.feed_calls == [request.url]
        assert len(_bronze_files(settings)) == 1
        assert analytics.row_count("player_season_stats") == 2

        # Third call must return the cached done result with no fetch/upsert.
        def forbidden_upsert(*args: Any, **kwargs: Any) -> int:
            raise AssertionError("done checkpoint must not re-upsert")

        monkeypatch.setattr(analytics, "upsert_player_season_stats", forbidden_upsert)
        cached = capture_season_feed(
            settings=settings,
            analytics=analytics,
            fetcher=NoFetchFetcher(),
            request=request,
            now=NOW,
        )
        assert cached == SeasonFeedCaptureResult(
            raw_path=resumed.raw_path,
            raw_sha256=resumed.raw_sha256,
            rows_upserted=2,
            resumed_from_bronze=True,
        )
        assert fetcher.feed_calls == [request.url]
        assert len(_bronze_files(settings)) == 1

        done = ops.get_season_feed_checkpoint(
            snapshot_date=SNAPSHOT_DATE.isoformat(),
            stage_id=STAGE_ID,
            feed_kind="player_xg",
            field="Overall",
            filter_key="Overall",
            named_state="Overall",
        )
        assert done is not None
        assert done.status == "done"
        assert done.rows_upserted == 2
    finally:
        ops.close()
        analytics.close()


def test_season_feed_non_200_raises_without_landing_or_done(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    analytics = AnalyticsStore(settings.analytics_db)
    fetcher = FakeFetcher(feed_status=503, feed_bytes=TEAM_XG_PAYLOAD)
    request = _feed_request("team_xg")
    ops = OpsStore(settings.ops_db)
    try:
        with pytest.raises(RuntimeError, match="season feed HTTP 503"):
            capture_season_feed(
                settings=settings,
                analytics=analytics,
                fetcher=fetcher,
                request=request,
                now=NOW,
            )
        checkpoint = ops.get_season_feed_checkpoint(
            snapshot_date=SNAPSHOT_DATE.isoformat(),
            stage_id=STAGE_ID,
            feed_kind="team_xg",
            field="Overall",
            filter_key="Overall",
            named_state="Overall",
        )
        assert checkpoint is None or checkpoint.status != "done"
        assert fetcher.feed_calls == [request.url]
        assert _bronze_files(settings) == []
        assert analytics.row_count("team_season_stats") == 0
    finally:
        ops.close()
        analytics.close()


def test_season_feed_propagates_gate_error_and_empty_payload(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    analytics = AnalyticsStore(settings.analytics_db)
    request = _feed_request("team_xg")

    class GatedFetcher(FakeFetcher):
        def fetch_feed_bytes(self, url: str) -> tuple[int | None, bytes]:
            self.feed_calls.append(url)
            raise GateError("HTTP 429 gate response", status_code=429)

    gated = GatedFetcher()
    try:
        with pytest.raises(GateError, match="HTTP 429"):
            capture_season_feed(
                settings=settings,
                analytics=analytics,
                fetcher=gated,
                request=request,
                now=NOW,
            )
        with pytest.raises(ValueError, match="empty season feed payload"):
            capture_season_feed(
                settings=settings,
                analytics=analytics,
                fetcher=FakeFetcher(feed_status=200, feed_bytes=b"   "),
                request=request,
                now=NOW,
            )
        assert _bronze_files(settings) == []
        assert analytics.row_count("team_season_stats") == 0
    finally:
        analytics.close()
