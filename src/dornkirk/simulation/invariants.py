"""Reusable tournament, round, and standings invariant checks for simulations.

Checks return immutable :class:`InvariantViolation` values with stable
:class:`InvariantCode` codes plus location (division key, round number, board
number) and structured context. They never use bare assertions and are safe to
call on read-only tournament snapshots from tests, regressions, or the runner.

Exact check set (all codes are stable string values):

Round checks (:func:`check_round_invariants`):

* ``INVALID_BOARD_NUMBER``: a board number is not a positive integer.
* ``MALFORMED_BOARD``: board players are not exactly two entries.
* ``DUPLICATE_BOARD_NUMBER``: two boards share a number.
* ``SELF_PAIRING``: a board pairs a player with themselves.
* ``INVALID_FIRST_PLAYER``: a board's first player is not on that board.
* ``INVALID_OUTCOME_PLAYER``: a board bye/forfeit names a player not on the board.
* ``UNKNOWN_PLAYER``: a board, standalone outcome, or participant references a
  player outside the division roster.
* ``DUPLICATE_PLAYER_ENTRY``: a player appears more than once across boards,
  more than once in standalone outcomes, or more than once on one board.
* ``PLAYER_BOARD_AND_STANDALONE``: a player appears both on a board and in a
  standalone outcome.
* ``ENTRY_NOT_PARTICIPANT``: a started round has an entry whose player is not
  in the frozen participant snapshot.
* ``PARTICIPANT_WITHOUT_ENTRY``: a started round has a participant with no
  board or standalone entry.
* ``DUPLICATE_PARTICIPANT``: a participant appears more than once.
* ``DRAFT_ROUND_HAS_BOARD_OUTCOME``: an unstarted draft round contains a board
  with an outcome.
* ``COMPLETED_ROUND_UNRESOLVED_PARTICIPANT``: a completed (or required-complete)
  round has an unresolved participant.
* ``COMPLETED_ROUND_UNRESOLVED_BOARD``: a completed (or required-complete)
  round has a board without an outcome.
* ``ROUND_NUMBERING_INVALID``: a round number is not positive or a division's
  rounds are not consecutive starting at 1.

Tournament checks (:func:`check_tournament_invariants`):

* all round codes above for every division/round;
* ``ROUND_EXCEEDS_PLANNED``: a division round number exceeds planned rounds.
* ``MISSING_PAIRING_PROVENANCE``: a round lacks pairing provenance (when
  ``require_pairing_provenance`` is true).
* ``PAIRING_PROVENANCE_MISMATCH``: provenance ruleset or plan strategy does not
  match the tournament plan/ruleset.
* ``PLAN_TOURNAMENT_MISMATCH``: tournament name, planned rounds, ruleset,
  prepared plan presence/digest, or division mapping does not match the plan.
* ``MISSING_PLANNED_ROUND``: at full completion a planned round is absent.
* ``PLANNED_ROUND_NOT_COMPLETED``: at full completion a planned round is not
  completed.
* ``TOURNAMENT_NOT_COMPLETED``: completion was required but tournament status
  is not completed.

Standings checks (:func:`check_standings_invariants`,
:func:`derive_and_check_standings`):

* ``STANDINGS_DERIVATION_FAILED``: standings derivation raised an error.
* ``STANDINGS_METADATA_MISMATCH``: standings division/ruleset metadata differs
  from the tournament, or the division is unknown.
* ``STANDINGS_UNKNOWN_PLAYER``: a standings row is not in the division roster.
* ``STANDINGS_MISSING_PLAYER``: a division player has no standings row.
* ``STANDINGS_DUPLICATE_PLAYER``: a player has more than one standings row.
* ``STANDINGS_NEGATIVE_COUNT``: a row has a negative count field.
* ``STANDINGS_OUTCOME_COUNTS_INCONSISTENT``: win/draw/loss/bye/forfeit counts
  disagree with the division's played rounds.
* ``STANDINGS_GAME_COUNT_INCONSISTENT``: games-played disagrees with the
  round outcomes or with wins+draws+losses.
* ``STANDINGS_POINTS_INCONSISTENT``: points in half-units disagree with the
  WESPA 0.1 scoring of the division's played rounds.
* ``STANDINGS_SPREAD_INCONSISTENT``: spread disagrees with the division's
  played round outcomes and spreads.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    GameOutcome,
    PlayerId,
    Round,
    RoundStatus,
    StandaloneOutcomeKind,
    Tournament,
    TournamentStatus,
)
from dornkirk.rules import WESPA_0_1, DivisionStandings, StandingsRow, calculate_standings
from dornkirk.tournament_plan import PlanValidationError, TournamentPlan, plan_digest, resolve_plan


class InvariantCode(StrEnum):
    """Stable machine-readable codes for invariant violations."""

    INVALID_BOARD_NUMBER = "invalid_board_number"
    MALFORMED_BOARD = "malformed_board"
    DUPLICATE_BOARD_NUMBER = "duplicate_board_number"
    SELF_PAIRING = "self_pairing"
    INVALID_FIRST_PLAYER = "invalid_first_player"
    INVALID_OUTCOME_PLAYER = "invalid_outcome_player"
    UNKNOWN_PLAYER = "unknown_player"
    DUPLICATE_PLAYER_ENTRY = "duplicate_player_entry"
    PLAYER_BOARD_AND_STANDALONE = "player_board_and_standalone"
    ENTRY_NOT_PARTICIPANT = "entry_not_participant"
    PARTICIPANT_WITHOUT_ENTRY = "participant_without_entry"
    DUPLICATE_PARTICIPANT = "duplicate_participant"
    DRAFT_ROUND_HAS_BOARD_OUTCOME = "draft_round_has_board_outcome"
    COMPLETED_ROUND_UNRESOLVED_PARTICIPANT = "completed_round_unresolved_participant"
    COMPLETED_ROUND_UNRESOLVED_BOARD = "completed_round_unresolved_board"
    ROUND_NUMBERING_INVALID = "round_numbering_invalid"
    ROUND_EXCEEDS_PLANNED = "round_exceeds_planned"
    MISSING_PAIRING_PROVENANCE = "missing_pairing_provenance"
    PAIRING_PROVENANCE_MISMATCH = "pairing_provenance_mismatch"
    PLAN_TOURNAMENT_MISMATCH = "plan_tournament_mismatch"
    MISSING_PLANNED_ROUND = "missing_planned_round"
    PLANNED_ROUND_NOT_COMPLETED = "planned_round_not_completed"
    TOURNAMENT_NOT_COMPLETED = "tournament_not_completed"
    STANDINGS_DERIVATION_FAILED = "standings_derivation_failed"
    STANDINGS_METADATA_MISMATCH = "standings_metadata_mismatch"
    STANDINGS_UNKNOWN_PLAYER = "standings_unknown_player"
    STANDINGS_MISSING_PLAYER = "standings_missing_player"
    STANDINGS_DUPLICATE_PLAYER = "standings_duplicate_player"
    STANDINGS_NEGATIVE_COUNT = "standings_negative_count"
    STANDINGS_OUTCOME_COUNTS_INCONSISTENT = "standings_outcome_counts_inconsistent"
    STANDINGS_GAME_COUNT_INCONSISTENT = "standings_game_count_inconsistent"
    STANDINGS_POINTS_INCONSISTENT = "standings_points_inconsistent"
    STANDINGS_SPREAD_INCONSISTENT = "standings_spread_inconsistent"


type InvariantContextValue = str | int | bool | tuple[str, ...] | None


def _empty_context() -> Mapping[str, InvariantContextValue]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True)
class InvariantViolation:
    """One structured invariant violation with stable code and location."""

    code: InvariantCode
    message: str
    division_key: str | None = None
    round_number: int | None = None
    board_number: int | None = None
    context: Mapping[str, InvariantContextValue] = field(default_factory=_empty_context)

    def __post_init__(self) -> None:
        if not self.message.strip():
            raise ValueError("invariant violation message must not be empty")
        frozen = {key: value for key, value in sorted(self.context.items())}
        object.__setattr__(self, "context", MappingProxyType(frozen))


def _violation(
    code: InvariantCode,
    message: str,
    *,
    division_key: str | None = None,
    round_number: int | None = None,
    board_number: int | None = None,
    context: Mapping[str, InvariantContextValue] | None = None,
) -> InvariantViolation:
    return InvariantViolation(
        code=code,
        message=message,
        division_key=division_key,
        round_number=round_number,
        board_number=board_number,
        context={} if context is None else context,
    )


def _division_key_for(
    division_id: DivisionId,
    tournament: Tournament,
    provided: Mapping[DivisionId, str] | None,
) -> str | None:
    if provided is not None and division_id in provided:
        return provided[division_id]
    prepared = tournament.prepared_plan
    if prepared is not None:
        matches = sorted(
            key
            for key, mapped_id in prepared.division_ids_by_key.items()
            if mapped_id == division_id
        )
        if matches:
            return matches[0]
    return None


def _check_board_outcome(
    board: Board,
    *,
    division_key: str | None,
    round_number: int,
    must_be_completed: bool,
) -> list[InvariantViolation]:
    violations: list[InvariantViolation] = []
    outcome = board.outcome
    if isinstance(outcome, ByeForfeitOutcome) and outcome.bye_player_id not in board.players:
        violations.append(
            _violation(
                InvariantCode.INVALID_OUTCOME_PLAYER,
                f"Board {board.number} bye/forfeit outcome names player "
                f"{outcome.bye_player_id} who is not on the board.",
                division_key=division_key,
                round_number=round_number,
                board_number=board.number,
                context={
                    "bye_player_id": str(outcome.bye_player_id),
                    "players": tuple(str(player_id) for player_id in board.players),
                },
            )
        )
    if must_be_completed and outcome is None:
        violations.append(
            _violation(
                InvariantCode.COMPLETED_ROUND_UNRESOLVED_BOARD,
                f"Completed round {round_number} board {board.number} has no outcome.",
                division_key=division_key,
                round_number=round_number,
                board_number=board.number,
            )
        )
    return violations


def check_round_invariants(
    round_: Round,
    division: Division,
    *,
    division_key: str | None = None,
    require_completed: bool = False,
) -> tuple[InvariantViolation, ...]:
    """Return all round/entry/status invariant violations for one division round."""

    violations: list[InvariantViolation] = []
    round_number = round_.number
    if isinstance(round_number, bool) or not isinstance(round_number, int) or round_number <= 0:
        violations.append(
            _violation(
                InvariantCode.ROUND_NUMBERING_INVALID,
                f"Round number {round_number!r} must be a positive integer.",
                division_key=division_key,
                round_number=None,
                context={"round_number": str(round_number)},
            )
        )
        return tuple(violations)

    roster = {player.id for player in division.players}
    participants = round_.participants
    started = participants is not None
    must_be_completed = require_completed or (started and round_.status is RoundStatus.COMPLETED)
    draft = not started

    board_counts: dict[PlayerId, int] = {}
    first_board_for_player: dict[PlayerId, int] = {}
    seen_board_numbers: dict[int, int] = {}
    for board in round_.boards:
        board_number = board.number
        if isinstance(board_number, bool) or not isinstance(board_number, int) or board_number <= 0:
            violations.append(
                _violation(
                    InvariantCode.INVALID_BOARD_NUMBER,
                    f"Round {round_number} has a board with invalid number {board_number!r}.",
                    division_key=division_key,
                    round_number=round_number,
                    context={"board_number": str(board_number)},
                )
            )
        elif board_number in seen_board_numbers:
            violations.append(
                _violation(
                    InvariantCode.DUPLICATE_BOARD_NUMBER,
                    f"Round {round_number} has duplicate board number {board_number}.",
                    division_key=division_key,
                    round_number=round_number,
                    board_number=board_number,
                    context={"first_board_number": seen_board_numbers[board_number]},
                )
            )
        else:
            seen_board_numbers[board_number] = board_number

        players_value: object = board.players
        if not isinstance(players_value, tuple) or len(players_value) != 2:
            violations.append(
                _violation(
                    InvariantCode.MALFORMED_BOARD,
                    f"Round {round_number} board {board_number} does not have exactly two players.",
                    division_key=division_key,
                    round_number=round_number,
                    board_number=board_number,
                    context={"players": repr(players_value)},
                )
            )
            violations.extend(
                _check_board_outcome(
                    board,
                    division_key=division_key,
                    round_number=round_number,
                    must_be_completed=must_be_completed,
                )
            )
            continue

        player_1, player_2 = players_value
        if player_1 == player_2:
            violations.append(
                _violation(
                    InvariantCode.SELF_PAIRING,
                    f"Round {round_number} board {board_number} pairs player "
                    f"{player_1} with themselves.",
                    division_key=division_key,
                    round_number=round_number,
                    board_number=board_number,
                    context={"player_id": str(player_1)},
                )
            )
        for player_id in (player_1, player_2):
            if player_id not in roster:
                violations.append(
                    _violation(
                        InvariantCode.UNKNOWN_PLAYER,
                        f"Round {round_number} board {board_number} references unknown "
                        f"player {player_id}.",
                        division_key=division_key,
                        round_number=round_number,
                        board_number=board_number,
                        context={"player_id": str(player_id), "role": "board"},
                    )
                )
            if player_id in board_counts:
                # Self-pairings are reported separately; skip double-reporting a
                # repeated entry within the same malformed board.
                if not (
                    player_1 == player_2 and player_id == player_1 and board_counts[player_id] == 1
                ):
                    violations.append(
                        _violation(
                            InvariantCode.DUPLICATE_PLAYER_ENTRY,
                            f"Player {player_id} appears more than once in round {round_number}.",
                            division_key=division_key,
                            round_number=round_number,
                            board_number=board_number,
                            context={
                                "player_id": str(player_id),
                                "first_board_number": first_board_for_player[player_id],
                                "role": "board",
                            },
                        )
                    )
                board_counts[player_id] += 1
            else:
                board_counts[player_id] = 1
                first_board_for_player[player_id] = board_number
        if started and participants is not None:
            participant_set = set(participants)
            for player_id in (player_1, player_2):
                if player_id not in participant_set:
                    violations.append(
                        _violation(
                            InvariantCode.ENTRY_NOT_PARTICIPANT,
                            f"Round {round_number} board {board_number} player {player_id} "
                            "is not a round participant.",
                            division_key=division_key,
                            round_number=round_number,
                            board_number=board_number,
                            context={"player_id": str(player_id), "role": "board"},
                        )
                    )
        first_player_id = board.first_player_id
        if first_player_id is not None and first_player_id not in (player_1, player_2):
            violations.append(
                _violation(
                    InvariantCode.INVALID_FIRST_PLAYER,
                    f"Round {round_number} board {board_number} first player "
                    f"{first_player_id} is not on the board.",
                    division_key=division_key,
                    round_number=round_number,
                    board_number=board_number,
                    context={"first_player_id": str(first_player_id)},
                )
            )
        if draft and board.outcome is not None:
            violations.append(
                _violation(
                    InvariantCode.DRAFT_ROUND_HAS_BOARD_OUTCOME,
                    f"Draft round {round_number} board {board_number} already has an outcome.",
                    division_key=division_key,
                    round_number=round_number,
                    board_number=board_number,
                    context={"players": tuple(str(pid) for pid in (player_1, player_2))},
                )
            )
        violations.extend(
            _check_board_outcome(
                board,
                division_key=division_key,
                round_number=round_number,
                must_be_completed=must_be_completed,
            )
        )

    standalone_counts: dict[PlayerId, int] = {}
    for outcome in round_.standalone_outcomes:
        player_id = outcome.player_id
        if player_id not in roster:
            violations.append(
                _violation(
                    InvariantCode.UNKNOWN_PLAYER,
                    f"Round {round_number} standalone outcome references unknown player "
                    f"{player_id}.",
                    division_key=division_key,
                    round_number=round_number,
                    context={"player_id": str(player_id), "role": "standalone"},
                )
            )
        if player_id in standalone_counts:
            violations.append(
                _violation(
                    InvariantCode.DUPLICATE_PLAYER_ENTRY,
                    f"Player {player_id} has more than one standalone outcome in round "
                    f"{round_number}.",
                    division_key=division_key,
                    round_number=round_number,
                    context={"player_id": str(player_id), "role": "standalone"},
                )
            )
            standalone_counts[player_id] += 1
        else:
            standalone_counts[player_id] = 1
        if player_id in board_counts:
            violations.append(
                _violation(
                    InvariantCode.PLAYER_BOARD_AND_STANDALONE,
                    f"Player {player_id} appears both on a board and in a standalone outcome "
                    f"in round {round_number}.",
                    division_key=division_key,
                    round_number=round_number,
                    board_number=first_board_for_player.get(player_id),
                    context={"player_id": str(player_id)},
                )
            )
        if started and participants is not None and player_id not in set(participants):
            violations.append(
                _violation(
                    InvariantCode.ENTRY_NOT_PARTICIPANT,
                    f"Round {round_number} standalone player {player_id} is not a round "
                    "participant.",
                    division_key=division_key,
                    round_number=round_number,
                    context={"player_id": str(player_id), "role": "standalone"},
                )
            )

    if participants is not None:
        seen_participants: set[PlayerId] = set()
        for player_id in participants:
            if player_id in seen_participants:
                violations.append(
                    _violation(
                        InvariantCode.DUPLICATE_PARTICIPANT,
                        f"Player {player_id} appears more than once in round "
                        f"{round_number} participants.",
                        division_key=division_key,
                        round_number=round_number,
                        context={"player_id": str(player_id)},
                    )
                )
            else:
                seen_participants.add(player_id)
            if player_id not in roster:
                violations.append(
                    _violation(
                        InvariantCode.UNKNOWN_PLAYER,
                        f"Round {round_number} participant {player_id} is not in the division.",
                        division_key=division_key,
                        round_number=round_number,
                        context={"player_id": str(player_id), "role": "participant"},
                    )
                )
        entry_players = set(board_counts) | set(standalone_counts)
        for player_id in sorted(seen_participants - entry_players, key=str):
            violations.append(
                _violation(
                    InvariantCode.PARTICIPANT_WITHOUT_ENTRY,
                    f"Round {round_number} participant {player_id} has no board or "
                    "standalone entry.",
                    division_key=division_key,
                    round_number=round_number,
                    context={"player_id": str(player_id)},
                )
            )
        if must_be_completed:
            resolved = {
                player_id
                for board in round_.boards
                if board.outcome is not None
                for player_id in board.players
            } | {outcome.player_id for outcome in round_.standalone_outcomes}
            for player_id in sorted(seen_participants - resolved, key=str):
                violations.append(
                    _violation(
                        InvariantCode.COMPLETED_ROUND_UNRESOLVED_PARTICIPANT,
                        f"Completed round {round_number} participant {player_id} has no "
                        "recorded outcome.",
                        division_key=division_key,
                        round_number=round_number,
                        context={"player_id": str(player_id)},
                    )
                )

    return tuple(violations)


def _check_plan_and_provenance(
    tournament: Tournament,
    plan: TournamentPlan,
) -> list[InvariantViolation]:
    violations: list[InvariantViolation] = []
    if (
        tournament.name != plan.name
        or tournament.planned_rounds != plan.planned_rounds
        or tournament.ruleset.identifier != plan.ruleset.identifier
        or tournament.ruleset.version != plan.ruleset.version
    ):
        violations.append(
            _violation(
                InvariantCode.PLAN_TOURNAMENT_MISMATCH,
                "Tournament name, planned rounds, or ruleset does not match the plan.",
                context={
                    "tournament_name": tournament.name,
                    "plan_name": plan.name,
                    "tournament_planned_rounds": tournament.planned_rounds,
                    "plan_planned_rounds": plan.planned_rounds,
                    "tournament_ruleset": (
                        f"{tournament.ruleset.identifier}/{tournament.ruleset.version}"
                    ),
                    "plan_ruleset": f"{plan.ruleset.identifier}/{plan.ruleset.version}",
                },
            )
        )
    prepared = tournament.prepared_plan
    if prepared is None:
        violations.append(
            _violation(
                InvariantCode.PLAN_TOURNAMENT_MISMATCH,
                "Tournament has no prepared plan provenance for a planned run.",
                context={"reason": "prepared_plan_missing"},
            )
        )
    elif prepared.digest != plan_digest(plan):
        violations.append(
            _violation(
                InvariantCode.PLAN_TOURNAMENT_MISMATCH,
                "Prepared plan digest does not match the simulation plan.",
                context={
                    "reason": "prepared_plan_digest",
                    "prepared_digest": prepared.digest,
                    "plan_digest": plan_digest(plan),
                },
            )
        )
    try:
        resolved = resolve_plan(plan)
    except PlanValidationError as exc:
        violations.append(
            _violation(
                InvariantCode.PLAN_TOURNAMENT_MISMATCH,
                f"Simulation plan does not resolve: {exc}",
                context={"reason": "plan_invalid", "path": exc.path},
            )
        )
        return violations

    if prepared is not None:
        divisions_by_id = {division.id: division for division in tournament.divisions}
        for resolved_division in resolved.divisions:
            division_id = prepared.division_ids_by_key.get(resolved_division.key)
            division = None if division_id is None else divisions_by_id.get(division_id)
            division_key = resolved_division.key
            if division_id is None or division is None:
                violations.append(
                    _violation(
                        InvariantCode.PLAN_TOURNAMENT_MISMATCH,
                        f"Prepared division '{resolved_division.key}' is missing from the "
                        "tournament.",
                        division_key=division_key,
                        context={"reason": "missing_division"},
                    )
                )
                continue
            for round_ in division.rounds:
                provenance = round_.pairing_provenance
                if provenance is None:
                    continue
                if round_.number < 1 or round_.number > plan.planned_rounds:
                    continue
                policy = resolved.policy_for(division_key, round_.number)
                if (
                    provenance.strategy_identifier != policy.strategy.identifier
                    or provenance.strategy_version != policy.strategy.version
                ):
                    violations.append(
                        _violation(
                            InvariantCode.PAIRING_PROVENANCE_MISMATCH,
                            f"Round {round_.number} provenance strategy "
                            f"{provenance.strategy_identifier}/{provenance.strategy_version} "
                            f"does not match plan policy "
                            f"{policy.strategy.identifier}/{policy.strategy.version}.",
                            division_key=division_key,
                            round_number=round_.number,
                            context={
                                "reason": "plan_strategy",
                                "actual_strategy": (
                                    f"{provenance.strategy_identifier}/"
                                    f"{provenance.strategy_version}"
                                ),
                                "expected_strategy": (
                                    f"{policy.strategy.identifier}/{policy.strategy.version}"
                                ),
                            },
                        )
                    )
                if policy.as_of_round is not None:
                    try:
                        snapshot = json.loads(provenance.input_snapshot)
                    except (json.JSONDecodeError, ValueError):
                        snapshot = None
                    actual_as_of = (
                        snapshot.get("as_of_round") if isinstance(snapshot, dict) else None
                    )
                    if actual_as_of != policy.as_of_round:
                        violations.append(
                            _violation(
                                InvariantCode.PAIRING_PROVENANCE_MISMATCH,
                                f"Round {round_.number} provenance as_of_round "
                                f"{actual_as_of!r} does not match plan policy "
                                f"{policy.as_of_round}.",
                                division_key=division_key,
                                round_number=round_.number,
                                context={
                                    "reason": "plan_as_of_round",
                                    "actual_as_of_round": (
                                        actual_as_of
                                        if isinstance(actual_as_of, int)
                                        and not isinstance(actual_as_of, bool)
                                        else None
                                    ),
                                    "expected_as_of_round": policy.as_of_round,
                                },
                            )
                        )
    return violations


def check_tournament_invariants(
    tournament: Tournament,
    *,
    plan: TournamentPlan | None = None,
    division_keys: Mapping[DivisionId, str] | None = None,
    require_completed: bool = False,
    require_pairing_provenance: bool = False,
) -> tuple[InvariantViolation, ...]:
    """Return all round, plan/provenance, and completion invariant violations."""

    violations: list[InvariantViolation] = []
    if plan is not None:
        violations.extend(_check_plan_and_provenance(tournament, plan))

    completion_required = require_completed or tournament.status is TournamentStatus.COMPLETED
    if require_completed and tournament.status is not TournamentStatus.COMPLETED:
        violations.append(
            _violation(
                InvariantCode.TOURNAMENT_NOT_COMPLETED,
                f"Tournament status is {tournament.status.value!r}, expected 'completed'.",
                context={"status": tournament.status.value},
            )
        )

    for division in tournament.divisions:
        division_key = _division_key_for(division.id, tournament, division_keys)
        round_numbers = [round_.number for round_ in division.rounds]
        expected_numbers = list(range(1, len(division.rounds) + 1))
        if round_numbers != expected_numbers:
            violations.append(
                _violation(
                    InvariantCode.ROUND_NUMBERING_INVALID,
                    f"Division round numbers {round_numbers!r} are not consecutive from 1.",
                    division_key=division_key,
                    context={
                        "round_numbers": tuple(str(number) for number in round_numbers),
                    },
                )
            )
        for round_ in division.rounds:
            if round_.number > tournament.planned_rounds:
                violations.append(
                    _violation(
                        InvariantCode.ROUND_EXCEEDS_PLANNED,
                        f"Round {round_.number} exceeds planned rounds "
                        f"{tournament.planned_rounds}.",
                        division_key=division_key,
                        round_number=round_.number,
                        context={"planned_rounds": tournament.planned_rounds},
                    )
                )
            violations.extend(
                check_round_invariants(
                    round_,
                    division,
                    division_key=division_key,
                    require_completed=completion_required,
                )
            )
            provenance = round_.pairing_provenance
            if require_pairing_provenance and provenance is None:
                violations.append(
                    _violation(
                        InvariantCode.MISSING_PAIRING_PROVENANCE,
                        f"Round {round_.number} has no pairing provenance.",
                        division_key=division_key,
                        round_number=round_.number,
                    )
                )
            if provenance is not None and provenance.ruleset != tournament.ruleset:
                violations.append(
                    _violation(
                        InvariantCode.PAIRING_PROVENANCE_MISMATCH,
                        f"Round {round_.number} pairing provenance ruleset does not match "
                        "the tournament ruleset.",
                        division_key=division_key,
                        round_number=round_.number,
                        context={
                            "reason": "ruleset",
                            "provenance_ruleset": (
                                f"{provenance.ruleset.identifier}/{provenance.ruleset.version}"
                            ),
                            "tournament_ruleset": (
                                f"{tournament.ruleset.identifier}/{tournament.ruleset.version}"
                            ),
                        },
                    )
                )
        if completion_required:
            rounds_by_number = {round_.number: round_ for round_ in division.rounds}
            for number in range(1, tournament.planned_rounds + 1):
                planned_round = rounds_by_number.get(number)
                if planned_round is None:
                    violations.append(
                        _violation(
                            InvariantCode.MISSING_PLANNED_ROUND,
                            f"Division is missing planned round {number}.",
                            division_key=division_key,
                            round_number=number,
                        )
                    )
                elif planned_round.status is not RoundStatus.COMPLETED:
                    violations.append(
                        _violation(
                            InvariantCode.PLANNED_ROUND_NOT_COMPLETED,
                            f"Planned round {number} is {planned_round.status.value}, "
                            "not completed.",
                            division_key=division_key,
                            round_number=number,
                            context={"status": planned_round.status.value},
                        )
                    )

    return tuple(violations)


@dataclass(slots=True)
class _Tally:
    wins: int = 0
    draws: int = 0
    losses: int = 0
    byes: int = 0
    forfeits: int = 0
    spread: int = 0

    @property
    def games(self) -> int:
        return self.wins + self.draws + self.losses

    @property
    def points_half_units(self) -> int:
        return 2 * self.wins + self.draws + 2 * self.byes


def _expected_tallies(division: Division) -> dict[PlayerId, _Tally]:
    tallies = {player.id: _Tally() for player in division.players}
    for round_ in division.rounds:
        if round_.status is RoundStatus.DRAFT:
            continue
        for board in round_.boards:
            outcome = board.outcome
            if outcome is None:
                continue
            player_1, player_2 = board.players
            if player_1 not in tallies or player_2 not in tallies:
                continue
            if isinstance(outcome, GameOutcome):
                spread = outcome.score_1 - outcome.score_2
                tallies[player_1].spread += spread
                tallies[player_2].spread -= spread
                if outcome.score_1 > outcome.score_2:
                    tallies[player_1].wins += 1
                    tallies[player_2].losses += 1
                elif outcome.score_1 < outcome.score_2:
                    tallies[player_2].wins += 1
                    tallies[player_1].losses += 1
                else:
                    tallies[player_1].draws += 1
                    tallies[player_2].draws += 1
            elif isinstance(outcome, ByeForfeitOutcome):
                bye_player = outcome.bye_player_id
                forfeiting_player = player_2 if bye_player == player_1 else player_1
                if bye_player in tallies:
                    tallies[bye_player].byes += 1
                    tallies[bye_player].spread += outcome.bye_spread
                if forfeiting_player in tallies:
                    tallies[forfeiting_player].forfeits += 1
                    tallies[forfeiting_player].spread += outcome.forfeit_spread
        for standalone in round_.standalone_outcomes:
            tally = tallies.get(standalone.player_id)
            if tally is None:
                continue
            if standalone.kind is StandaloneOutcomeKind.BYE:
                tally.byes += 1
            else:
                tally.forfeits += 1
            tally.spread += standalone.spread
    return tallies


def check_standings_invariants(
    tournament: Tournament,
    standings: DivisionStandings,
    *,
    division_key: str | None = None,
) -> tuple[InvariantViolation, ...]:
    """Return invariant violations for one derived division standings table."""

    violations: list[InvariantViolation] = []
    division = next(
        (item for item in tournament.divisions if item.id == standings.division_id),
        None,
    )
    if division is None:
        violations.append(
            _violation(
                InvariantCode.STANDINGS_METADATA_MISMATCH,
                f"Standings reference unknown division {standings.division_id}.",
                division_key=division_key,
                context={"reason": "unknown_division", "division_id": str(standings.division_id)},
            )
        )
        return tuple(violations)
    resolved_key = division_key or _division_key_for(division.id, tournament, None)
    if (
        standings.division_name != division.name
        or standings.ruleset.identifier != tournament.ruleset.identifier
        or standings.ruleset.version != tournament.ruleset.version
    ):
        violations.append(
            _violation(
                InvariantCode.STANDINGS_METADATA_MISMATCH,
                "Standings metadata does not match the division or tournament ruleset.",
                division_key=resolved_key,
                context={
                    "standings_division_name": standings.division_name,
                    "division_name": division.name,
                    "standings_ruleset": (
                        f"{standings.ruleset.identifier}/{standings.ruleset.version}"
                    ),
                    "tournament_ruleset": (
                        f"{tournament.ruleset.identifier}/{tournament.ruleset.version}"
                    ),
                },
            )
        )

    roster_ids = {player.id for player in division.players}
    seen_ids: set[PlayerId] = set()
    rows_by_player: dict[PlayerId, StandingsRow] = {}
    for row in standings.rows:
        if row.player_id in seen_ids:
            violations.append(
                _violation(
                    InvariantCode.STANDINGS_DUPLICATE_PLAYER,
                    f"Standings contain duplicate rows for player {row.player_id}.",
                    division_key=resolved_key,
                    context={"player_id": str(row.player_id)},
                )
            )
        else:
            seen_ids.add(row.player_id)
            rows_by_player[row.player_id] = row
        if row.player_id not in roster_ids:
            violations.append(
                _violation(
                    InvariantCode.STANDINGS_UNKNOWN_PLAYER,
                    f"Standings contain unknown division player {row.player_id}.",
                    division_key=resolved_key,
                    context={"player_id": str(row.player_id)},
                )
            )
        negative_fields = [
            field_name
            for field_name in (
                "wins",
                "draws",
                "losses",
                "byes",
                "forfeits",
                "games_played",
            )
            if getattr(row, field_name) < 0
        ]
        if negative_fields:
            violations.append(
                _violation(
                    InvariantCode.STANDINGS_NEGATIVE_COUNT,
                    f"Standings row for player {row.player_id} has negative counters: "
                    f"{', '.join(negative_fields)}.",
                    division_key=resolved_key,
                    context={"player_id": str(row.player_id), "fields": tuple(negative_fields)},
                )
            )
    for player_id in sorted(roster_ids - seen_ids, key=str):
        violations.append(
            _violation(
                InvariantCode.STANDINGS_MISSING_PLAYER,
                f"Division player {player_id} is missing from standings.",
                division_key=resolved_key,
                context={"player_id": str(player_id)},
            )
        )

    expected_tallies = _expected_tallies(division) if tournament.ruleset == WESPA_0_1 else {}
    for row in standings.rows:
        actual_counts = (
            row.wins,
            row.draws,
            row.losses,
            row.byes,
            row.forfeits,
        )
        expected = expected_tallies.get(row.player_id)
        expected_games = (
            expected.games if expected is not None else row.wins + row.draws + row.losses
        )
        if row.games_played != expected_games:
            violations.append(
                _violation(
                    InvariantCode.STANDINGS_GAME_COUNT_INCONSISTENT,
                    f"Standings row for player {row.player_id} has games_played="
                    f"{row.games_played} but expected {expected_games}.",
                    division_key=resolved_key,
                    context={
                        "player_id": str(row.player_id),
                        "games_played": row.games_played,
                        "expected_games_played": expected_games,
                    },
                )
            )
        if expected is None:
            continue
        expected_counts = (
            expected.wins,
            expected.draws,
            expected.losses,
            expected.byes,
            expected.forfeits,
        )
        if actual_counts != expected_counts:
            violations.append(
                _violation(
                    InvariantCode.STANDINGS_OUTCOME_COUNTS_INCONSISTENT,
                    f"Standings row for player {row.player_id} has outcome counts "
                    f"{actual_counts} but rounds imply {expected_counts}.",
                    division_key=resolved_key,
                    context={
                        "player_id": str(row.player_id),
                        "actual_counts": ",".join(str(value) for value in actual_counts),
                        "expected_counts": ",".join(str(value) for value in expected_counts),
                    },
                )
            )
        if row.points_half_units != expected.points_half_units:
            violations.append(
                _violation(
                    InvariantCode.STANDINGS_POINTS_INCONSISTENT,
                    f"Standings row for player {row.player_id} has "
                    f"{row.points_half_units} half-points but scoring implies "
                    f"{expected.points_half_units}.",
                    division_key=resolved_key,
                    context={
                        "player_id": str(row.player_id),
                        "points_half_units": row.points_half_units,
                        "expected_points_half_units": expected.points_half_units,
                    },
                )
            )
        if row.spread != expected.spread:
            violations.append(
                _violation(
                    InvariantCode.STANDINGS_SPREAD_INCONSISTENT,
                    f"Standings row for player {row.player_id} has spread {row.spread} "
                    f"but outcomes imply {expected.spread}.",
                    division_key=resolved_key,
                    context={
                        "player_id": str(row.player_id),
                        "spread": row.spread,
                        "expected_spread": expected.spread,
                    },
                )
            )
    return tuple(violations)


@dataclass(frozen=True, slots=True)
class StandingsCheckResult:
    """Derived standings (when successful) plus any invariant violations."""

    standings: DivisionStandings | None
    violations: tuple[InvariantViolation, ...]


def derive_and_check_standings(
    tournament: Tournament,
    division_id: DivisionId,
    *,
    division_key: str | None = None,
) -> StandingsCheckResult:
    """Derive standings and run invariant checks, capturing derivation failures."""

    try:
        standings = calculate_standings(tournament, division_id)
    except Exception as exc:
        error_type = f"{type(exc).__module__}.{type(exc).__qualname__}"
        violation = _violation(
            InvariantCode.STANDINGS_DERIVATION_FAILED,
            f"Standings derivation failed for division {division_id}: {exc}",
            division_key=division_key,
            context={
                "division_id": str(division_id),
                "error_type": error_type,
                "error_message": str(exc),
            },
        )
        return StandingsCheckResult(None, (violation,))
    violations = check_standings_invariants(
        tournament,
        standings,
        division_key=division_key,
    )
    return StandingsCheckResult(standings, violations)
