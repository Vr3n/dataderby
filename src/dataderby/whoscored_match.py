"""Structured parser for live WhoScored match-centre pages.

The module keeps parsing pure: raw HTML bytes in, immutable typed rows out.
It builds the concise canonical ``MatchPayload`` plus the richer match-details,
event and player match-centre rows used by the production DuckDB tables.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from dataderby.models import MatchPayload, PlayerMatchStat
from dataderby.timeutil import to_iso
from dataderby.whoscored_parse import (
    MatchCentreDataError,
    extract_match_centre_data,
    parse_match_status,
)

# Source stat key -> production DuckDB column name. Keep this table the single
# place that maps WhoScored player-stat keys to columns.
ADDITIVE_STAT_COLUMNS: dict[str, str] = {
    "aerialsTotal": "aerials_total",
    "aerialsWon": "aerials_won",
    "claimsHigh": "claims_high",
    "clearances": "clearances",
    "collected": "collected",
    "cornersAccurate": "corners_accurate",
    "cornersTotal": "corners_total",
    "defensiveAerials": "defensive_aerials",
    "dispossessed": "dispossessed",
    "dribbledPast": "dribbled_past",
    "dribblesAttempted": "dribbles_attempted",
    "dribblesLost": "dribbles_lost",
    "dribblesWon": "dribbles_won",
    "errors": "errors",
    "foulsCommited": "fouls_committed",
    "interceptions": "interceptions",
    "offensiveAerials": "offensive_aerials",
    "offsidesCaught": "offsides_caught",
    "parriedDanger": "parried_danger",
    "parriedSafe": "parried_safe",
    "passesAccurate": "passes_accurate",
    "passesKey": "passes_key",
    "passesTotal": "passes_total",
    "shotsBlocked": "shots_blocked",
    "shotsOffTarget": "shots_off_target",
    "shotsOnPost": "shots_on_post",
    "shotsOnTarget": "shots_on_target",
    "shotsTotal": "shots_total",
    "tackleSuccessful": "tackle_successful",
    "tackleUnsuccesful": "tackle_unsuccessful",
    "tacklesTotal": "tackles_total",
    "throwInsAccurate": "throw_ins_accurate",
    "throwInsTotal": "throw_ins_total",
    "totalSaves": "total_saves",
    "touches": "touches",
}

RATIO_STAT_COLUMNS: dict[str, tuple[str, str]] = {
    "pass_success_pct": ("passes_accurate", "passes_total"),
    "aerial_success_pct": ("aerials_won", "aerials_total"),
    "tackle_success_pct": ("tackle_successful", "tackles_total"),
    "dribble_success_pct": ("dribbles_won", "dribbles_attempted"),
}

REGULATION_CAP_BY_MAX_PERIOD = {2: 90, 3: 105, 4: 120}
POSSESSION_COLUMN = "possession_count"


@dataclass(frozen=True)
class MatchDetails:
    """Structured match header extracted from ``matchCentreData``."""

    whoscored_match_id: int
    whoscored_home_team_id: int
    home_team_name: str | None
    whoscored_away_team_id: int
    away_team_name: str | None
    home_score: int | None
    away_score: int | None
    ft_score: str | None
    ht_score: str | None
    status_code: int | None
    period_code: int | None
    max_period: int | None
    elapsed: str | None
    start_date: str | None
    start_time: str | None
    kickoff_utc: str | None
    attendance: int | None
    venue_name: str | None
    whoscored_referee_id: int | None
    referee_name: str | None
    home_manager: str | None
    away_manager: str | None
    home_formation: str | None
    away_formation: str | None


@dataclass(frozen=True)
class MatchEvent:
    """One deduplicated match-centre event row."""

    whoscored_match_id: int
    whoscored_event_id: int
    whoscored_event_seq: int
    minute: int | None
    expanded_minute: int | None
    period: int | None
    period_name: str | None
    second: int | None
    whoscored_team_id: int | None
    side: str | None
    whoscored_player_id: int | None
    related_whoscored_player_id: int | None
    event_type: str
    outcome_type: str | None
    is_goal: bool
    is_shot: bool
    is_own_goal: bool
    card_type: str | None
    x: float | None
    y: float | None
    end_x: float | None
    end_y: float | None
    qualifiers_json: str


@dataclass(frozen=True)
class PlayerMatchCentreStatLine:
    """One player's rich match-centre stat line."""

    whoscored_match_id: int
    whoscored_player_id: int
    whoscored_team_id: int
    side: str
    player_name: str | None
    shirt_no: int | None
    position: str | None
    is_starter: bool
    appeared: bool
    is_unused_bench: bool
    is_man_of_the_match: bool
    minutes_played: int
    goals: int
    assists: int
    yellow_cards: int
    red_cards: int
    final_rating: float | None
    rating_minute: int | None
    possession_count: int
    shots_total: int | None
    additive_stats: dict[str, int]
    ratio_stats: dict[str, float | None]


