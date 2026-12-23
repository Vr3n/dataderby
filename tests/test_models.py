"""Strict payload model trap tests."""

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from dataderby.models import (
    MIN_STANDINGS_ROWS,
    MatchPayload,
    PlayerMatchStat,
    StandingsPayload,
    StandingsRow,
)


def _match_dict() -> dict[str, object]:
    return {
        "schema_version": 1,
        "whoscored_match_id": 142,
        "players": [{"whoscored_player_id": 7, "whoscored_team_id": 10, "shots": 3}],
    }


def _standings_dict(rows: int = MIN_STANDINGS_ROWS) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "whoscored_competition_id": 1,
        "whoscored_season_id": 2,
        "snapshot_date": date(2026, 12, 22),
        "rows": [
            {
                "whoscored_team_id": team,
                "team_name": f"Team {team}",
                "rank": team,
                "points": 40 - team,
                "played": 16,
                "won": 10,
                "drawn": 3,
                "lost": 3,
                "goals_for": 30,
                "goals_against": 12,
                "goal_difference": 18,
                "form": "wwdwlw",
            }
            for team in range(1, rows + 1)
        ],
    }


def test_valid_match_payload_accepts_players() -> None:
    payload = MatchPayload.model_validate(_match_dict())
    assert payload.schema_version == 1
    assert payload.players[0].whoscored_player_id == 7


def test_match_payload_rejects_empty_players() -> None:
    data = _match_dict()
    data["players"] = []
    with pytest.raises(ValidationError):
        MatchPayload.model_validate(data)


def test_match_payload_rejects_unknown_extra_field() -> None:
    data = _match_dict()
    data["unknown_drift"] = True
    with pytest.raises(ValidationError):
        MatchPayload.model_validate(data)


def test_player_stat_rejects_unknown_extra_field() -> None:
    with pytest.raises(ValidationError):
        PlayerMatchStat.model_validate({"whoscored_player_id": 7, "unexpected": 1})


def test_match_payload_rejects_missing_or_wrong_schema_version() -> None:
    missing = _match_dict()
    del missing["schema_version"]
    with pytest.raises(ValidationError):
        MatchPayload.model_validate(missing)
    wrong = _match_dict()
    wrong["schema_version"] = 2
    with pytest.raises(ValidationError):
        MatchPayload.model_validate(wrong)


def test_match_payload_rejects_non_finite_measure() -> None:
    data = _match_dict()
    data["players"] = [{"whoscored_player_id": 7, "xg": float("nan")}]
    with pytest.raises(ValidationError):
        MatchPayload.model_validate(data)


def test_standings_payload_accepts_complete_table() -> None:
    payload = StandingsPayload.model_validate(_standings_dict())
    assert len(payload.rows) == MIN_STANDINGS_ROWS
    assert payload.rows[0].whoscored_team_id == 1


def test_standings_payload_rejects_partial_table() -> None:
    with pytest.raises(ValidationError):
        StandingsPayload.model_validate(_standings_dict(rows=2))


def test_standings_payload_rejects_extra_field() -> None:
    data = _standings_dict()
    data["unexpected"] = True
    with pytest.raises(ValidationError):
        StandingsPayload.model_validate(data)
    row = _standings_dict()["rows"][0]
    assert isinstance(row, dict)
    row["unexpected"] = True
    with pytest.raises(ValidationError):
        StandingsPayload.model_validate(_standings_dict() | {"rows": [row] * 1})


def test_standings_payload_rejects_duplicate_team() -> None:
    data = _standings_dict()
    rows = list(data["rows"])
    rows[1] = rows[0]
    data["rows"] = rows
    with pytest.raises(ValidationError):
        StandingsPayload.model_validate(data)


def test_standings_row_rejects_missing_required_field() -> None:
    row = _standings_dict()["rows"][0]
    assert isinstance(row, dict)
    row = dict(row)
    del row["points"]
    with pytest.raises(ValidationError):
        StandingsRow.model_validate(row)
