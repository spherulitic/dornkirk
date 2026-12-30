"""Immutable standings models derived by rules profiles."""

from dataclasses import dataclass
from decimal import Decimal

from dornkirk.domain.ids import DivisionId, PlayerId
from dornkirk.domain.tournament import PlayerStatus, RulesetRef


@dataclass(frozen=True, slots=True)
class StandingsRow:
    """One player's computed standing within a division."""

    rank: int
    player_id: PlayerId
    display_number: int
    player_name: str
    player_status: PlayerStatus
    wins: int
    draws: int
    losses: int
    byes: int
    forfeits: int
    games_played: int
    points_half_units: int
    spread: int

    @property
    def points(self) -> Decimal:
        """Exact tournament points derived from integer half-point units."""
        return Decimal(self.points_half_units) / Decimal(2)


@dataclass(frozen=True, slots=True)
class DivisionStandings:
    """Ordered standings for one division under a rules profile."""

    division_id: DivisionId
    division_name: str
    ruleset: RulesetRef
    rows: tuple[StandingsRow, ...]