@dataclass(frozen=True)
class ParsedMatchCentre:
    """Complete typed parse result for one live match page."""

    match_payload: MatchPayload
    details: MatchDetails
    events: tuple[MatchEvent, ...]
    player_stats: tuple[PlayerMatchCentreStatLine, ...]


def parse_live_match_page(
    raw_html: bytes,
    *,
    expected_match_id: int,
) -> ParsedMatchCentre:
    """Parse raw match HTML into canonical and rich production rows."""
    match_data = extract_match_centre_data(raw_html)
    status = parse_match_status(match_data)
    if not status.is_finished:
        raise ValueError(
            f"match {expected_match_id} is not full-time "
            f"(statusCode={status.status_code!r}, periodCode={status.period_code!r})"
        )
    events = parse_match_events(match_data, match_id=expected_match_id)
    player_stats = parse_player_match_stats(
        match_data,
        match_id=expected_match_id,
        events=events,
    )
    details = parse_match_details(match_data, match_id=expected_match_id)
    payload = MatchPayload(
        schema_version=1,
        whoscored_match_id=expected_match_id,
        players=[
            PlayerMatchStat(
                whoscored_player_id=line.whoscored_player_id,
                whoscored_team_id=line.whoscored_team_id,
                player_name=line.player_name,
                shots=line.shots_total,
            )
            for line in player_stats
        ],
    )
    return ParsedMatchCentre(
        match_payload=payload,
        details=details,
        events=events,
        player_stats=player_stats,
    )


def parse_match_details(match_data: dict[str, Any], *, match_id: int) -> MatchDetails:
    """Parse structured header/team/scores/venue details for one match."""
    home = match_data.get("home")
    away = match_data.get("away")
    if not isinstance(home, dict) or not isinstance(away, dict):
        raise ValueError(f"match {match_id} missing home/away detail blocks")
    if home.get("teamId") is None or away.get("teamId") is None:
        raise ValueError(f"match {match_id} missing home/away teamId")
    home_score, away_score = _score_pair(match_data.get("ftScore"))
    referee = match_data.get("referee")
    referee_dict = referee if isinstance(referee, dict) else {}
    referee_name = referee_dict.get("name")
    if not referee_name:
        names = [referee_dict.get("firstName"), referee_dict.get("lastName")]
        referee_name = " ".join(str(part) for part in names if part) or None
    return MatchDetails(
        whoscored_match_id=match_id,
        whoscored_home_team_id=int(home["teamId"]),
        home_team_name=str(home["name"]) if home.get("name") is not None else None,
        whoscored_away_team_id=int(away["teamId"]),
        away_team_name=str(away["name"]) if away.get("name") is not None else None,
        home_score=home_score,
        away_score=away_score,
        ft_score=str(match_data["ftScore"]) if match_data.get("ftScore") is not None else None,
        ht_score=str(match_data["htScore"]) if match_data.get("htScore") is not None else None,
        status_code=_optional_int(match_data.get("statusCode")),
        period_code=_optional_int(match_data.get("periodCode")),
        max_period=_optional_int(match_data.get("maxPeriod")),
        elapsed=str(match_data["elapsed"]) if match_data.get("elapsed") is not None else None,
        start_date=str(match_data["startDate"])
        if match_data.get("startDate") is not None
        else None,
        start_time=str(match_data["startTime"])
        if match_data.get("startTime") is not None
        else None,
        kickoff_utc=_parse_kickoff_utc(match_data.get("startTime")),
        attendance=_optional_int(match_data.get("attendance")),
        venue_name=str(match_data["venueName"])
        if match_data.get("venueName") is not None
        else None,
        whoscored_referee_id=_optional_int(referee_dict.get("officialId")),
        referee_name=str(referee_name) if referee_name is not None else None,
        home_manager=str(home["managerName"]) if home.get("managerName") is not None else None,
        away_manager=str(away["managerName"]) if away.get("managerName") is not None else None,
        home_formation=_formation_name(home),
        away_formation=_formation_name(away),
    )


