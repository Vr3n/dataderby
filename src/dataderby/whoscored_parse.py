"""Strict parsers for live WhoScored match HTML and rendered standings DOM.

The parser layer is pure and offline-testable. It turns raw source bytes into
the canonical Pydantic contracts used by the pipeline; it never performs
network I/O and never writes to SQLite or DuckDB.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from html import unescape
from html.parser import HTMLParser
from typing import Any

from dataderby.models import MatchPayload, PlayerMatchStat, StandingsPayload, StandingsRow

FULL_TIME_STATUS_CODE = 6
_MONTH_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_FIXTURES_JSON_PATTERN = re.compile(
    r"<script\b[^>]*\bdata-hypernova-key=[\"']tournamentfixtures[\"'][^>]*>(.*?)</script>",
    re.S,
)


class MatchCentreDataError(ValueError):
    """Raised when a match page has no usable ``matchCentreData`` object."""


@dataclass(frozen=True)
class MatchPageStatus:
    """Structured status fields read from ``matchCentreData``."""

    is_finished: bool
    status_code: int | None
    period_code: int | None
    max_period: int | None
    extra_minutes: int
    ft_score: str | None


@dataclass(frozen=True)
class FixtureMatch:
    """One finished WhoScored fixture discovered from a monthly fixtures page."""

    whoscored_match_id: int
    kickoff_utc: str
    home_team_name: str
    away_team_name: str
    score: str


@dataclass(frozen=True)
class StandingsParseResult:
    """Validated standings payload plus parser evidence metadata."""

    payload: StandingsPayload
    table_id: str
    tbody_ids: tuple[str, ...]
    header_cells: tuple[str, ...]
    row_count: int


def decode_html(raw: bytes) -> str:
    """Decode captured HTML as UTF-8, falling back to cp1252."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def extract_match_centre_data(raw_html: bytes) -> dict[str, Any]:
    """Brace-match and decode the embedded ``matchCentreData`` object."""
    marker = re.search(rb"matchCentreData\s*:\s*", raw_html)
    if marker is None:
        raise MatchCentreDataError("matchCentreData marker not found")
    start = marker.end()
    if raw_html[start : start + 1] != b"{":
        snippet = raw_html[start : start + 16].decode("utf-8", errors="replace")
        raise MatchCentreDataError(f"matchCentreData is not an object (starts with {snippet!r})")
    depth = 0
    in_string = False
    escaped = False
    end: int | None = None
    for index in range(start, len(raw_html)):
        byte = raw_html[index]
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:
                escaped = True
            elif byte == 0x22:
                in_string = False
        else:
            if byte == 0x22:
                in_string = True
            elif byte == 0x7B:
                depth += 1
            elif byte == 0x7D:
                depth -= 1
                if depth == 0:
                    end = index + 1
                    break
    if end is None:
        raise MatchCentreDataError("unterminated matchCentreData object")
    try:
        decoded = json.loads(raw_html[start:end].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MatchCentreDataError(f"invalid matchCentreData JSON: {exc}") from exc
    if not isinstance(decoded, dict):
        raise MatchCentreDataError("matchCentreData did not decode to an object")
    return decoded


def parse_match_status(match_data: dict[str, Any]) -> MatchPageStatus:
    """Read structured full-time/extra-time fields from ``matchCentreData``."""
    status_code = _optional_int(match_data.get("statusCode"))
    period_code = _optional_int(match_data.get("periodCode"))
    max_period = _optional_int(match_data.get("maxPeriod"))
    elapsed = match_data.get("elapsed")
    elapsed_text = str(elapsed).strip().upper() if elapsed is not None else ""
    is_finished = status_code == FULL_TIME_STATUS_CODE or (
        status_code is None and elapsed_text == "FT"
    )
    max_minute = _optional_int(match_data.get("expandedMaxMinute")) or _optional_int(
        match_data.get("maxMinute")
    )
    extra_minutes = max(0, (max_minute or 0) - 90) if not is_finished else 0
    ft_score = match_data.get("ftScore")
    return MatchPageStatus(
        is_finished=is_finished,
        status_code=status_code,
        period_code=period_code,
        max_period=max_period,
        extra_minutes=extra_minutes,
        ft_score=str(ft_score) if ft_score is not None else None,
    )


def parse_finished_fixtures_for_month(raw_html: bytes, *, month: str) -> tuple[FixtureMatch, ...]:
    """Parse finished fixtures for one ``YYYY-MM`` month from fixtures HTML.

    The parser prefers the embedded ``tournamentfixtures`` hypernova JSON block
    and falls back to the legacy server-rendered anchor markup used by the
    Premier League fixtures page. Matches are deduplicated by WhoScored match
    id and returned sorted by UTC kickoff and match id.

    Args:
        raw_html: Raw fixtures page bytes.
        month: Target month in ``YYYY-MM`` format.

    Returns:
        Finished fixtures whose UTC kickoff falls in ``month``.

    Raises:
        ValueError: If ``month`` is invalid or no fixtures page data is found.
    """
    validated_month = _validate_fixture_month(month)
    page_html = decode_html(raw_html)
    if not page_html.strip():
        raise ValueError("empty fixtures HTML")
    json_match = _FIXTURES_JSON_PATTERN.search(page_html)
    if json_match is not None:
        matches = _parse_fixtures_hypernova_json(json_match.group(1), month=validated_month)
    else:
        matches = _parse_fixtures_anchor_html(page_html, month=validated_month)
    unique: dict[int, FixtureMatch] = {}
    for match in matches:
        unique.setdefault(match.whoscored_match_id, match)
    return tuple(
        sorted(unique.values(), key=lambda item: (item.kickoff_utc, item.whoscored_match_id))
    )


def _validate_fixture_month(month: str) -> str:
    if not isinstance(month, str) or not _MONTH_PATTERN.fullmatch(month):
        raise ValueError(f"invalid month (expected YYYY-MM): {month!r}")
    try:
        datetime.strptime(month, "%Y-%m")
    except ValueError as exc:
        raise ValueError(f"invalid month (expected YYYY-MM): {month!r}") from exc
    return month


def _normalize_kickoff_utc(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_fixtures_hypernova_json(body: str, *, month: str) -> list[FixtureMatch]:
    payload_text = body.strip()
    if payload_text.startswith("<!--"):
        payload_text = payload_text[4:]
    if payload_text.endswith("-->"):
        payload_text = payload_text[:-3]
    payload_text = payload_text.strip()
    try:
        decoded = json.loads(payload_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid tournamentfixtures JSON: {exc}") from exc
    match_lists = _fixture_match_lists(decoded)
    if not match_lists:
        raise ValueError("no matches list in tournamentfixtures JSON")
    raw_matches = [item for items in match_lists for item in items]
    if not raw_matches:
        raise ValueError("no fixtures found in tournamentfixtures JSON")
    parsed: list[FixtureMatch] = []
    for raw_match in raw_matches:
        if not isinstance(raw_match, dict):
            continue
        match = _fixture_from_json_match(raw_match, month=month)
        if match is not None:
            parsed.append(match)
    return parsed


def _fixture_match_lists(decoded: Any) -> list[list[Any]]:
    if not isinstance(decoded, dict):
        return []
    lists: list[list[Any]] = []
    top_level_matches = decoded.get("matches")
    if isinstance(top_level_matches, list):
        lists.append(top_level_matches)
    tournaments = decoded.get("tournaments")
    if isinstance(tournaments, list):
        for tournament in tournaments:
            if not isinstance(tournament, dict):
                continue
            matches = tournament.get("matches")
            if isinstance(matches, list):
                lists.append(matches)
    return lists


def _fixture_from_json_match(match: dict[str, Any], *, month: str) -> FixtureMatch | None:
    if not _json_match_is_finished(match):
        return None
    kickoff = _normalize_kickoff_utc(match.get("startTimeUtc"))
    if kickoff is None:
        kickoff = _normalize_kickoff_utc(match.get("startTime"))
    if kickoff is None or not kickoff.startswith(f"{month}-"):
        return None
    try:
        match_id = _optional_int(match.get("id"))
        home_score = _optional_int(match.get("homeScore"))
        away_score = _optional_int(match.get("awayScore"))
    except ValueError:
        return None
    home_name = _clean_text(match.get("homeTeamName"))
    away_name = _clean_text(match.get("awayTeamName"))
    if (
        match_id is None
        or home_score is None
        or away_score is None
        or not home_name
        or not away_name
    ):
        return None
    return FixtureMatch(
        whoscored_match_id=match_id,
        kickoff_utc=kickoff,
        home_team_name=home_name,
        away_team_name=away_name,
        score=f"{home_score}-{away_score}",
    )


def _json_match_is_finished(match: dict[str, Any]) -> bool:
    elapsed = match.get("elapsed")
    elapsed_text = str(elapsed).strip().upper() if elapsed is not None else ""
    if elapsed_text == "FT":
        return True
    try:
        status_code = _optional_int(match.get("status"))
    except ValueError:
        status_code = None
    return status_code == FULL_TIME_STATUS_CODE


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(unescape(str(value)).split())


def _strip_tags(text: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", text).split())


def _fixture_date_headers(page_html: str) -> list[tuple[int, date]]:
    headers: list[tuple[int, date]] = []
    pattern = re.compile(r"Accordion-module_header[^>]*>\s*<div>\s*<span>([^<]+)</span>")
    for match in pattern.finditer(page_html):
        label = unescape(match.group(1)).strip().replace("Sept", "Sep")
        try:
            header_date = datetime.strptime(label, "%A, %b %d %Y").date()
        except ValueError:
            continue
        headers.append((match.start(), header_date))
    return headers


def _date_before(headers: list[tuple[int, date]], position: int) -> date | None:
    result: date | None = None
    for header_position, header_date in headers:
        if header_position < position:
            result = header_date
        else:
            break
    return result


def _parse_fixtures_anchor_html(page_html: str, *, month: str) -> list[FixtureMatch]:
    date_headers = _fixture_date_headers(page_html)
    anchors = list(re.finditer(r'<a\b[^>]*\bid="scoresBtn-(\d+)"[^>]*>(.*?)</a>', page_html, re.S))
    if not anchors:
        raise ValueError("no fixtures page data found")
    parsed: list[FixtureMatch] = []
    for anchor in anchors:
        block = page_html[max(0, anchor.start() - 1600) : anchor.end() + 1600]
        if "Match-module_FT" not in block:
            continue
        score_text = _strip_tags(anchor.group(2))
        if not re.fullmatch(r"\d+(?:\s*[-:]\s*|\s+)\d+", score_text):
            continue
        score_parts = re.findall(r"\d+", score_text)
        if len(score_parts) != 2:
            continue
        kickoff_date = _date_before(date_headers, anchor.start())
        if kickoff_date is None:
            continue
        kickoff = datetime(
            kickoff_date.year,
            kickoff_date.month,
            kickoff_date.day,
            tzinfo=UTC,
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        if not kickoff.startswith(f"{month}-"):
            continue
        tail = page_html[anchor.end() : anchor.end() + 1400]
        teams = [
            _clean_text(team)
            for team in re.findall(r"Match-module_teamNameText[^>]*>([^<]+)<", tail)
        ]
        if len(teams) < 2 or not teams[0] or not teams[1]:
            continue
        parsed.append(
            FixtureMatch(
                whoscored_match_id=int(anchor.group(1)),
                kickoff_utc=kickoff,
                home_team_name=teams[0],
                away_team_name=teams[1],
                score=f"{int(score_parts[0])}-{int(score_parts[1])}",
            )
        )
    return parsed


def parse_live_match_html(raw_html: bytes, *, expected_match_id: int) -> MatchPayload:
    """Map raw WhoScored match HTML into the canonical ``MatchPayload``.

    The live page carries many match-centre fields; this production slice maps
    the player identity and shot count needed by the core ``player_match_stats``
    contract. The raw HTML is still landed as Bronze evidence before parsing.
    """
    match_data = extract_match_centre_data(raw_html)
    status = parse_match_status(match_data)
    if not status.is_finished:
        raise ValueError(
            f"match {expected_match_id} is not full-time "
            f"(statusCode={status.status_code!r}, periodCode={status.period_code!r})"
        )
    players: list[PlayerMatchStat] = []
    seen_player_ids: set[int] = set()
    for side in ("home", "away"):
        team = match_data.get(side)
        if not isinstance(team, dict) or team.get("teamId") is None:
            raise ValueError(f"match {expected_match_id} missing {side} team")
        team_id = int(team["teamId"])
        team_players = team.get("players")
        if not isinstance(team_players, list):
            raise ValueError(f"match {expected_match_id} {side} team has no players list")
        for raw_player in team_players:
            if not isinstance(raw_player, dict) or raw_player.get("playerId") is None:
                raise ValueError(f"match {expected_match_id} player missing playerId")
            player_id = int(raw_player["playerId"])
            if player_id in seen_player_ids:
                raise ValueError(f"duplicate playerId {player_id} in match {expected_match_id}")
            seen_player_ids.add(player_id)
            stats = raw_player.get("stats")
            shots: int | None = None
            if isinstance(stats, dict) and isinstance(stats.get("shotsTotal"), dict):
                shots = _sum_stat_map(stats["shotsTotal"])
            players.append(
                PlayerMatchStat(
                    whoscored_player_id=player_id,
                    whoscored_team_id=team_id,
                    player_name=(
                        str(raw_player["name"]) if raw_player.get("name") is not None else None
                    ),
                    shots=shots,
                )
            )
    if not players:
        raise ValueError(f"match {expected_match_id} produced no player rows")
    return MatchPayload(
        schema_version=1,
        whoscored_match_id=expected_match_id,
        players=players,
    )


def _sum_stat_map(buckets: Any) -> int:
    """Sum a native minute -> count map into a non-negative integer."""
    if not isinstance(buckets, dict):
        return 0
    total = 0.0
    for value in buckets.values():
        if value is None:
            continue
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"non-finite stat bucket value: {value!r}")
        total += number
    rounded = round(total)
    if abs(total - rounded) > 1e-6:
        raise ValueError(f"non-integer additive stat total: {total!r}")
    return int(rounded)


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    return int(text)


class _StandingsTableParser(HTMLParser):
    """Parse the Overall standings table identified by standings-<stage>-grid."""

    def __init__(self, expected_stage_id: int | None = None) -> None:
        super().__init__(convert_charrefs=True)
        self.expected_stage_id = expected_stage_id
        self.stage_id: int | None = None
        self.table_id: str | None = None
        self.tbody_ids: list[str] = []
        self.header_cells: list[str] = []
        self.rows: list[dict[str, Any]] = []
        self._in_table = False
        self._table_depth = 0
        self._in_thead = False
        self._in_tbody = False
        self._th_parts: list[str] | None = None
        self._row: dict[str, Any] | None = None
        self._cell: dict[str, Any] | None = None
        self._span_depth = 0
        self._span_parts: list[str] = []
        self._anchor_kind: str | None = None
        self._anchor_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = {key: (value or "") for key, value in attrs}
        if tag == "table":
            table_id = attrs_map.get("id", "")
            match = re.fullmatch(r"standings-(\d+)-grid", table_id)
            if match and (
                self.expected_stage_id is None or int(match.group(1)) == self.expected_stage_id
            ):
                self._in_table = True
                self._table_depth = 1
                self.table_id = table_id
                self.stage_id = int(match.group(1))
                return
            if self._in_table:
                self._table_depth += 1
        if not self._in_table:
            return
        if tag == "thead":
            self._in_thead = True
        elif tag == "th" and self._in_thead:
            self._th_parts = []
        elif tag == "tbody":
            self._in_tbody = True
            if attrs_map.get("id"):
                self.tbody_ids.append(attrs_map["id"])
        elif tag == "tr" and self._in_tbody and "data-team-id" in attrs_map:
            self._row = {"team_id": int(attrs_map["data-team-id"]), "cells": []}
        elif tag == "td" and self._row is not None:
            self._cell = {
                "classes": set(attrs_map.get("class", "").split()),
                "text": [],
                "rank": None,
                "team_name": None,
                "form": [],
            }
        elif self._cell is not None:
            classes = set(attrs_map.get("class", "").split())
            if tag == "span" and "box" in classes:
                self._span_depth += 1
                self._span_parts = []
            elif tag == "a":
                if "team-link" in classes:
                    self._anchor_kind = "team"
                    self._anchor_parts = []
                elif "form" in self._cell["classes"]:
                    self._anchor_kind = "form"
                    self._anchor_parts = []

    def handle_data(self, data: str) -> None:
        if not self._in_table:
            return
        if self._th_parts is not None:
            self._th_parts.append(data)
        if self._cell is not None:
            self._cell["text"].append(data)
            if self._span_depth:
                self._span_parts.append(data)
            if self._anchor_kind:
                self._anchor_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self._in_table:
            return
        if tag == "th" and self._th_parts is not None:
            text = " ".join("".join(self._th_parts).split())
            if text:
                self.header_cells.append(text)
            self._th_parts = None
        elif tag == "thead":
            self._in_thead = False
        elif tag == "span" and self._span_depth:
            text = "".join(self._span_parts).strip()
            if self._cell is not None and self._cell["rank"] is None and text.isdigit():
                self._cell["rank"] = int(text)
            self._span_depth -= 1
        elif tag == "a" and self._anchor_kind:
            text = "".join(self._anchor_parts).strip()
            if self._anchor_kind == "team" and self._cell is not None:
                self._cell["team_name"] = text
            elif self._anchor_kind == "form" and self._cell is not None:
                self._cell["form"].append(text.lower())
            self._anchor_kind = None
        elif tag == "td" and self._cell is not None and self._row is not None:
            self._row["cells"].append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        elif tag == "tbody":
            self._in_tbody = False
        elif tag == "table":
            self._table_depth -= 1
            if self._table_depth == 0:
                self._in_table = False


def parse_live_standings_html(
    raw_html: bytes,
    *,
    stage_id: int,
    competition_id: int,
    season_id: int,
    snapshot_date: date,
) -> StandingsParseResult:
    """Parse rendered Overall standings DOM into ``StandingsPayload``."""
    parser = _StandingsTableParser(expected_stage_id=stage_id)
    parser.feed(decode_html(raw_html))
    parser.close()
    if parser.table_id is None or parser.stage_id != stage_id:
        raise ValueError(f"missing standings-{stage_id}-grid table")
    if not parser.rows:
        raise ValueError(f"no data-team-id rows in {parser.table_id}")
    rows = [_standings_row_from_parser(row) for row in parser.rows]
    payload = StandingsPayload(
        schema_version=1,
        whoscored_competition_id=competition_id,
        whoscored_season_id=season_id,
        snapshot_date=snapshot_date,
        rows=rows,
    )
    return StandingsParseResult(
        payload=payload,
        table_id=parser.table_id,
        tbody_ids=tuple(parser.tbody_ids),
        header_cells=tuple(parser.header_cells[:10]),
        row_count=len(rows),
    )


def _cell_by_class(cells: list[dict[str, Any]], class_name: str) -> dict[str, Any]:
    for cell in cells:
        if class_name in cell["classes"]:
            return cell
    raise ValueError(f"standings row missing td.{class_name}")


def _cell_int(cell: dict[str, Any]) -> int:
    return int("".join("".join(cell["text"]).split()))


def _standings_row_from_parser(row: dict[str, Any]) -> StandingsRow:
    cells = row["cells"]
    if not cells:
        raise ValueError(f"standings row for team {row['team_id']} has no cells")
    first = cells[0]
    rank = first["rank"]
    team_name = first["team_name"]
    if rank is None or team_name is None:
        raise ValueError(f"standings row for team {row['team_id']} missing rank/team name")
    form_cell = _cell_by_class(cells, "form")
    form = " ".join(form_cell["form"]) if form_cell["form"] else None
    return StandingsRow(
        whoscored_team_id=int(row["team_id"]),
        team_name=team_name,
        rank=int(rank),
        played=_cell_int(_cell_by_class(cells, "p")),
        won=_cell_int(_cell_by_class(cells, "w")),
        drawn=_cell_int(_cell_by_class(cells, "d")),
        lost=_cell_int(_cell_by_class(cells, "l")),
        goals_for=_cell_int(_cell_by_class(cells, "gf")),
        goals_against=_cell_int(_cell_by_class(cells, "ga")),
        goal_difference=_cell_int(_cell_by_class(cells, "gd")),
        points=_cell_int(_cell_by_class(cells, "pts")),
        form=form,
    )
