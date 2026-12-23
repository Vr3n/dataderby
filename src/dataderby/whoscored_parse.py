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
from datetime import date
from html.parser import HTMLParser
from typing import Any

from dataderby.models import MatchPayload, PlayerMatchStat, StandingsPayload, StandingsRow

FULL_TIME_STATUS_CODE = 6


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