def parse_match_events(match_data: dict[str, Any], *, match_id: int) -> tuple[MatchEvent, ...]:
    """Merge/deduplicate events by ``(id, eventId)`` and return typed rows."""
    sources: tuple[tuple[str, list[dict[str, Any]]], ...] = (
        ("events", _as_event_list(match_data.get("events"))),
        (
            "home.incidentEvents",
            _as_event_list((match_data.get("home") or {}).get("incidentEvents")),
        ),
        (
            "away.incidentEvents",
            _as_event_list((match_data.get("away") or {}).get("incidentEvents")),
        ),
    )
    seen: dict[tuple[int, int], dict[str, Any]] = {}
    for _source_name, items in sources:
        for event in items:
            raw_id = event.get("id")
            raw_seq = event.get("eventId")
            if raw_id is None or raw_seq is None:
                raise ValueError(f"match {match_id} event missing id/eventId")
            numeric_id = float(raw_id)
            source_event_id = int(numeric_id)
            if numeric_id != float(source_event_id):
                raise ValueError(f"match {match_id} non-integral event id {raw_id!r}")
            key = (source_event_id, int(raw_seq))
            if key not in seen:
                seen[key] = event
    home_id = _require_team_id(match_data, "home", match_id)
    away_id = _require_team_id(match_data, "away", match_id)
    rows: list[MatchEvent] = []
    for (source_event_id, source_event_seq), event in seen.items():
        team_id = _optional_int(event.get("teamId"))
        if team_id == home_id:
            side: str | None = "home"
        elif team_id == away_id:
            side = "away"
        else:
            side = None
        event_type = _event_type(event)
        card_type_obj = event.get("cardType")
        card_type = (
            str(card_type_obj["displayName"])
            if isinstance(card_type_obj, dict) and card_type_obj.get("displayName") is not None
            else None
        )
        rows.append(
            MatchEvent(
                whoscored_match_id=match_id,
                whoscored_event_id=source_event_id,
                whoscored_event_seq=source_event_seq,
                minute=_optional_int(event.get("minute")),
                expanded_minute=_optional_int(event.get("expandedMinute")),
                period=_event_period_value(event),
                period_name=_event_period_name(event),
                second=_optional_int(event.get("second")),
                whoscored_team_id=team_id,
                side=side,
                whoscored_player_id=_optional_int(event.get("playerId")),
                related_whoscored_player_id=_optional_int(event.get("relatedPlayerId")),
                event_type=event_type,
                outcome_type=_nested_display_name(event.get("outcomeType")),
                is_goal=bool(event.get("isGoal")) or event_type == "Goal",
                is_shot=bool(event.get("isShot")),
                is_own_goal=_event_is_own_goal(event),
                card_type=card_type,
                x=_optional_float(event.get("x")),
                y=_optional_float(event.get("y")),
                end_x=_optional_float(event.get("endX")),
                end_y=_optional_float(event.get("endY")),
                qualifiers_json=json.dumps(
                    _qualifiers(event), ensure_ascii=False, separators=(",", ":")
                ),
            )
        )
    rows.sort(
        key=lambda row: (
            row.expanded_minute if row.expanded_minute is not None else -1,
            row.minute if row.minute is not None else -1,
            row.second if row.second is not None else -1,
            row.whoscored_event_id,
            row.whoscored_event_seq,
        )
    )
    return tuple(rows)


