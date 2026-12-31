"""Versioned rules profiles and the standings calculation entry point."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from dornkirk.domain.errors import DivisionNotFoundError
from dornkirk.domain.ids import DivisionId, PlayerId
from dornkirk.domain.round import (
    ByeForfeitOutcome,
    GameOutcome,
    Round,
    RoundStatus,
    StandaloneOutcomeKind,
)
from dornkirk.domain.tournament import Division, Player, RulesetRef, Tournament
from dornkirk.rules.errors import UnsupportedRulesetError
from dornkirk.rules.models import DivisionStandings, StandingsRow

WESPA_0_1 = RulesetRef("wespa", "0.1")


class RulesProfile(Protocol):
    """Scoring and ranking boundary implemented per ruleset reference."""

    @property
    def ruleset(self) -> RulesetRef: ...

    def calculate_standings(
        self,
        tournament: Tournament,
        division_id: DivisionId,
        *,
        through_round: int | None = None,
    ) -> DivisionStandings: ...


@dataclass(slots=True)
class _Tally:
    wins: int = 0
    draws: int = 0
    losses: int = 0
    byes: int = 0
    forfeits: int = 0
    points_half_units: int = 0
    spread: int = 0

    @property
    def games_played(self) -> int:
        return self.wins + self.draws + self.losses


class Wespa01Profile:
    """WESPA 0.1 scoring and competition ranking."""

    @property
    def ruleset(self) -> RulesetRef:
        return WESPA_0_1

    def calculate_standings(
        self,
        tournament: Tournament,
        division_id: DivisionId,
        *,
        through_round: int | None = None,
    ) -> DivisionStandings:
        division = _find_division(tournament, division_id)
        tallies = {player.id: _Tally() for player in division.players}
        for round_ in division.rounds:
            if round_.status is RoundStatus.DRAFT:
                continue
            if through_round is not None and round_.number > through_round:
                continue
            _apply_round(round_, tallies)

        ordered_players = sorted(
            division.players,
            key=lambda player: (
                -tallies[player.id].points_half_units,
                -tallies[player.id].spread,
                player.display_number,
                str(player.id),
            ),
        )
        return DivisionStandings(
            division_id=division.id,
            division_name=division.name,
            ruleset=self.ruleset,
            rows=_build_rows(ordered_players, tallies),
        )


def _find_division(tournament: Tournament, division_id: DivisionId) -> Division:
    for division in tournament.divisions:
        if division.id == division_id:
            return division
    raise DivisionNotFoundError(division_id)


def _apply_round(round_: Round, tallies: dict[PlayerId, _Tally]) -> None:
    for board in round_.boards:
        outcome = board.outcome
        if outcome is None:
            continue
        player_1, player_2 = board.players
        if isinstance(outcome, GameOutcome):
            _apply_game(tallies[player_1], tallies[player_2], outcome)
        elif isinstance(outcome, ByeForfeitOutcome):
            bye_player_id = outcome.bye_player_id
            forfeiting_player_id = player_2 if bye_player_id == player_1 else player_1
            bye_tally = tallies[bye_player_id]
            bye_tally.byes += 1
            bye_tally.points_half_units += 2
            bye_tally.spread += outcome.bye_spread
            forfeit_tally = tallies[forfeiting_player_id]
            forfeit_tally.forfeits += 1
            forfeit_tally.spread += outcome.forfeit_spread

    for standalone in round_.standalone_outcomes:
        tally = tallies[standalone.player_id]
        if standalone.kind is StandaloneOutcomeKind.BYE:
            tally.byes += 1
            tally.points_half_units += 2
        else:
            tally.forfeits += 1
        tally.spread += standalone.spread


def _apply_game(player_1: _Tally, player_2: _Tally, outcome: GameOutcome) -> None:
    spread = outcome.score_1 - outcome.score_2
    player_1.spread += spread
    player_2.spread -= spread
    if outcome.score_1 > outcome.score_2:
        player_1.wins += 1
        player_1.points_half_units += 2
        player_2.losses += 1
    elif outcome.score_1 < outcome.score_2:
        player_2.wins += 1
        player_2.points_half_units += 2
        player_1.losses += 1
    else:
        player_1.draws += 1
        player_2.draws += 1
        player_1.points_half_units += 1
        player_2.points_half_units += 1


def _build_rows(
    ordered_players: list[Player], tallies: dict[PlayerId, _Tally]
) -> tuple[StandingsRow, ...]:
    rows: list[StandingsRow] = []
    previous_key: tuple[int, int] | None = None
    previous_rank = 0
    for position, player in enumerate(ordered_players, start=1):
        tally = tallies[player.id]
        ranking_key = (tally.points_half_units, tally.spread)
        if ranking_key == previous_key:
            rank = previous_rank
        else:
            rank = position
            previous_key = ranking_key
            previous_rank = rank
        rows.append(
            StandingsRow(
                rank=rank,
                player_id=player.id,
                display_number=player.display_number,
                player_name=player.details.name,
                player_status=player.status,
                wins=tally.wins,
                draws=tally.draws,
                losses=tally.losses,
                byes=tally.byes,
                forfeits=tally.forfeits,
                games_played=tally.games_played,
                points_half_units=tally.points_half_units,
                spread=tally.spread,
            )
        )
    return tuple(rows)


_PROFILES: Mapping[RulesetRef, RulesProfile] = MappingProxyType({WESPA_0_1: Wespa01Profile()})


def get_profile(ruleset: RulesetRef) -> RulesProfile:
    """Return the registered profile for a ruleset reference."""
    try:
        return _PROFILES[ruleset]
    except KeyError:
        raise UnsupportedRulesetError(ruleset) from None


def registered_rulesets() -> tuple[RulesetRef, ...]:
    """Return the ruleset references with registered profiles."""
    return tuple(_PROFILES)


def calculate_standings(
    tournament: Tournament,
    division_id: DivisionId,
    *,
    through_round: int | None = None,
) -> DivisionStandings:
    """Compute division standings using the tournament's registered rules profile.

    When ``through_round`` is supplied, only started/completed rounds whose number
    is at most ``through_round`` contribute outcomes; later rounds and drafts are
    ignored. Omitting it preserves current-state standings across all rounds.
    """
    profile = get_profile(tournament.ruleset)
    return profile.calculate_standings(tournament, division_id, through_round=through_round)
