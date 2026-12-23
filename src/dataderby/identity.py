"""Multi-source identity resolution with explicit internal and source keys.

Source-scoped facts keep provider identifiers for idempotent replay and
provenance. Cross-source joins use stable internal ``dataderby_*`` identifiers.
Player source mappings are qualified by team because live WhoScored feeds can
return the same source player id on two different teams.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from dataderby.analytics import AnalyticsStore
from dataderby.timeutil import to_iso


class SourceSystem(StrEnum):
    """Supported upstream football data providers."""

    WHOSCORED = "whoscored"
    FOTMOB = "fotmob"
    SOFASCORE = "sofascore"


# Fallback order for future multi-source reads: use WhoScored first, fall back
# to FotMob where WhoScored has no data, then Sofascore where both are missing.
# The fallback selection layer is not implemented yet; source rows stay separate.
PROVIDER_PRIORITY: tuple[SourceSystem, ...] = (
    SourceSystem.WHOSCORED,
    SourceSystem.FOTMOB,
    SourceSystem.SOFASCORE,
)


class IdentityReviewStatus(StrEnum):
    """Whether a source-key mapping is safe to trust without human review."""

    RESOLVED = "resolved"
    NEEDS_REVIEW = "needs_review"


@dataclass(frozen=True)
class TeamIdentityResolution:
    """Result of resolving one source team key to an internal team id."""

    dataderby_team_id: int
    source_was_created: bool
    internal_team_was_created: bool


@dataclass(frozen=True)
class PlayerIdentityResolution:
    """Result of resolving one source player key to an internal player id."""

    dataderby_player_id: int
    source_was_created: bool
    internal_player_was_created: bool
    review_status: IdentityReviewStatus


@dataclass(frozen=True)
class PlayerSourceMapping:
    """A persisted player source-key mapping row."""

    source_system: str
    source_player_id: int
    source_team_id: int
    dataderby_player_id: int
    display_name: str | None
    review_status: str


@dataclass(frozen=True)
class IdentityMetrics:
    """Essential identity coverage and review counters."""

    internal_team_count: int
    internal_player_count: int
    team_source_key_count: int
    player_source_key_count: int
    player_mappings_needing_review_count: int
    duplicate_source_player_id_group_count: int


class IdentityResolver:
    """Resolve provider ids to internal ids and persist source mappings."""

    def __init__(self, analytics: AnalyticsStore) -> None:
        """Create a resolver on the analytics store's single DuckDB connection."""
        self._analytics = analytics

    @property
    def _connection(self) -> Any:
        return self._analytics.connection

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """Join the analytics transaction or own a standalone one."""
        if self._analytics.in_transaction:
            yield
            return
        with self._analytics.transaction():
            yield

    def _next_internal_id(self, sequence_name: str) -> int:
        row = self._connection.execute(f"SELECT nextval('{sequence_name}')").fetchone()
        if row is None or row[0] is None:
            raise RuntimeError(f"sequence {sequence_name!r} returned no value")
        return int(row[0])

    def resolve_or_create_team_identity(
        self,
        *,
        source_system: SourceSystem,
        source_team_id: int,
        canonical_team_name: str | None,
        now: datetime,
    ) -> TeamIdentityResolution:
        """Return the internal team id for a source team key, creating it if new.

        When a later source row supplies a real team name for a placeholder
        mapping, the internal team's canonical name is enriched in place.
        """
        placeholder_marker = f"{source_system.value}:team:"
        real_name = canonical_team_name.strip() if canonical_team_name else ""
        with self._transaction():
            existing = self._connection.execute(
                """
                SELECT s.dataderby_team_id, t.canonical_name
                FROM team_source_key s
                JOIN dim_team t USING (dataderby_team_id)
                WHERE s.source_system = ? AND s.source_team_id = ?
                """,
                [source_system.value, source_team_id],
            ).fetchone()
            if existing is not None:
                internal_id = int(existing[0])
                current_name = str(existing[1]) if existing[1] is not None else None
                if real_name and _is_placeholder_name(current_name, placeholder_marker):
                    self._connection.execute(
                        "UPDATE dim_team SET canonical_name = ? WHERE dataderby_team_id = ?",
                        [real_name, internal_id],
                    )
                return TeamIdentityResolution(
                    dataderby_team_id=internal_id,
                    source_was_created=False,
                    internal_team_was_created=False,
                )

            display_name = real_name or f"{placeholder_marker}{source_team_id}"
            internal_id = self._next_internal_id("dataderby_team_id_seq")
            self._connection.execute(
                """
                INSERT INTO dim_team (dataderby_team_id, canonical_name, created_at)
                VALUES (?, ?, ?)
                """,
                [internal_id, display_name, to_iso(now)],
            )
            self._connection.execute(
                """
                INSERT INTO team_source_key (
                    source_system, source_team_id, dataderby_team_id, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                [
                    source_system.value,
                    source_team_id,
                    internal_id,
                    to_iso(now),
                ],
            )
        return TeamIdentityResolution(
            dataderby_team_id=internal_id,
            source_was_created=True,
            internal_team_was_created=True,
        )

    def resolve_or_create_player_identity(
        self,
        *,
        source_system: SourceSystem,
        source_player_id: int,
        source_team_id: int,
        display_name: str | None,
        now: datetime,
    ) -> PlayerIdentityResolution:
        """Return an internal player id for a team-qualified source player key.

        Review is a property of the source player-id group. If the same
        ``(source_system, source_player_id)`` appears on more than one source
        team, the new mapping is created and every mapping in the group is
        flagged ``needs_review`` rather than silently merged or dropped.
        """
        placeholder_marker = f"{source_system.value}:player:"
        real_name = display_name.strip() if display_name else ""
        with self._transaction():
            existing = self._connection.execute(
                """
                SELECT p.dataderby_player_id, p.review_status, p.display_name,
                       d.canonical_name
                FROM player_source_key p
                JOIN dim_player d USING (dataderby_player_id)
                WHERE p.source_system = ?
                  AND p.source_player_id = ?
                  AND p.source_team_id = ?
                """,
                [source_system.value, source_player_id, source_team_id],
            ).fetchone()
            if existing is not None:
                internal_id = int(existing[0])
                if real_name:
                    if _is_placeholder_name(
                        str(existing[2]) if existing[2] is not None else None,
                        placeholder_marker,
                    ):
                        self._connection.execute(
                            """
                            UPDATE player_source_key
                            SET display_name = ?
                            WHERE source_system = ?
                              AND source_player_id = ?
                              AND source_team_id = ?
                            """,
                            [
                                real_name,
                                source_system.value,
                                source_player_id,
                                source_team_id,
                            ],
                        )
                    if _is_placeholder_name(
                        str(existing[3]) if existing[3] is not None else None,
                        placeholder_marker,
                    ):
                        self._connection.execute(
                            "UPDATE dim_player SET canonical_name = ? "
                            "WHERE dataderby_player_id = ?",
                            [real_name, internal_id],
                        )
                return PlayerIdentityResolution(
                    dataderby_player_id=internal_id,
                    source_was_created=False,
                    internal_player_was_created=False,
                    review_status=IdentityReviewStatus(str(existing[1])),
                )

            other_team_count_row = self._connection.execute(
                """
                SELECT COUNT(DISTINCT source_team_id)
                FROM player_source_key
                WHERE source_system = ? AND source_player_id = ? AND source_team_id <> ?
                """,
                [source_system.value, source_player_id, source_team_id],
            ).fetchone()
            has_other_team_mapping = (
                other_team_count_row is not None and int(other_team_count_row[0]) > 0
            )
            review_status = (
                IdentityReviewStatus.NEEDS_REVIEW
                if has_other_team_mapping
                else IdentityReviewStatus.RESOLVED
            )
            player_display_name = real_name or (
                f"{placeholder_marker}{source_player_id}:team:{source_team_id}"
            )
            internal_id = self._next_internal_id("dataderby_player_id_seq")
            self._connection.execute(
                """
                INSERT INTO dim_player (dataderby_player_id, canonical_name, created_at)
                VALUES (?, ?, ?)
                """,
                [internal_id, player_display_name, to_iso(now)],
            )
            self._connection.execute(
                """
                INSERT INTO player_source_key (
                    source_system, source_player_id, source_team_id,
                    dataderby_player_id, display_name, review_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    source_system.value,
                    source_player_id,
                    source_team_id,
                    internal_id,
                    player_display_name,
                    review_status.value,
                    to_iso(now),
                ],
            )
            if has_other_team_mapping:
                self._connection.execute(
                    """
                    UPDATE player_source_key
                    SET review_status = 'needs_review'
                    WHERE source_system = ? AND source_player_id = ?
                    """,
                    [source_system.value, source_player_id],
                )
        return PlayerIdentityResolution(
            dataderby_player_id=internal_id,
            source_was_created=True,
            internal_player_was_created=True,
            review_status=review_status,
        )

    def find_internal_team_id(
        self, *, source_system: SourceSystem, source_team_id: int
    ) -> int | None:
        """Look up an internal team id without creating a mapping."""
        row = self._connection.execute(
            """
            SELECT dataderby_team_id FROM team_source_key
            WHERE source_system = ? AND source_team_id = ?
            """,
            [source_system.value, source_team_id],
        ).fetchone()
        return int(row[0]) if row is not None else None

    def find_internal_player_id(
        self,
        *,
        source_system: SourceSystem,
        source_player_id: int,
        source_team_id: int,
    ) -> int | None:
        """Look up an internal player id without creating a mapping."""
        row = self._connection.execute(
            """
            SELECT dataderby_player_id FROM player_source_key
            WHERE source_system = ? AND source_player_id = ? AND source_team_id = ?
            """,
            [source_system.value, source_player_id, source_team_id],
        ).fetchone()
        return int(row[0]) if row is not None else None

    def list_player_mappings_needing_review(self) -> list[PlayerSourceMapping]:
        """Return all player mappings flagged for human identity review."""
        rows = self._connection.execute(
            """
            SELECT source_system, source_player_id, source_team_id,
                   dataderby_player_id, display_name, review_status
            FROM player_source_key
            WHERE review_status = 'needs_review'
            ORDER BY source_system, source_player_id, source_team_id
            """
        ).fetchall()
        return [
            PlayerSourceMapping(
                source_system=str(row[0]),
                source_player_id=int(row[1]),
                source_team_id=int(row[2]),
                dataderby_player_id=int(row[3]),
                display_name=str(row[4]) if row[4] is not None else None,
                review_status=str(row[5]),
            )
            for row in rows
        ]

    def collect_identity_metrics(self) -> IdentityMetrics:
        """Collect essential identity counts for run-level observability."""
        duplicate_group_row = self._connection.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT source_system, source_player_id
                FROM player_source_key
                GROUP BY source_system, source_player_id
                HAVING COUNT(DISTINCT source_team_id) > 1
            )
            """
        ).fetchone()
        return IdentityMetrics(
            internal_team_count=self._scalar_count("SELECT COUNT(*) FROM dim_team"),
            internal_player_count=self._scalar_count("SELECT COUNT(*) FROM dim_player"),
            team_source_key_count=self._scalar_count("SELECT COUNT(*) FROM team_source_key"),
            player_source_key_count=self._scalar_count("SELECT COUNT(*) FROM player_source_key"),
            player_mappings_needing_review_count=self._scalar_count(
                "SELECT COUNT(*) FROM player_source_key WHERE review_status = 'needs_review'"
            ),
            duplicate_source_player_id_group_count=(
                int(duplicate_group_row[0]) if duplicate_group_row is not None else 0
            ),
        )

    def _scalar_count(self, query: str) -> int:
        row = self._connection.execute(query).fetchone()
        if row is None:
            return 0
        return int(row[0])


def _is_placeholder_name(name: str | None, placeholder_marker: str) -> bool:
    """Whether a canonical/display name is missing or a generated fallback."""
    if name is None or not name.strip():
        return True
    return name.startswith(placeholder_marker)
