"""Immutable view models for deterministic tournament reports.

The reporting package is intentionally independent of the engine and storage. The
application layer builds these view models from an official tournament snapshot and
rules-profile standings; renderers only format them.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PairingBoardReport:
    """One board shown in a round pairing sheet."""

    board_number: str
    player_1: str
    player_2: str
    first_player: str
    result: str


@dataclass(frozen=True, slots=True)
class PairingRoundReport:
    """Pairing table and standalone outcomes for one round."""

    round_number: int
    status: str
    boards: tuple[PairingBoardReport, ...]
    standalone_outcomes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PairingsDivisionReport:
    """Pairing sheets for one division."""

    division_name: str
    rounds: tuple[PairingRoundReport, ...]


@dataclass(frozen=True, slots=True)
class StandingsRowReport:
    """One official standings row."""

    rank: int
    player: str
    status: str
    played: int
    wins: int
    draws: int
    losses: int
    byes: int
    forfeits: int
    points: str
    spread: str


@dataclass(frozen=True, slots=True)
class StandingsDivisionReport:
    """Official standings for one division."""

    division_name: str
    rows: tuple[StandingsRowReport, ...]


@dataclass(frozen=True, slots=True)
class ScorecardRoundReport:
    """One round entry on a player's printable scorecard."""

    round_number: int
    opponent: str
    result: str
    score: str


@dataclass(frozen=True, slots=True)
class ScorecardReport:
    """Printable scorecard for one player."""

    division_name: str
    player_number: int
    player_name: str
    rating: str
    country: str
    wespa_id: str
    validation: str
    rounds: tuple[ScorecardRoundReport, ...]
    fixed_board: str = ""


@dataclass(frozen=True, slots=True)
class ReportBundle:
    """All report content derived from one immutable tournament snapshot."""

    tournament_name: str
    ruleset: str
    state_version: int
    pairings: tuple[PairingsDivisionReport, ...]
    standings: tuple[StandingsDivisionReport, ...]
    scorecards: tuple[ScorecardReport, ...]