def parse_player_match_stats(
    match_data: dict[str, Any],
    *,
    match_id: int,
    events: tuple[MatchEvent, ...],
) -> tuple[PlayerMatchCentreStatLine, ...]:
    """Derive rich player stats from roster metadata, stat maps and events."""
    summary = _event_rollup(events)
    max_period = int(match_data.get("maxPeriod") or 0)
    raw_limits = match_data.get("periodMinuteLimits") or {}
    period_limits = {str(key): int(value) for key, value in raw_limits.items()}
    cap = _minutes_cap(max_period, period_limits)
    rows: list[PlayerMatchCentreStatLine] = []
    seen_players: set[int] = set()
    for side in ("home", "away"):
        team = match_data.get(side)
        if not isinstance(team, dict) or team.get("teamId") is None:
            raise ValueError(f"match {match_id} missing {side} team")
        team_id = int(team["teamId"])
        players = team.get("players")
        if not isinstance(players, list):
            raise ValueError(f"match {match_id} {side} team has no player list")
        for raw_player in players:
            if not isinstance(raw_player, dict) or raw_player.get("playerId") is None:
                raise ValueError(f"match {match_id} player missing playerId")
            player_id = int(raw_player["playerId"])
            if player_id in seen_players:
                raise ValueError(f"duplicate playerId {player_id} in match {match_id}")
            seen_players.add(player_id)
            stats = raw_player.get("stats")
            stats_dict = stats if isinstance(stats, dict) else {}
            is_starter = bool(raw_player.get("isFirstEleven", False))
            minutes = _compute_minutes_played(
                is_starter=is_starter,
                sub_on_minute=summary["sub_on"].get(player_id),
                sub_off_minute=summary["sub_off"].get(player_id),
                red_minute=summary["red_minute"].get(player_id),
                cap=cap,
            )
            appeared = bool(stats_dict) or minutes > 0 or player_id in summary["sub_on"]
            additive = {
                column: _sum_stat_map(stats_dict.get(source_key))
                for source_key, column in ADDITIVE_STAT_COLUMNS.items()
            }
            ratios = {
                column: _ratio(additive[numerator], additive[denominator])
                for column, (numerator, denominator) in RATIO_STAT_COLUMNS.items()
            }
            final_rating, rating_minute = _final_rating(stats_dict.get("ratings"))
            shots_total = (
                additive["shots_total"] if isinstance(stats_dict.get("shotsTotal"), dict) else None
            )
            rows.append(
                PlayerMatchCentreStatLine(
                    whoscored_match_id=match_id,
                    whoscored_player_id=player_id,
                    whoscored_team_id=team_id,
                    side=side,
                    player_name=str(raw_player["name"])
                    if raw_player.get("name") is not None
                    else None,
                    shirt_no=_optional_int(raw_player.get("shirtNo")),
                    position=str(raw_player["position"])
                    if raw_player.get("position") is not None
                    else None,
                    is_starter=is_starter,
                    appeared=appeared,
                    is_unused_bench=not is_starter and not appeared,
                    is_man_of_the_match=bool(raw_player.get("isManOfTheMatch", False)),
                    minutes_played=minutes,
                    goals=summary["goals"].get(player_id, 0),
                    assists=summary["assists"].get(player_id, 0),
                    yellow_cards=summary["yellow"].get(player_id, 0),
                    red_cards=summary["red"].get(player_id, 0),
                    final_rating=final_rating,
                    rating_minute=rating_minute,
                    possession_count=_sum_stat_map(stats_dict.get("possession")),
                    shots_total=shots_total,
                    additive_stats=additive,
                    ratio_stats=ratios,
                )
            )
    if not rows:
        raise ValueError(f"match {match_id} produced no player rows")
    unknown_players = sorted(
        (set(summary["goals"]) | set(summary["assists"]) | set(summary["yellow"])) - seen_players
    )
    if unknown_players:
        raise ValueError(f"event player ids not in match {match_id} roster: {unknown_players}")
    return tuple(rows)


def _event_rollup(events: tuple[MatchEvent, ...]) -> dict[str, dict[int, int]]:
    goals: dict[int, int] = {}
    assists: dict[int, int] = {}
    yellow: dict[int, int] = {}
    red: dict[int, int] = {}
    sub_on: dict[int, int] = {}
    sub_off: dict[int, int] = {}
    red_minute: dict[int, int] = {}
    for event in events:
        player_id = event.whoscored_player_id
        related_id = event.related_whoscored_player_id
        minute = event.expanded_minute
        if event.is_goal and not event.is_own_goal:
            if player_id is not None:
                goals[player_id] = goals.get(player_id, 0) + 1
            if related_id is not None:
                assists[related_id] = assists.get(related_id, 0) + 1
        if event.event_type == "Card" and player_id is not None:
            if event.card_type == "Yellow":
                yellow[player_id] = yellow.get(player_id, 0) + 1
            elif event.card_type in {"SecondYellow", "YellowRed", "Red", "RedCard"}:
                red[player_id] = red.get(player_id, 0) + 1
                if minute is not None:
                    red_minute[player_id] = min(red_minute.get(player_id, minute), minute)
        if event.event_type == "SubstitutionOn" and player_id is not None and minute is not None:
            sub_on[player_id] = min(sub_on.get(player_id, minute), minute)
        if event.event_type == "SubstitutionOff" and player_id is not None and minute is not None:
            sub_off[player_id] = min(sub_off.get(player_id, minute), minute)
    return {
        "goals": goals,
        "assists": assists,
        "yellow": yellow,
        "red": red,
        "sub_on": sub_on,
        "sub_off": sub_off,
        "red_minute": red_minute,
    }


