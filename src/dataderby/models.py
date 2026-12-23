"""Strict Pydantic contracts for the canonical WhoScored payloads."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MIN_STANDINGS_ROWS = 10


class PlayerMatchStat(BaseModel):
    """One player's statistics in one WhoScored match."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    whoscored_player_id: int
    whoscored_team_id: int
    player_name: str | None = None
    shots: int | None = None
    xg: float | None = None
    xa: float | None = None


class MatchPayload(BaseModel):
    """Validated payload for one WhoScored match."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    whoscored_match_id: int
    players: list[PlayerMatchStat] = Field(min_length=1)


class TeamSeasonStatRow(BaseModel):
    """One team's xG row for a season-stat snapshot slice."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    whoscored_team_id: int
    team_name: str | None = None
    matches_played: int
    xg: float
    xg_per_match: float


class PlayerSeasonStatRow(BaseModel):
    """One player's xG row for a season-stat snapshot slice."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    whoscored_player_id: int
    whoscored_team_id: int
    player_name: str | None = None
    team_name: str | None = None
    position: str | None = None
    matches_played: int
    minutes_played: int
    xg: float
    xg_per90: float


class PlayerSeasonSummaryRow(BaseModel):
    """One player's Summary row for a season-stat snapshot slice."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    whoscored_player_id: int
    whoscored_team_id: int
    player_name: str | None = None
    team_name: str | None = None
    position: str | None = None
    apps: int
    mins_played: int
    goals: int
    assists: int
    yellow_cards: int
    red_cards: int
    rating: float | None = None
    ranking: int | None = None
    shots_per_game: float | None = None
    pass_success: float | None = None
    aerial_won_per_game: float | None = None


class StandingsRow(BaseModel):
    """One team's row in a complete league-table snapshot."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    whoscored_team_id: int
    team_name: str | None = None
    rank: int
    points: int
    played: int
    won: int
    drawn: int
    lost: int
    goals_for: int
    goals_against: int
    goal_difference: int
    form: str | None = None


class StandingsPayload(BaseModel):
    """A validated complete league-table snapshot."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    whoscored_competition_id: int
    whoscored_season_id: int
    snapshot_date: date
    rows: list[StandingsRow] = Field(min_length=MIN_STANDINGS_ROWS)

    @model_validator(mode="after")
    def _unique_teams(self) -> "StandingsPayload":
        team_ids = [row.whoscored_team_id for row in self.rows]
        if len(team_ids) != len(set(team_ids)):
            raise ValueError("duplicate whoscored_team_id in standings rows")
        return self
