#!/usr/bin/env python3
"""Live Phase 1 V1 simulation: scrape 4 Premier League matches + fanouts.

This operator demo follows the proposed local V1 architecture:

* one headed Edge/Patchright session with offscreen window, route aborts and
  4-5 second navigation pacing;
* fixture discovery from the live EPL fixtures page;
* one slugless ``/Matches/{id}/Live/`` HTML fetch per match, landed as gzipped
  Bronze bytes before parsing, then parsed into DuckDB ``player_match_stats``
  and ``match_events``, and finally marked parsed in SQLite;
* live Overall standings capture from the EPL stage page;
* live player-table fanout: Summary (1000-row batch) plus the six revised-V1
  player xG states (Overall/Home/Away x All/Exclude penalties), with a
  ``stats_checkpoints`` row per table and crash-safe ``fetched -> done`` order;
* a ``match_details`` fanout table and sample queries written to trace.json
  and summary.md.

Only the owned run directory is modified. Production ``data/`` is untouched.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import re
import shutil
import sqlite3
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

from patchright.sync_api import Error as PlaywrightError
from patchright.sync_api import sync_playwright

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
ROOT_DEFAULT = Path(r"C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run")
MOCK_SCRIPT = Path(__file__).resolve().with_name("mock_phase1.py")

STAGE_ID = 25544
COMPETITION_ID = 2
SEASON_ID = 11141
EPL_FIXTURES_URL = (
    "https://www.whoscored.com/regions/252/tournaments/2/seasons/11141/"
    "stages/25544/fixtures/england-premier-league-2026-2027"
)
EPL_STAGE_URL = (
    "https://www.whoscored.com/regions/252/tournaments/2/seasons/11141/"
    "stages/25544/show/england-premier-league-2026-2027"
)
EPL_PLAYER_URL = (
    "https://www.whoscored.com/regions/252/tournaments/2/seasons/11141/"
    "stages/25544/playerstatistics/england-premier-league-2026-2027"
)
PLAYER_FEED = "https://www.whoscored.com/statisticsfeed/1/getplayerstatistics"

LAUNCH_ARGS = [
    "--no-sandbox",
    "--window-position=-32000,-32000",
    "--window-size=1280,800",
    "--disable-gpu",
    "--mute-audio",
    "--disable-background-networking",
    "--renderer-process-limit=1",
]

BLOCKED_URL_MARKERS = (
    "fingerprint",
    "podname.com",
    "/accounts/",
    "google-analytics",
    "googletagmanager",
    "doubleclick",
    "googlesyndication",
    "hotjar",
    "facebook.net",
    "cloudflare",
    "adsystem",
    "criteo",
    "taboola",
    "outbrain",
)


def load_mock_module() -> Any:
    """Import ``scripts/mock_phase1.py`` without executing its CLI."""
    spec = importlib.util.spec_from_file_location("mock_phase1_live_demo", MOCK_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load mock helpers from {MOCK_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class GateError(RuntimeError):
    """Raised when the live source returns a gate/403/429/challenge signal."""


def strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()


def parse_date_header(label: str) -> date:
    """Parse ``Monday, Dec 21 2026`` style fixture date headers."""
    return datetime.strptime(label.replace("Sept", "Sep"), "%A, %b %d %Y").date()


def parse_finished_matches(html: str) -> list[dict[str, Any]]:
    """Extract finished EPL matches with scores from a WhoScored fixtures page."""
    date_matches = list(
        re.finditer(r"Accordion-module_header[^>]*>\s*<div><span>([^<]+)</span>", html)
    )

    def date_before(position: int) -> str | None:
        last: re.Match[str] | None = None
        for match in date_matches:
            if match.start() < position:
                last = match
            else:
                break
        return last.group(1).strip() if last else None

    anchors = list(
        re.finditer(
            r'<a id="scoresBtn-(\d+)"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            html,
            re.S,
        )
    )
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for anchor in anchors:
        match_id = anchor.group(1)
        if match_id in seen:
            continue
        seen.add(match_id)
        score = strip_tags(anchor.group(3))
        if not re.fullmatch(r"\d+\s+\d+", score):
            continue
        tail = html[anchor.end() : anchor.end() + 1400]
        teams = re.findall(r"Match-module_teamNameText[^>]*>([^<]+)<", tail)[:2]
        block = html[max(0, anchor.start() - 1600) : anchor.end() + 1600]
        if "Match-module_FT" not in block:
            continue
        date_label = date_before(anchor.start())
        if not date_label or len(teams) != 2:
            continue
        home_score, away_score = (int(part) for part in score.split())
        match_date = parse_date_header(date_label)
        results.append(
            {
                "whoscored_match_id": int(match_id),
                "date_label": date_label,
                "date": match_date.isoformat(),
                "kickoff_estimate_utc": datetime(
                    match_date.year, match_date.month, match_date.day, tzinfo=UTC
                ).isoformat(),
                "home_team": teams[0],
                "away_team": teams[1],
                "home_score": home_score,
                "away_score": away_score,
                "score": score,
                "href": anchor.group(2),
            }
        )
    return results


def check_gate(status: int | None, raw: bytes) -> None:
    """Stop on HTTP 403/429 or obvious WhoScored challenge/soft-404 text."""
    if status in {403, 429}:
        raise GateError(f"HTTP {status} gate response")
    lowered = raw.lower()
    markers = (
        b"verify-client",
        b"checking your browser",
        b"captcha",
        b"access denied",
        b"requested does not exist",
        b"rate limit",
    )
    for marker in markers:
        if marker in lowered:
            raise GateError(f"gate marker in page: {marker.decode()}")


def capture_page(
    page: Any,
    url: str,
    *,
    wait_ms: int,
    expect_marker: str | None = None,
    dom_selector: str | None = None,
) -> tuple[int | None, str, bytes, str]:
    """Navigate once, return response body (prefer raw SSR over DOM rewrite).

    For pages whose rows are rendered client-side (for example the stage
    standings table), pass ``dom_selector`` to wait for the rendered rows and
    capture the final DOM HTML instead of the server shell.
    """
    response = page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    if dom_selector is not None:
        page.wait_for_selector(dom_selector, timeout=20_000)
        page.wait_for_timeout(600)
        status = response.status if response is not None else None
        raw = page.content().encode("utf-8")
        check_gate(status, raw)
        return status, page.url, raw, page.title()
    page.wait_for_timeout(wait_ms)
    status = response.status if response is not None else None
    raw = response.body() if response is not None else b""
    if not raw or (expect_marker and expect_marker.encode() not in raw):
        content = page.content().encode("utf-8")
        if len(content) > len(raw):
            raw = content
    check_gate(status, raw)
    return status, page.url, raw, page.title()


def in_page_fetch(page: Any, url: str) -> tuple[int, bytes]:
    """Credentialed same-origin fetch inside the loaded statistics page."""
    result = page.evaluate(
        """async (url) => {
            const r = await fetch(url, {
                credentials: 'include',
                headers: {'accept': '*/*', 'x-requested-with': 'XMLHttpRequest'}
            });
            const t = await r.text();
            return {status: r.status, text: t};
        }""",
        url,
    )
    status = int(result["status"])
    raw = str(result["text"]).encode("utf-8")
    check_gate(status, raw)
    return status, raw


def build_player_url(params: dict[str, str]) -> str:
    """Build the full player statistics feed URL in the observed parameter order."""
    ordered = [
        ("category", params.get("category", "summary")),
        ("subcategory", params.get("subcategory", "all")),
        ("statsAccumulationType", params.get("statsAccumulationType", "0")),
        ("isCurrent", "true"),
        ("playerId", ""),
        ("teamIds", ""),
        ("matchId", ""),
        ("stageId", str(params.get("stageId", STAGE_ID))),
        ("tournamentOptions", str(COMPETITION_ID)),
        ("sortBy", "Rating"),
        ("sortAscending", ""),
        ("age", ""),
        ("ageComparisonType", ""),
        ("appearances", ""),
        ("appearancesComparisonType", ""),
        ("field", params.get("field", "Overall")),
        ("nationality", ""),
        ("positionOptions", ""),
        ("timeOfTheGameEnd", ""),
        ("timeOfTheGameStart", ""),
        ("isMinApp", params.get("isMinApp", "false")),
        ("page", params.get("page", "1")),
        ("includeZeroValues", ""),
        ("numberOfPlayersToPick", params.get("numberOfPlayersToPick", "1000")),
        ("incPens", params.get("incPens", "")),
    ]
    return f"{PLAYER_FEED}?{urlencode(ordered)}"


def build_team_url(params: dict[str, str]) -> str:
    """Build the full team statistics xG feed URL in the observed order."""
    ordered = [
        ("category", params.get("category", "xg-teamstats")),
        ("subcategory", params.get("subcategory", "summary")),
        ("statsAccumulationType", params.get("statsAccumulationType", "0")),
        ("field", params.get("field", "Overall")),
        ("tournamentOptions", ""),
        ("timeOfTheGameStart", ""),
        ("timeOfTheGameEnd", ""),
        ("teamIds", ""),
        ("stageId", str(params.get("stageId", STAGE_ID))),
        ("sortBy", "xG"),
        ("sortAscending", "false"),
        ("page", ""),
        ("numberOfTeamsToPick", ""),
        ("isCurrent", "true"),
        ("formation", ""),
        ("incPens", params.get("incPens", "true")),
        ("against", params.get("against", "false")),
    ]
    return f"https://www.whoscored.com/statisticsfeed/1/getteamstatistics?{urlencode(ordered)}"


def parse_team_xg_rows(raw: bytes) -> list[dict[str, Any]]:
    payload = json.loads(raw.decode("utf-8"))
    rows = payload.get("teamTableStats")
    if not isinstance(rows, list) or not rows:
        raise ValueError("teamTableStats missing or empty")
    parsed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("teamId") is None:
            continue
        matches_played = int(row.get("matchesPlayed") or row.get("apps") or 0)
        xg = float(row.get("xG") or 0.0)
        xg_per_match = float(
            row.get("xGPerMatch") or (xg / matches_played if matches_played else 0.0)
        )
        parsed.append(
            {
                "whoscored_team_id": int(row["teamId"]),
                "team_name": row.get("teamName") or row.get("name"),
                "matches_played": matches_played,
                "xg": xg,
                "xg_per_match": xg_per_match,
            }
        )
    if not parsed:
        raise ValueError("no valid team xG rows")
    return parsed


def ensure_fanout_tables(analytics: Any) -> None:
    """Add live-demo fanout tables not present in the mock schema."""
    analytics._conn.execute(
        """
        CREATE TABLE IF NOT EXISTS match_details (
            "whoscored_match_id" BIGINT PRIMARY KEY,
            "whoscored_competition_id" BIGINT,
            "whoscored_season_id" BIGINT,
            "home_team_id" BIGINT,
            "home_team_name" VARCHAR,
            "away_team_id" BIGINT,
            "away_team_name" VARCHAR,
            "home_score" INTEGER,
            "away_score" INTEGER,
            "ht_score" VARCHAR,
            "ft_score" VARCHAR,
            "status_code" INTEGER,
            "period_code" INTEGER,
            "max_period" INTEGER,
            "elapsed" VARCHAR,
            "start_date" VARCHAR,
            "start_time" VARCHAR,
            "kickoff_utc" TIMESTAMPTZ,
            "attendance" INTEGER,
            "venue_name" VARCHAR,
            "referee_id" BIGINT,
            "referee_name" VARCHAR,
            "home_manager" VARCHAR,
            "away_manager" VARCHAR,
            "home_formation" VARCHAR,
            "away_formation" VARCHAR,
            "raw_sha256" VARCHAR NOT NULL,
            "updated_at" TIMESTAMPTZ NOT NULL
        );
        CREATE TABLE IF NOT EXISTS player_season_summary (
            "snapshot_date" DATE NOT NULL,
            "stage_id" BIGINT NOT NULL,
            "field" VARCHAR NOT NULL,
            "whoscored_player_id" BIGINT NOT NULL,
            "player_name" VARCHAR,
            "whoscored_team_id" BIGINT,
            "team_name" VARCHAR,
            "position" VARCHAR,
            "apps" INTEGER,
            "mins_played" INTEGER,
            "goals" INTEGER,
            "assists" INTEGER,
            "yellow_cards" INTEGER,
            "red_cards" INTEGER,
            "rating" DOUBLE,
            "ranking" INTEGER,
            "shots_per_game" DOUBLE,
            "pass_success" DOUBLE,
            "aerial_won_per_game" DOUBLE,
            "raw_sha256" VARCHAR NOT NULL,
            "updated_at" TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (
                "snapshot_date", "stage_id", "field", "whoscored_player_id", "whoscored_team_id"
            )
        );
        """
    )
    # The player-season xG table already uses the live-corrected team-qualified
    # PK from mock_phase1.season_stats_ddl(); no drop/recreate is needed here.


def match_details_row(
    match_id: int, data: dict[str, Any], raw_sha256: str, now: datetime
) -> dict[str, Any]:
    """Extract the Match Details fanout from matchCentreData."""
    home = data.get("home") or {}
    away = data.get("away") or {}
    referee = data.get("referee") or {}
    home_formations = home.get("formations") or []
    away_formations = away.get("formations") or []
    start_time = data.get("startTime")
    kickoff_utc = None
    if isinstance(start_time, str):
        try:
            kickoff_utc = datetime.fromisoformat(start_time).replace(tzinfo=UTC)
        except ValueError:
            kickoff_utc = None
    ft = str(data.get("ftScore") or "")
    home_score = away_score = None
    parts = [part.strip() for part in ft.split(":")]
    if len(parts) == 2 and all(part.isdigit() for part in parts):
        home_score, away_score = int(parts[0]), int(parts[1])
    return {
        "whoscored_match_id": match_id,
        "whoscored_competition_id": COMPETITION_ID,
        "whoscored_season_id": SEASON_ID,
        "home_team_id": int(home.get("teamId")) if home.get("teamId") is not None else None,
        "home_team_name": home.get("name"),
        "away_team_id": int(away.get("teamId")) if away.get("teamId") is not None else None,
        "away_team_name": away.get("name"),
        "home_score": home_score,
        "away_score": away_score,
        "ht_score": data.get("htScore"),
        "ft_score": data.get("ftScore"),
        "status_code": data.get("statusCode"),
        "period_code": data.get("periodCode"),
        "max_period": data.get("maxPeriod"),
        "elapsed": data.get("elapsed"),
        "start_date": data.get("startDate"),
        "start_time": start_time,
        "kickoff_utc": kickoff_utc,
        "attendance": data.get("attendance"),
        "venue_name": data.get("venueName"),
        "referee_id": referee.get("officialId"),
        "referee_name": referee.get("name")
        or " ".join(part for part in (referee.get("firstName"), referee.get("lastName")) if part)
        or None,
        "home_manager": home.get("managerName"),
        "away_manager": away.get("managerName"),
        "home_formation": home_formations[0].get("formationName") if home_formations else None,
        "away_formation": away_formations[0].get("formationName") if away_formations else None,
        "raw_sha256": raw_sha256,
        "updated_at": now,
    }


def upsert_match_details(analytics: Any, row: dict[str, Any]) -> None:
    columns = list(row)
    placeholders = ", ".join("?" for _ in columns)
    col_sql = ", ".join(f'"{column}"' for column in columns)
    analytics._conn.execute("BEGIN TRANSACTION")
    try:
        analytics._conn.execute(
            "DELETE FROM match_details WHERE whoscored_match_id = ?",
            [row["whoscored_match_id"]],
        )
        analytics._conn.execute(
            f"INSERT INTO match_details ({col_sql}) VALUES ({placeholders})",
            [row[column] for column in columns],
        )
        analytics._conn.execute("COMMIT")
    except Exception:
        analytics._conn.execute("ROLLBACK")
        raise


def parse_xg_rows(raw: bytes) -> list[dict[str, Any]]:
    payload = json.loads(raw.decode("utf-8"))
    rows = payload.get("playerTableStats")
    if not isinstance(rows, list) or not rows:
        raise ValueError("playerTableStats missing or empty")
    parsed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        player_id = row.get("playerId")
        if player_id is None:
            continue
        parsed.append(
            {
                "whoscored_player_id": int(player_id),
                "player_name": row.get("playerName")
                or row.get("name")
                or " ".join(part for part in (row.get("firstName"), row.get("lastName")) if part),
                "whoscored_team_id": int(row["teamId"]) if row.get("teamId") is not None else None,
                "team_name": row.get("teamName"),
                "position": row.get("position") or row.get("positionText") or "",
                "matches_played": int(row.get("apps") or row.get("matchesPlayed") or 0),
                "minutes_played": int(row.get("minsPlayed") or row.get("minutesPlayed") or 0),
                "xg": float(row.get("xG") or 0.0),
                "xg_per90": float(row.get("xGPerNinety") or row.get("xGPer90") or 0.0),
            }
        )
    if not parsed:
        raise ValueError("no valid player xG rows")
    return parsed


def parse_summary_rows(raw: bytes) -> list[dict[str, Any]]:
    payload = json.loads(raw.decode("utf-8"))
    rows = payload.get("playerTableStats")
    if not isinstance(rows, list) or not rows:
        raise ValueError("playerTableStats missing or empty")
    parsed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("playerId") is None:
            continue
        parsed.append(
            {
                "whoscored_player_id": int(row["playerId"]),
                "player_name": row.get("name")
                or row.get("playerName")
                or " ".join(part for part in (row.get("firstName"), row.get("lastName")) if part),
                "whoscored_team_id": int(row["teamId"]) if row.get("teamId") is not None else None,
                "team_name": row.get("teamName"),
                "position": row.get("positionText") or row.get("position") or "",
                "apps": int(row.get("apps") or 0),
                "mins_played": int(row.get("minsPlayed") or 0),
                "goals": int(row.get("goal") or 0),
                "assists": int(row.get("assistTotal") or 0),
                "yellow_cards": int(row.get("yellowCard") or 0),
                "red_cards": int(row.get("redCard") or 0),
                "rating": float(row["rating"]) if row.get("rating") is not None else None,
                "ranking": int(row["ranking"]) if row.get("ranking") is not None else None,
                "shots_per_game": float(row["shotsPerGame"])
                if row.get("shotsPerGame") is not None
                else None,
                "pass_success": float(row["passSuccess"])
                if row.get("passSuccess") is not None
                else None,
                "aerial_won_per_game": float(row["aerialWonPerGame"])
                if row.get("aerialWonPerGame") is not None
                else None,
            }
        )
    if not parsed:
        raise ValueError("no valid player summary rows")
    return parsed


def upsert_summary_rows(
    analytics: Any,
    *,
    snapshot_date: date,
    rows: list[dict[str, Any]],
    raw_sha256: str,
    now: datetime,
) -> int:
    analytics._conn.execute("BEGIN TRANSACTION")
    try:
        analytics._conn.execute(
            "DELETE FROM player_season_summary "
            "WHERE snapshot_date = ? AND stage_id = ? AND field = ?",
            [snapshot_date, STAGE_ID, "Overall"],
        )
        for row in rows:
            analytics._conn.execute(
                """
                INSERT INTO player_season_summary (
                    snapshot_date, stage_id, field, whoscored_player_id, player_name,
                    whoscored_team_id, team_name, position, apps, mins_played, goals,
                    assists, yellow_cards, red_cards, rating, ranking, shots_per_game,
                    pass_success, aerial_won_per_game, raw_sha256, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    snapshot_date,
                    STAGE_ID,
                    "Overall",
                    row["whoscored_player_id"],
                    row["player_name"],
                    row["whoscored_team_id"],
                    row["team_name"],
                    row["position"],
                    row["apps"],
                    row["mins_played"],
                    row["goals"],
                    row["assists"],
                    row["yellow_cards"],
                    row["red_cards"],
                    row["rating"],
                    row["ranking"],
                    row["shots_per_game"],
                    row["pass_success"],
                    row["aerial_won_per_game"],
                    raw_sha256,
                    now,
                ],
            )
        analytics._conn.execute("COMMIT")
    except Exception:
        analytics._conn.execute("ROLLBACK")
        raise
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT_DEFAULT)
    parser.add_argument("--max-matches", type=int, default=4)
    parser.add_argument("--pause", type=float, default=4.5)
    parser.add_argument("--feed-pause", type=float, default=2.5)
    parser.add_argument("--wait-ms", type=int, default=2500)
    args = parser.parse_args(argv)

    mock = load_mock_module()
    root = args.root.expanduser().resolve()
    if root.exists():
        for child in list(root.iterdir()):
            if child.name.startswith(("ops.sqlite3", "analytics.duckdb")) or child.name in {
                "bronze",
                "profile",
                "trace.json",
                "summary.md",
                "network_log.json",
            }:
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
    root.mkdir(parents=True, exist_ok=True)
    profile_dir = root / "profile"
    profile_dir.mkdir(exist_ok=True)

    now = datetime.now(UTC).replace(microsecond=0)
    snapshot_date = now.date()
    sweep_date = snapshot_date
    started_perf = time.perf_counter()
    last_action = 0.0

    data_requests: list[dict[str, Any]] = []
    network_events: list[dict[str, Any]] = []
    blocked: dict[str, int] = {}
    blocked_total = 0
    route_state = {"allow_feed": False}
    network_log: dict[str, Any] = {
        "started_at": now.isoformat(),
        "browser": "Patchright + system Microsoft Edge headed offscreen",
        "edge_path": EDGE,
        "root": str(root),
        "data_requests": data_requests,
        "network_events": network_events,
        "blocked": blocked,
        "blocked_total": 0,
    }

    def record_data_request(
        label: str, url: str, status: int | None, raw: bytes, artifact: dict[str, Any]
    ) -> None:
        data_requests.append(
            {
                "label": label,
                "url": url,
                "status": status,
                "decoded_bytes": len(raw),
                "gzip_bytes": artifact["gzip_bytes"],
                "raw_sha256": artifact["raw_sha256"],
                "bronze_path": artifact["path"],
            }
        )

    def pace(seconds: float) -> None:
        nonlocal last_action
        delay = seconds - (time.perf_counter() - last_action)
        if delay > 0:
            time.sleep(delay)
        last_action = time.perf_counter()

    def route_handler(route: Any) -> None:
        nonlocal blocked_total
        request = route.request
        url = request.url.lower()
        resource_type = request.resource_type
        reason = None
        if resource_type in {"image", "media", "font", "stylesheet"}:
            reason = f"type:{resource_type}"
        elif any(marker in url for marker in BLOCKED_URL_MARKERS):
            reason = "tracker-or-accounts"
        elif "/statisticsfeed/" in url and not route_state["allow_feed"]:
            reason = "initial-auto-feed-blocked"
        if reason is not None:
            blocked_total += 1
            blocked[reason] = blocked.get(reason, 0) + 1
            route.abort()
            return
        route.continue_()

    def on_response(response: Any) -> None:
        try:
            request = response.request
            network_events.append(
                {
                    "url": response.url,
                    "status": response.status,
                    "resource_type": request.resource_type,
                    "method": request.method,
                }
            )
        except Exception:
            pass

    ops = mock.MockOpsStore(root / "ops.sqlite3", post_match_offset_minutes=125)
    analytics = mock.MockAnalyticsStore(root / "analytics.duckdb")
    ensure_fanout_tables(analytics)
    conn = sqlite3.connect(root / "ops.sqlite3")
    conn.row_factory = sqlite3.Row
    mock.create_checkpoint_schema(conn)

    trace: dict[str, Any] = {
        "run": {
            "started_at": now.isoformat(),
            "root": str(root),
            "live_network": True,
            "source": "whoscored",
            "stage_id": STAGE_ID,
            "competition_id": COMPETITION_ID,
            "season_id": SEASON_ID,
        },
        "status": "running",
    }

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=EDGE, headless=False, args=LAUNCH_ARGS)
            context = browser.new_context(viewport={"width": 1280, "height": 800}, locale="en-US")
            page = context.new_page()
            page.set_default_timeout(60_000)
            page.route("**/*", route_handler)
            page.on("response", on_response)

            # 1) Fixture discovery (live EPL monthly fixtures page).
            pace(args.pause)
            status, final_url, raw_fixtures, title = capture_page(
                page, EPL_FIXTURES_URL, wait_ms=3000, expect_marker="scoresBtn-"
            )
            fixtures_artifact = mock.land_gzip_artifact(
                root,
                "bronze/competition/fixtures_stage_25544.html.gz",
                raw_fixtures,
            )
            record_data_request(
                "fixtures_discovery", final_url, status, raw_fixtures, fixtures_artifact
            )
            all_finished = parse_finished_matches(raw_fixtures.decode("utf-8", errors="replace"))
            selected = all_finished[-args.max_matches :]
            if len(selected) < args.max_matches:
                raise RuntimeError(
                    f"only found {len(all_finished)} finished EPL matches on fixtures page"
                )
            trace["fixtures"] = {
                "url": final_url,
                "status": status,
                "title": title,
                "html_bytes": len(raw_fixtures),
                "artifact": fixtures_artifact,
                "finished_matches_on_page": len(all_finished),
                "selected": selected,
            }

            # 2) Enqueue selected matches in SQLite.
            enqueued = []
            for match in selected:
                kickoff = datetime.fromisoformat(match["kickoff_estimate_utc"])
                inserted = ops.enqueue(
                    match["whoscored_match_id"],
                    kickoff,
                    whoscored_competition_id=COMPETITION_ID,
                    whoscored_season_id=SEASON_ID,
                    now=now,
                )
                enqueued.append(
                    {
                        "match_id": match["whoscored_match_id"],
                        "inserted": inserted,
                        "kickoff_estimate_utc": match["kickoff_estimate_utc"],
                    }
                )
            trace["enqueue"] = {
                "rule": "next_check_at = kickoff_utc + 125 minutes",
                "matches": enqueued,
            }

            # 3) Match centre fetch -> Bronze -> fetched -> parse/upsert -> parsed.
            selected_by_id = {item["whoscored_match_id"]: item for item in selected}
            match_runtimes: list[dict[str, Any]] = []
            while True:
                item = ops.claim_next_due(now=now)
                if item is None:
                    break
                job = item.job
                match_id = job.whoscored_match_id
                meta = selected_by_id.get(match_id)
                if meta is None:
                    raise RuntimeError(f"claimed unexpected match {match_id}")
                pace(args.pause)
                match_url = f"https://www.whoscored.com/Matches/{match_id}/Live/"
                m_status, m_final_url, raw_match, m_title = capture_page(
                    page, match_url, wait_ms=args.wait_ms, expect_marker="matchCentreData"
                )
                artifact = mock.land_gzip_artifact(
                    root,
                    f"bronze/match_html/match_id={match_id}/match.html.gz",
                    raw_match,
                )
                record_data_request(f"match:{match_id}", m_final_url, m_status, raw_match, artifact)
                ops.mark_fetched(
                    match_id,
                    raw_path=artifact["path"],
                    raw_sha256=artifact["raw_sha256"],
                    now=now,
                )
                landed = mock.read_gzip_artifact(root, artifact)
                match_centre_bytes, match_data = mock.extract_match_centre_payload(landed)
                parsed = mock.parse_match_centre_data(
                    match_id,
                    match_data,
                    raw_sha256=artifact["raw_sha256"],
                    updated_at=now,
                )
                analytics.upsert_match(parsed, now=now)
                details = match_details_row(match_id, match_data, artifact["raw_sha256"], now)
                upsert_match_details(analytics, details)
                ops.mark_parsed(match_id, now=now)
                # Correct the discovery-date estimate with the match page's startTime.
                actual_kickoff = details.get("kickoff_utc")
                if actual_kickoff is not None:
                    with sqlite3.connect(root / "ops.sqlite3") as kick_conn:
                        kick_conn.execute(
                            "UPDATE scrape_jobs SET kickoff_time = ?, updated_at = ? "
                            "WHERE whoscored_match_id = ?",
                            (mock.to_iso(actual_kickoff), mock.to_iso(now), match_id),
                        )
                match_runtimes.append(
                    {
                        "match_id": match_id,
                        "home": details["home_team_name"],
                        "away": details["away_team_name"],
                        "score": details["ft_score"],
                        "url": m_final_url,
                        "status": m_status,
                        "title": m_title,
                        "html_bytes": len(raw_match),
                        "html_gzip_bytes": artifact["gzip_bytes"],
                        "match_centre_json_bytes": len(match_centre_bytes),
                        "match_centre_json_gzip_bytes": len(mock.gzip_compress(match_centre_bytes)),
                        "bronze_path": artifact["path"],
                        "raw_sha256": artifact["raw_sha256"],
                        "player_rows": len(parsed.player_rows),
                        "event_rows": len(parsed.event_rows),
                        "summary": parsed.summary,
                        "details": {
                            k: (v.isoformat() if isinstance(v, datetime) else v)
                            for k, v in details.items()
                        },
                    }
                )
            trace["matches"] = match_runtimes

            # 4) Competition table fanout: live EPL stage page -> standings_snapshots.
            pace(args.pause)
            c_status, c_final_url, raw_standings, c_title = capture_page(
                page,
                EPL_STAGE_URL,
                wait_ms=args.wait_ms,
                expect_marker="standings-25544-grid",
                dom_selector="#standings-25544-content tr[data-team-id]",
            )
            standings_artifact = mock.land_gzip_artifact(
                root,
                "bronze/standings/stage_id=25544/standings.html.gz",
                raw_standings,
            )
            record_data_request(
                "competition_standings", c_final_url, c_status, raw_standings, standings_artifact
            )
            standings_spec = mock.FixtureSpec(
                league="Premier League",
                match_id=0,
                stage_id=STAGE_ID,
                competition_id=COMPETITION_ID,
                season_id=SEASON_ID,
                match_filename="",
                standings_filename="live_stage_25544.html",
                local_utc_offset_hours=0,
            )
            standings_meta, standings_payload = mock.parse_standings_html(
                raw_standings, standings_spec, snapshot_date
            )
            standings_rows = analytics.upsert_standings(
                standings_payload,
                raw_sha256=standings_artifact["raw_sha256"],
                observed_at=now,
            )
            trace["competition"] = {
                "url": c_final_url,
                "status": c_status,
                "title": c_title,
                "html_bytes": len(raw_standings),
                "artifact": standings_artifact,
                "table_id": standings_meta["table_id"],
                "rows": standings_rows,
                "unique_teams": standings_meta["unique_team_count"],
            }

            # 5) Player table fanout: one page load + Summary batch + 6 xG states.
            pace(args.pause)
            route_state["allow_feed"] = False
            p_status, p_final_url, raw_player_page, p_title = capture_page(
                page, EPL_PLAYER_URL, wait_ms=3000, expect_marker="playerstatistics"
            )
            player_page_artifact = mock.land_gzip_artifact(
                root,
                "bronze/player_stats/page.html.gz",
                raw_player_page,
            )
            record_data_request(
                "player_stats_page", p_final_url, p_status, raw_player_page, player_page_artifact
            )
            page.wait_for_timeout(1200)
            route_state["allow_feed"] = True

            feed_results: list[dict[str, Any]] = []
            # 5a) Summary table: 474 rows in one call.
            summary_spec = mock.SweepSpec(
                entity_scope="player",
                stage_id=STAGE_ID,
                category="summary",
                subcategory="all",
                field="Overall",
                accumulation="per_game",
                named_state="summary_overall",
                filter_key="incPens=none",
                inc_pens=False,
                against=False,
                request_params={
                    "category": "summary",
                    "subcategory": "all",
                    "statsAccumulationType": "0",
                    "field": "Overall",
                    "stageId": str(STAGE_ID),
                    "isMinApp": "false",
                    "page": "1",
                    "numberOfPlayersToPick": "1000",
                    "incPens": "",
                },
            )
            summary_key = mock.checkpoint_key(summary_spec, sweep_date)
            mock.insert_pending_checkpoint(conn, summary_spec, sweep_date, now)
            pace(args.feed_pause)
            summary_url = build_player_url(summary_spec.request_params)
            s_status, s_raw = in_page_fetch(page, summary_url)
            summary_artifact = mock.land_gzip_artifact(
                root,
                "bronze/player_stats/stage_id=25544/summary_overall.json.gz",
                s_raw,
            )
            record_data_request("player_summary", summary_url, s_status, s_raw, summary_artifact)
            mock.mark_checkpoint_fetched(conn, summary_key, summary_artifact, now)
            summary_rows = parse_summary_rows(s_raw)
            summary_parsed = upsert_summary_rows(
                analytics,
                snapshot_date=snapshot_date,
                rows=summary_rows,
                raw_sha256=summary_artifact["raw_sha256"],
                now=now,
            )
            mock.mark_checkpoint_done(conn, summary_key, rows_parsed=summary_parsed, now=now)
            feed_results.append(
                {
                    "label": "player_summary",
                    "category": "summary",
                    "subcategory": "all",
                    "field": "Overall",
                    "status": s_status,
                    "decoded_bytes": len(s_raw),
                    "gzip_bytes": summary_artifact["gzip_bytes"],
                    "rows": summary_parsed,
                    "artifact": summary_artifact,
                }
            )

            # 5b) Six player xG states (2 penalty states x 3 venue splits).
            player_specs = [
                spec
                for spec in mock.build_sweep_plan([SimpleNamespace(stage_id=STAGE_ID)], sweep_date)
                if spec.entity_scope == "player"
            ]
            for spec in player_specs:
                key = mock.checkpoint_key(spec, sweep_date)
                mock.insert_pending_checkpoint(conn, spec, sweep_date, now)
                pace(args.feed_pause)
                params = dict(spec.request_params)
                params.update(
                    {
                        "isMinApp": "false",
                        "page": "1",
                        "numberOfPlayersToPick": "1000",
                    }
                )
                url = build_player_url(params)
                x_status, x_raw = in_page_fetch(page, url)
                x_artifact = mock.land_gzip_artifact(
                    root,
                    (
                        f"bronze/season_xg/stage_id=25544/player/field={spec.field}/"
                        f"incPens={int(spec.inc_pens)}/player_xg.json.gz"
                    ),
                    x_raw,
                )
                record_data_request(
                    f"player_xg:{spec.field}:{spec.named_state}", url, x_status, x_raw, x_artifact
                )
                mock.mark_checkpoint_fetched(conn, key, x_artifact, now)
                x_rows = parse_xg_rows(x_raw)
                values = [
                    (
                        snapshot_date,
                        STAGE_ID,
                        spec.field,
                        spec.filter_key,
                        spec.named_state,
                        row["whoscored_player_id"],
                        row["player_name"],
                        row["whoscored_team_id"],
                        row["team_name"],
                        row["position"],
                        row["matches_played"],
                        row["minutes_played"],
                        row["xg"],
                        row["xg_per90"],
                        x_artifact["raw_sha256"],
                        now,
                    )
                    for row in x_rows
                ]
                parsed_count = analytics.upsert_player_season_stats(
                    snapshot_date=snapshot_date,
                    stage_id=STAGE_ID,
                    field=spec.field,
                    filter_key=spec.filter_key,
                    rows=values,
                )
                mock.mark_checkpoint_done(conn, key, rows_parsed=parsed_count, now=now)
                feed_results.append(
                    {
                        "label": f"player_xg:{spec.field}:{spec.named_state}",
                        "category": spec.category,
                        "subcategory": spec.subcategory,
                        "field": spec.field,
                        "filter_key": spec.filter_key,
                        "named_state": spec.named_state,
                        "status": x_status,
                        "decoded_bytes": len(x_raw),
                        "gzip_bytes": x_artifact["gzip_bytes"],
                        "rows": parsed_count,
                        "artifact": x_artifact,
                    }
                )
            # 5c) Team xG table fanout: 9 calls (3 named states x 3 splits).
            pace(args.pause)
            route_state["allow_feed"] = False
            team_page_url = (
                "https://www.whoscored.com/regions/252/tournaments/2/seasons/11141/"
                "stages/25544/teamstatistics/england-premier-league-2026-2027"
            )
            t_status, t_final_url, raw_team_page, t_title = capture_page(
                page, team_page_url, wait_ms=3000, expect_marker="teamstatistics"
            )
            team_page_artifact = mock.land_gzip_artifact(
                root,
                "bronze/team_stats/page.html.gz",
                raw_team_page,
            )
            record_data_request(
                "team_stats_page", t_final_url, t_status, raw_team_page, team_page_artifact
            )
            page.wait_for_timeout(1200)
            route_state["allow_feed"] = True
            with contextlib.suppress(Exception):
                page.click('a[href="#stage-team-stats-xg"]', timeout=8000)
                page.wait_for_timeout(2500)

            team_results: list[dict[str, Any]] = []
            team_specs = [
                spec
                for spec in mock.build_sweep_plan([SimpleNamespace(stage_id=STAGE_ID)], sweep_date)
                if spec.entity_scope == "team"
            ]
            for spec in team_specs:
                key = mock.checkpoint_key(spec, sweep_date)
                mock.insert_pending_checkpoint(conn, spec, sweep_date, now)
                conn.commit()
                pace(args.feed_pause)
                team_url = build_team_url(spec.request_params)
                try:
                    tt_status, tt_raw = in_page_fetch(page, team_url)
                except GateError as exc:
                    conn.execute(
                        "DELETE FROM stats_checkpoints WHERE sweep_date = ? AND entity_scope = ? "
                        "AND stage_id = ? AND category = ? AND subcategory = ? AND field = ? "
                        "AND accumulation = ? AND filter_key = ?",
                        key,
                    )
                    conn.commit()
                    team_results.append(
                        {
                            "label": f"team_xg:{spec.field}:{spec.named_state}",
                            "category": spec.category,
                            "subcategory": spec.subcategory,
                            "field": spec.field,
                            "filter_key": spec.filter_key,
                            "named_state": spec.named_state,
                            "status": "failed_soft_404",
                            "error": str(exc),
                        }
                    )
                    continue
                tt_artifact = mock.land_gzip_artifact(
                    root,
                    (
                        f"bronze/season_xg/stage_id=25544/team/field={spec.field}/"
                        f"incPens={int(spec.inc_pens)}/against={int(spec.against)}/team_xg.json.gz"
                    ),
                    tt_raw,
                )
                record_data_request(
                    f"team_xg:{spec.field}:{spec.named_state}",
                    team_url,
                    tt_status,
                    tt_raw,
                    tt_artifact,
                )
                mock.mark_checkpoint_fetched(conn, key, tt_artifact, now)
                tt_rows = parse_team_xg_rows(tt_raw)
                tt_values = [
                    (
                        snapshot_date,
                        STAGE_ID,
                        spec.field,
                        spec.filter_key,
                        spec.named_state,
                        row["whoscored_team_id"],
                        row["team_name"],
                        row["matches_played"],
                        row["xg"],
                        row["xg_per_match"],
                        tt_artifact["raw_sha256"],
                        now,
                    )
                    for row in tt_rows
                ]
                tt_parsed = analytics.upsert_team_season_stats(
                    snapshot_date=snapshot_date,
                    stage_id=STAGE_ID,
                    field=spec.field,
                    filter_key=spec.filter_key,
                    rows=tt_values,
                )
                mock.mark_checkpoint_done(conn, key, rows_parsed=tt_parsed, now=now)
                team_results.append(
                    {
                        "label": f"team_xg:{spec.field}:{spec.named_state}",
                        "category": spec.category,
                        "subcategory": spec.subcategory,
                        "field": spec.field,
                        "filter_key": spec.filter_key,
                        "named_state": spec.named_state,
                        "status": tt_status,
                        "decoded_bytes": len(tt_raw),
                        "gzip_bytes": tt_artifact["gzip_bytes"],
                        "rows": tt_parsed,
                        "artifact": tt_artifact,
                    }
                )
            trace["team_table"] = {
                "page_url": t_final_url,
                "page_status": t_status,
                "page_title": t_title,
                "page_artifact": team_page_artifact,
                "feeds": team_results,
            }
            trace["player_table"] = {
                "page_url": p_final_url,
                "page_status": p_status,
                "page_title": p_title,
                "page_artifact": player_page_artifact,
                "feeds": feed_results,
            }

            context.close()
            browser.close()

        # 6) Verification and samples.
        ops_ro = mock.MockOpsStore(root / "ops.sqlite3", post_match_offset_minutes=125)
        analytics_ro = mock.MockAnalyticsStore(root / "analytics.duckdb")
        conn_ro = sqlite3.connect(root / "ops.sqlite3")
        conn_ro.row_factory = sqlite3.Row
        try:
            jobs = [mock._job_to_dict(job) for job in ops_ro.list_jobs()]
            events = ops_ro.list_events()
            checkpoints = mock.list_checkpoints(conn_ro)
            table_counts = {
                table: int(analytics_ro.query_dicts(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"])
                for table in (
                    "player_match_stats",
                    "match_events",
                    "standings_snapshots",
                    "team_season_stats",
                    "player_season_stats",
                    "match_details",
                    "player_season_summary",
                )
            }
            match_details_rows = analytics_ro.query_dicts(
                "SELECT whoscored_match_id, home_team_name, away_team_name, ft_score, ht_score, "
                "status_code, period_code, max_period, elapsed, start_date, start_time, "
                "kickoff_utc, attendance, venue_name, referee_name, home_manager, away_manager, "
                "home_formation, away_formation FROM match_details ORDER BY whoscored_match_id"
            )
            player_samples = analytics_ro.query_dicts(
                "SELECT p.whoscored_match_id, p.whoscored_player_id, p.whoscored_team_id, "
                "p.side, p.player_name, "
                "COALESCE(CASE WHEN p.side = 'home' THEN d.home_team_name "
                "ELSE d.away_team_name END, '') AS team_name, "
                "p.position, p.is_starter, p.appeared, p.minutes_played, p.goals, p.assists, "
                "p.yellow_cards, p.red_cards, p.shots_total, p.passes_total, p.final_rating "
                "FROM player_match_stats p LEFT JOIN match_details d "
                "ON p.whoscored_match_id = d.whoscored_match_id "
                "WHERE p.goals > 0 OR p.assists > 0 OR p.red_cards > 0 "
                "ORDER BY p.whoscored_match_id, p.goals DESC, p.assists DESC, p.player_name "
                "LIMIT 30"
            )
            event_counts = analytics_ro.query_dicts(
                "SELECT whoscored_match_id, COUNT(*) AS events, "
                "COUNT(DISTINCT source_event_id) AS distinct_event_ids, "
                "SUM(CASE WHEN event_type = 'Goal' THEN 1 ELSE 0 END) AS goal_events, "
                "SUM(CASE WHEN event_type = 'Card' THEN 1 ELSE 0 END) AS card_events "
                "FROM match_events GROUP BY whoscored_match_id ORDER BY whoscored_match_id"
            )
            event_samples = analytics_ro.query_dicts(
                "SELECT whoscored_match_id, source_event_id, source_event_seq, minute, "
                "expanded_minute, event_type, outcome_type, player_id, related_player_id, "
                "x, y, is_goal, is_shot FROM match_events "
                "WHERE event_type IN ('Goal', 'Card', 'SubstitutionOn', 'SubstitutionOff') "
                "ORDER BY whoscored_match_id, expanded_minute, source_event_seq LIMIT 30"
            )
            standings_samples = analytics_ro.query_dicts(
                "SELECT whoscored_competition_id, whoscored_season_id, snapshot_date, "
                "whoscored_team_id, team_name, rank, played, won, drawn, lost, goals_for, "
                "goals_against, goal_difference, points, form FROM standings_snapshots "
                "ORDER BY rank LIMIT 10"
            )
            summary_samples = analytics_ro.query_dicts(
                "SELECT whoscored_player_id, player_name, team_name, position, apps, mins_played, "
                "goals, assists, rating, ranking FROM player_season_summary "
                "ORDER BY ranking LIMIT 10"
            )
            xg_state_counts = analytics_ro.query_dicts(
                "SELECT field, filter_key, named_state, COUNT(*) AS rows, "
                "ROUND(SUM(xg), 3) AS total_xg FROM player_season_stats "
                "GROUP BY field, filter_key, named_state ORDER BY field, named_state"
            )
            xg_samples = analytics_ro.query_dicts(
                "SELECT whoscored_player_id, player_name, team_name, position, matches_played, "
                "minutes_played, xg, xg_per90, field, named_state, filter_key "
                "FROM player_season_stats WHERE field = 'Overall' "
                "ORDER BY xg DESC, player_name LIMIT 12"
            )
            summary_duplicate_player_ids = analytics_ro.query_dicts(
                "SELECT whoscored_player_id, COUNT(*) AS rows, "
                "COUNT(DISTINCT whoscored_team_id) AS teams FROM player_season_summary "
                "GROUP BY whoscored_player_id HAVING COUNT(*) > 1 ORDER BY whoscored_player_id"
            )
        finally:
            conn_ro.close()
            ops_ro.close()
            analytics_ro.close()

        finished_at = datetime.now(UTC).replace(microsecond=0)
        runtime = round(time.perf_counter() - started_perf, 3)
        trace.update(
            {
                "status": "completed",
                "finished_at": finished_at.isoformat(),
                "runtime_seconds": runtime,
                "jobs": jobs,
                "job_events_count": len(events),
                "job_events": events,
                "checkpoints": checkpoints,
                "checkpoint_status_counts": mock.checkpoint_status_counts(conn),
                "table_counts": table_counts,
                "fanouts": {
                    "match_details": match_details_rows,
                    "match_center": {
                        "player_samples": player_samples,
                        "event_counts": event_counts,
                        "event_samples": event_samples,
                    },
                    "competition": {
                        "snapshot_date": snapshot_date.isoformat(),
                        "rows": standings_rows,
                        "samples": standings_samples,
                    },
                    "player_table": {
                        "summary_rows": summary_parsed,
                        "summary_samples": summary_samples,
                        "summary_duplicate_player_ids": summary_duplicate_player_ids,
                        "xg_state_counts": xg_state_counts,
                        "xg_samples": xg_samples,
                    },
                },
                "requests": {
                    "explicit_data_requests": data_requests,
                    "explicit_data_request_count": len(data_requests),
                    "network_events_count": len(network_events),
                    "blocked_total": blocked_total,
                    "blocked": blocked,
                },
            }
        )
        (root / "trace.json").write_text(
            json.dumps(trace, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
        )
        network_log["finished_at"] = finished_at.isoformat()
        network_log["blocked_total"] = blocked_total
        network_log["blocked"] = blocked
        network_log["network_events"] = network_events
        (root / "network_log.json").write_text(
            json.dumps(network_log, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        summary = build_summary_markdown(trace)
        (root / "summary.md").write_text(summary, encoding="utf-8")
        print(summary)
        return 0
    except (GateError, PlaywrightError, Exception) as exc:
        trace["status"] = "failed"
        trace["error"] = f"{type(exc).__name__}: {exc}"
        trace["runtime_seconds"] = round(time.perf_counter() - started_perf, 3)
        trace["requests"] = {
            "explicit_data_requests": data_requests,
            "explicit_data_request_count": len(data_requests),
            "network_events_count": len(network_events),
            "blocked_total": blocked_total,
            "blocked": blocked,
        }
        (root / "trace.json").write_text(
            json.dumps(trace, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
        )
        network_log["finished_at"] = datetime.now(UTC).replace(microsecond=0).isoformat()
        network_log["blocked_total"] = blocked_total
        network_log["blocked"] = blocked
        network_log["network_events"] = network_events
        network_log["error"] = trace["error"]
        (root / "network_log.json").write_text(
            json.dumps(network_log, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(
            json.dumps({"status": "failed", "error": trace["error"], "root": str(root)}, indent=2)
        )
        raise
    finally:
        with contextlib_suppress():
            conn.close()
        with contextlib_suppress():
            ops.close()
        with contextlib_suppress():
            analytics.close()


class contextlib_suppress:
    """Tiny local suppress helper to keep the script import list focused."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *args: object) -> bool:
        return True


def build_summary_markdown(trace: dict[str, Any]) -> str:
    """Render the human-readable live run summary from the trace."""
    run = trace["run"]
    lines = [
        "# Live Phase 1 V1 simulation — 4 Premier League matches + fanouts",
        "",
        f"- Status: **{trace.get('status')}**",
        f"- Started: `{run['started_at']}`",
        f"- Runtime: **{trace.get('runtime_seconds')} s**",
        f"- Root: `{trace.get('run', {}).get('root', '')}`",
        "",
    ]
    if trace.get("status") != "completed":
        lines.append(f"Error: `{trace.get('error')}`")
        return "\n".join(lines) + "\n"

    fixtures = trace["fixtures"]
    lines += [
        "## Fixture discovery",
        "",
        f"- URL: `{fixtures['url']}`",
        f"- HTTP {fixtures['status']} · HTML {fixtures['html_bytes']:,} B · "
        f"gzip {fixtures['artifact']['gzip_bytes']:,} B",
        f"- Finished matches on page: {fixtures['finished_matches_on_page']}; selected: "
        + ", ".join(str(m["whoscored_match_id"]) for m in fixtures["selected"]),
        "",
        "## Match details + match centre (one document per match)",
        "",
        "| Match | Fixture | Score | HTML raw B | HTML gzip B | Players | Events |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for m in trace["matches"]:
        lines.append(
            f"| {m['match_id']} | {m['home']} vs {m['away']} | {m['score']} | "
            f"{m['html_bytes']:,} | {m['html_gzip_bytes']:,} | "
            f"{m['player_rows']} | {m['event_rows']} |"
        )
    lines += [
        "",
        "### Match details fanout",
        "",
        "| Match | Kickoff (UTC) | Attendance | Venue | Referee | Formations |",
        "|---|---|---:|---|---|---|",
    ]
    for d in trace["fanouts"]["match_details"]:
        lines.append(
            f"| {d['whoscored_match_id']} | {d.get('kickoff_utc') or d.get('start_time')} | "
            f"{d.get('attendance')} | {d.get('venue_name')} | {d.get('referee_name')} | "
            f"{d.get('home_formation')} / {d.get('away_formation')} |"
        )
    lines += [
        "",
        "### Match centre fanout — event counts",
        "",
        "| Match | Events | Distinct source_event_id | Goal events | Card events |",
        "|---|---:|---:|---:|---:|",
    ]
    for e in trace["fanouts"]["match_center"]["event_counts"]:
        lines.append(
            f"| {e['whoscored_match_id']} | {e['events']} | {e['distinct_event_ids']} | "
            f"{e['goal_events']} | {e['card_events']} |"
        )
    lines += [
        "",
        "### Match centre fanout — sample players",
        "",
        "| Match | Player | Team | Min | G | A | YC | RC | Shots | Rating |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for p in trace["fanouts"]["match_center"]["player_samples"][:16]:
        lines.append(
            f"| {p['whoscored_match_id']} | {p['player_name']} | {p['team_name']} | "
            f"{p['minutes_played']} | {p['goals']} | {p['assists']} | {p['yellow_cards']} | "
            f"{p['red_cards']} | {p['shots_total']} | {p['final_rating']} |"
        )
    comp = trace["fanouts"]["competition"]
    lines += [
        "",
        "## Competition fanout — Overall standings",
        "",
        f"- Snapshot `{comp['snapshot_date']}` · rows {comp['rows']} · "
        f"table `{trace['competition']['table_id']}`",
        "",
        "| Rank | Team | P | W | D | L | GF | GA | GD | Pts | Form |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in comp["samples"][:8]:
        lines.append(
            f"| {r['rank']} | {r['team_name']} | {r['played']} | {r['won']} | {r['drawn']} | "
            f"{r['lost']} | {r['goals_for']} | {r['goals_against']} | {r['goal_difference']} | "
            f"{r['points']} | {r['form']} |"
        )
    team_fan = trace.get("fanouts", {}).get("team_table")
    if team_fan:
        lines += [
            "",
            "## Team xG table fanout",
            "",
        ]
        for x in team_fan.get("state_counts", []):
            lines.append(
                f"- {x['field']}/{x['named_state']} ({x['filter_key']}): "
                f"{x['rows']} rows · ΣxG {x['total_xg']}"
            )
        lines += [
            "",
            "| Team | Matches | xG | xG/Match |",
            "|---|---:|---:|---:|",
        ]
        for r in team_fan.get("overall_all_for_samples", [])[:6]:
            lines.append(
                f"| {r['team_name']} | {r['matches_played']} | {r['xg']:.4f} | "
                f"{r['xg_per_match']:.4f} |"
            )
        lines += ["", f"Note: {trace.get('team_table', {}).get('note', '')}"]
    pt = trace["fanouts"]["player_table"]
    lines += [
        "",
        "## Player table fanout",
        "",
        f"- Summary table rows: **{pt['summary_rows']}**",
        "- xG states: "
        + ", ".join(
            f"{x['field']}/{x['named_state']}={x['rows']} rows (ΣxG {x['total_xg']})"
            for x in pt["xg_state_counts"]
        ),
        "",
        "### Summary top 8 by rating",
        "",
        "| Rank | Player | Team | Pos | Apps | Min | G | A | Rating |",
        "|---:|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in pt["summary_samples"][:8]:
        lines.append(
            f"| {r['ranking']} | {r['player_name']} | {r['team_name']} | {r['position']} | "
            f"{r['apps']} | {r['mins_played']} | {r['goals']} | {r['assists']} | {r['rating']} |"
        )
    lines += [
        "",
        "### Player xG Overall top 8",
        "",
        "| Player | Team | Apps | Min | xG | xG/90 | State | Filter |",
        "|---|---|---:|---:|---:|---:|---|---|",
    ]
    seen_players: set[int] = set()
    for r in pt["xg_samples"]:
        if r["whoscored_player_id"] in seen_players:
            continue
        seen_players.add(r["whoscored_player_id"])
        lines.append(
            f"| {r['player_name']} | {r['team_name']} | {r['matches_played']} | "
            f"{r['minutes_played']} | {r['xg']:.4f} | {r['xg_per90']:.4f} | "
            f"{r['named_state']} | {r['filter_key']} |"
        )
        if len(seen_players) >= 8:
            break
    req = trace["requests"]
    lines += [
        "",
        "## Request / storage evidence",
        "",
        f"- Explicit data requests: **{req['explicit_data_request_count']}** "
        f"(1 fixtures + 4 matches + 1 standings + 1 player page + 7 feeds)",
        f"- Browser network responses observed: {req['network_events_count']}",
        f"- Aborted asset/tracker requests: {req['blocked_total']}",
        f"- Table counts: `{json.dumps(trace['table_counts'], sort_keys=True)}`",
        f"- Checkpoints: `{json.dumps(trace['checkpoint_status_counts'], sort_keys=True)}`",
        "",
        "## Explicit data request ledger",
        "",
        "| # | Label | HTTP | Raw B | Gzip B |",
        "|---:|---|---:|---:|---:|",
    ]
    for index, item in enumerate(req["explicit_data_requests"], 1):
        lines.append(
            f"| {index} | {item['label']} | {item['status']} | "
            f"{item['decoded_bytes']:,} | {item['gzip_bytes']:,} |"
        )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main())