def _minutes_cap(max_period: int, period_minute_limits: dict[str, int]) -> int:
    regulation = REGULATION_CAP_BY_MAX_PERIOD.get(max_period, 90)
    source_limit = int(period_minute_limits.get(str(max_period), regulation))
    return min(source_limit, regulation)


def _compute_minutes_played(
    *,
    is_starter: bool,
    sub_on_minute: int | None,
    sub_off_minute: int | None,
    red_minute: int | None,
    cap: int,
) -> int:
    if not is_starter and sub_on_minute is None:
        return 0
    start = 0 if is_starter else int(sub_on_minute or 0)
    end = cap
    if sub_off_minute is not None and sub_off_minute >= start:
        end = min(end, sub_off_minute)
    if red_minute is not None and red_minute >= start:
        end = min(end, red_minute)
    return max(0, end - start)


def _sum_stat_map(buckets: Any) -> int:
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


def _final_rating(ratings: Any) -> tuple[float | None, int | None]:
    if not isinstance(ratings, dict) or not ratings:
        return None, None
    minute, value = max((int(key), float(value)) for key, value in ratings.items())
    return value, minute


def _ratio(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator * 100.0 / denominator, 2)


def _event_type(event: dict[str, Any]) -> str:
    return _nested_display_name(event.get("type")) or ""


def _event_period_name(event: dict[str, Any]) -> str | None:
    period = event.get("period")
    if isinstance(period, dict) and period.get("displayName") is not None:
        return str(period["displayName"])
    return None


def _event_period_value(event: dict[str, Any]) -> int | None:
    period = event.get("period")
    if isinstance(period, dict) and period.get("value") is not None:
        return int(period["value"])
    return None


def _qualifiers(event: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for qualifier in event.get("qualifiers") or []:
        if not isinstance(qualifier, dict):
            continue
        result.append(
            {
                "type": _nested_display_name(qualifier.get("type")),
                "value": qualifier.get("value"),
            }
        )
    return result


def _event_is_own_goal(event: dict[str, Any]) -> bool:
    if bool(event.get("isOwnGoal")):
        return True
    return any(
        isinstance(qualifier, dict) and _nested_display_name(qualifier.get("type")) == "OwnGoal"
        for qualifier in event.get("qualifiers") or []
    )


def _nested_display_name(value: Any) -> str | None:
    if isinstance(value, dict) and value.get("displayName") is not None:
        return str(value["displayName"])
    return None


def _as_event_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _require_team_id(match_data: dict[str, Any], side: str, match_id: int) -> int:
    team = match_data.get(side)
    if not isinstance(team, dict) or team.get("teamId") is None:
        raise ValueError(f"match {match_id} missing {side} teamId")
    return int(team["teamId"])


def _score_pair(value: Any) -> tuple[int | None, int | None]:
    if value is None:
        return None, None
    parts = [part.strip() for part in str(value).split(":")]
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None, None
    return int(parts[0]), int(parts[1])


def _parse_kickoff_utc(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return to_iso(parsed.astimezone(UTC))


def _formation_name(team: dict[str, Any]) -> str | None:
    formations = team.get("formations")
    if isinstance(formations, list) and formations:
        first = formations[0]
        if isinstance(first, dict) and first.get("formationName") is not None:
            return str(first["formationName"])
    return None


def _optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None if value is None else int(value)
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    return int(text) if text else None


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


__all__ = [
    "ADDITIVE_STAT_COLUMNS",
    "POSSESSION_COLUMN",
    "RATIO_STAT_COLUMNS",
    "MatchCentreDataError",
    "MatchDetails",
    "MatchEvent",
    "ParsedMatchCentre",
    "PlayerMatchCentreStatLine",
    "parse_live_match_page",
    "parse_match_details",
    "parse_match_events",
    "parse_player_match_stats",
]
