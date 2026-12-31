from collections.abc import Callable
from uuid import UUID

import pytest

from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    DuplicateError,
    InvalidValueError,
    Player,
    PlayerId,
    PlayerNotActiveError,
    PlayerStatus,
    Round,
    RoundNotReadyError,
    RoundStateError,
    RoundStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentNotCompletableError,
    TournamentNotInProgressError,
    TournamentStatus,
)
from tests.support import confirmed_player

TOURNAMENT_ID = TournamentId(UUID(int=1))
DIV_A = DivisionId(UUID(int=2))
DIV_B = DivisionId(UUID(int=3))
P1 = PlayerId(UUID(int=11))
P2 = PlayerId(UUID(int=12))
P3 = PlayerId(UUID(int=13))
P4 = PlayerId(UUID(int=14))
P5 = PlayerId(UUID(int=15))
P6 = PlayerId(UUID(int=16))
PLAYERS = (P1, P2, P3, P4, P5, P6)
RULESET = RulesetRef("wespa", "0.1")


def _new_tournament(planned_rounds: int = 2) -> Tournament:
    return Tournament.create(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
    )


def _started_tournament(count: int = 4, *, planned_rounds: int = 2) -> Tournament:
    tournament = _new_tournament(planned_rounds).add_division(DIV_A, "Open")
    for index in range(count):
        tournament = tournament.add_player(
            DIV_A,
            PLAYERS[index],
            index + 1,
            confirmed_player(f"Player {index + 1}"),
        )
    return tournament.start()


def _round(tournament: Tournament, number: int = 1) -> Round:
    return tournament.divisions[0].rounds[number - 1]


def _board(tournament: Tournament, board_number: int, round_number: int = 1) -> Board:
    return next(
        board for board in _round(tournament, round_number).boards if board.number == board_number
    )


def _standalone(tournament: Tournament, player_id: PlayerId, number: int = 1) -> StandaloneOutcome:
    return next(
        outcome
        for outcome in _round(tournament, number).standalone_outcomes
        if outcome.player_id == player_id
    )


def test_granular_draft_editing_updates_plan_and_preserves_round_invariants() -> None:
    tournament = _started_tournament(6, planned_rounds=2).create_round(DIV_A)

    added = tournament.add_draft_board(
        DIV_A,
        1,
        1,
        P1,
        P2,
        first_player_id=P1,
    )
    assert added.state_version == tournament.state_version + 1
    assert _board(added, 1) == Board(1, (P1, P2), first_player_id=P1)

    two_boards = added.add_draft_board(DIV_A, 1, 2, P3, P4)
    with pytest.raises(DuplicateError, match="Board number"):
        two_boards.add_draft_board(DIV_A, 1, 2, P5, P6)

    oriented = two_boards.set_draft_board_first_player(DIV_A, 1, 2, P4)
    assert _board(oriented, 2).first_player_id == P4
    cleared = oriented.set_draft_board_first_player(DIV_A, 1, 2, None)
    assert _board(cleared, 2).first_player_id is None
    with pytest.raises(InvalidValueError, match="first_player_id"):
        cleared.set_draft_board_first_player(DIV_A, 1, 2, P1)

    renumbered = cleared.set_draft_board_number(DIV_A, 1, 2, 4)
    assert [board.number for board in _round(renumbered).boards] == [1, 4]
    assert _board(renumbered, 4).players == (P3, P4)

    players_replaced = renumbered.set_draft_board_players(DIV_A, 1, 1, P1, P5)
    assert _board(players_replaced, 1).players == (P1, P5)
    assert _board(players_replaced, 1).first_player_id == P1

    orientation_cleared = players_replaced.set_draft_board_players(DIV_A, 1, 1, P2, P6)
    assert _board(orientation_cleared, 1).players == (P2, P6)
    assert _board(orientation_cleared, 1).first_player_id is None

    with_standalone = orientation_cleared.add_draft_standalone_outcome(
        DIV_A, 1, P5, StandaloneOutcomeKind.BYE
    )
    assert _standalone(with_standalone, P5) == StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100)

    with_override = with_standalone.add_draft_standalone_outcome(
        DIV_A, 1, P1, StandaloneOutcomeKind.FORFEIT, -25
    )
    assert _standalone(with_override, P1) == StandaloneOutcome(
        P1, StandaloneOutcomeKind.FORFEIT, -25
    )

    with pytest.raises(DuplicateError, match="both on a board"):
        with_override.add_draft_standalone_outcome(DIV_A, 1, P2, StandaloneOutcomeKind.BYE)

    without_p5 = with_override.remove_draft_standalone_outcome(DIV_A, 1, P5)
    assert all(outcome.player_id != P5 for outcome in _round(without_p5).standalone_outcomes)
    with pytest.raises(InvalidValueError, match="no standalone outcome"):
        without_p5.remove_draft_standalone_outcome(DIV_A, 1, P5)

    without_board = without_p5.remove_draft_board(DIV_A, 1, 4)
    assert [board.number for board in _round(without_board).boards] == [1]
    assert without_board.state_version == tournament.state_version + 11


def test_granular_draft_editing_validates_active_players() -> None:
    tournament = _started_tournament(4).withdraw_player(P4).create_round(DIV_A)
    before = tournament

    with pytest.raises(PlayerNotActiveError):
        tournament.add_draft_board(DIV_A, 1, 1, P3, P4)
    with pytest.raises(PlayerNotActiveError):
        tournament.add_draft_standalone_outcome(DIV_A, 1, P4, StandaloneOutcomeKind.BYE)

    valid = tournament.add_draft_board(DIV_A, 1, 1, P1, P2)
    with pytest.raises(PlayerNotActiveError):
        valid.set_draft_board_players(DIV_A, 1, 1, P2, P4)

    assert tournament == before
    assert valid.state_version == tournament.state_version + 1


def _granular_calls(tournament: Tournament) -> tuple[Callable[[], Tournament], ...]:
    return (
        lambda: tournament.add_draft_board(DIV_A, 1, 3, P1, P3),
        lambda: tournament.remove_draft_board(DIV_A, 1, 1),
        lambda: tournament.set_draft_board_players(DIV_A, 1, 1, P1, P3),
        lambda: tournament.set_draft_board_number(DIV_A, 1, 1, 9),
        lambda: tournament.set_draft_board_first_player(DIV_A, 1, 1, P1),
        lambda: tournament.add_draft_standalone_outcome(DIV_A, 1, P1, StandaloneOutcomeKind.BYE),
        lambda: tournament.remove_draft_standalone_outcome(DIV_A, 1, P1),
    )


def test_granular_draft_editing_is_refused_in_started_and_completed_tournaments() -> None:
    draft = _started_tournament(4, planned_rounds=1).create_round(DIV_A)
    draft = draft.set_draft_round(
        DIV_A,
        1,
        (
            Board(1, (P1, P2), first_player_id=P1),
            Board(2, (P3, P4)),
        ),
    )
    started = draft.start_round(DIV_A, 1)
    for call in _granular_calls(started):
        with pytest.raises(RoundStateError, match="in_progress"):
            call()
    assert started.state_version == draft.state_version + 1

    completed_round = started.record_game_result(DIV_A, 1, 1, 400, 300)
    completed_round = completed_round.record_game_result(DIV_A, 1, 2, 350, 350)
    completed = completed_round.complete()
    for call in _granular_calls(completed):
        with pytest.raises(TournamentNotInProgressError):
            call()
    assert completed.state_version == completed_round.state_version + 1


def test_board_bye_forfeit_spread_corrections_preserve_identity_and_partial_updates() -> None:
    tournament = _started_tournament(4, planned_rounds=1).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (
            Board(1, (P1, P2), first_player_id=P2),
            Board(2, (P3, P4), first_player_id=P3),
        ),
    ).start_round(DIV_A, 1)
    tournament = tournament.record_no_show(DIV_A, 1, 1, P2)

    corrected_bye = tournament.correct_bye_forfeit_spread(DIV_A, 1, 1, bye_spread=75)
    assert _board(corrected_bye, 1).players == (P1, P2)
    assert _board(corrected_bye, 1).first_player_id == P2
    assert _board(corrected_bye, 1).outcome == ByeForfeitOutcome(P1, 75, -100)

    corrected_forfeit = corrected_bye.correct_bye_forfeit_spread(DIV_A, 1, 1, forfeit_spread=-40)
    assert _board(corrected_forfeit, 1).outcome == ByeForfeitOutcome(P1, 75, -40)

    corrected_both = corrected_forfeit.correct_bye_forfeit_spread(
        DIV_A, 1, 1, bye_spread=50, forfeit_spread=-25
    )
    assert _board(corrected_both, 1).outcome == ByeForfeitOutcome(P1, 50, -25)
    assert corrected_both.state_version == tournament.state_version + 3

    with pytest.raises(InvalidValueError, match="at least one"):
        corrected_both.correct_bye_forfeit_spread(DIV_A, 1, 1)
    with pytest.raises(InvalidValueError, match="does not contain a bye/forfeit"):
        corrected_both.correct_bye_forfeit_spread(DIV_A, 1, 2, bye_spread=10)

    with_game = corrected_both.record_game_result(DIV_A, 1, 2, 400, 300)
    assert _round(with_game).status is RoundStatus.COMPLETED
    with pytest.raises(InvalidValueError, match="does not contain a bye/forfeit"):
        with_game.correct_bye_forfeit_spread(DIV_A, 1, 2, bye_spread=10)

    corrected_completed_round = with_game.correct_bye_forfeit_spread(DIV_A, 1, 1, bye_spread=60)
    assert _board(corrected_completed_round, 1).outcome == ByeForfeitOutcome(P1, 60, -25)

    completed = corrected_completed_round.complete()
    with pytest.raises(TournamentNotInProgressError):
        completed.correct_bye_forfeit_spread(DIV_A, 1, 1, bye_spread=10)


def test_standalone_spread_correction_preserves_kind_and_allows_completed_round() -> None:
    tournament = _started_tournament(5, planned_rounds=1).withdraw_player(P5)
    outcomes = (
        StandaloneOutcome(P1, StandaloneOutcomeKind.BYE, 100),
        StandaloneOutcome(P2, StandaloneOutcomeKind.FORFEIT, -100),
        StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 0),
        StandaloneOutcome(P4, StandaloneOutcomeKind.FORFEIT, 0),
    )
    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 1, (), outcomes).start_round(DIV_A, 1)
    assert _round(tournament).status is RoundStatus.COMPLETED

    corrected = tournament.correct_standalone_outcome_spread(DIV_A, 1, P1, 125)
    assert _standalone(corrected, P1) == StandaloneOutcome(P1, StandaloneOutcomeKind.BYE, 125)
    assert _standalone(corrected, P2) == StandaloneOutcome(P2, StandaloneOutcomeKind.FORFEIT, -100)
    assert corrected.state_version == tournament.state_version + 1

    corrected_forfeit = corrected.correct_standalone_outcome_spread(DIV_A, 1, P2, 10)
    assert _standalone(corrected_forfeit, P2) == StandaloneOutcome(
        P2, StandaloneOutcomeKind.FORFEIT, 10
    )

    with pytest.raises(InvalidValueError, match="no standalone outcome"):
        corrected_forfeit.correct_standalone_outcome_spread(DIV_A, 1, P5, 50)

    completed = corrected_forfeit.complete()
    with pytest.raises(TournamentNotInProgressError):
        completed.correct_standalone_outcome_spread(DIV_A, 1, P1, 200)


def test_spread_corrections_are_refused_in_draft_rounds() -> None:
    tournament = _started_tournament(4, planned_rounds=1).create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (Board(1, (P1, P2)),),
        (
            StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 100),
            StandaloneOutcome(P4, StandaloneOutcomeKind.FORFEIT, -100),
        ),
    )

    with pytest.raises(RoundStateError, match="draft"):
        tournament.correct_bye_forfeit_spread(DIV_A, 1, 1, bye_spread=50)
    with pytest.raises(RoundStateError, match="draft"):
        tournament.correct_standalone_outcome_spread(DIV_A, 1, P3, 150)


def test_completion_guard_reports_missing_draft_and_in_progress_rounds() -> None:
    tournament = _started_tournament(4, planned_rounds=2)

    with pytest.raises(TournamentNotCompletableError) as exc_info:
        tournament.complete()
    assert exc_info.value.reasons == ("division 'Open' is missing rounds 1, 2 of 2 planned rounds",)
    assert tournament.status is TournamentStatus.IN_PROGRESS

    round_one_draft = tournament.create_round(DIV_A)
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        round_one_draft.complete()
    assert exc_info.value.reasons == (
        "division 'Open' is missing round 2 of 2 planned rounds",
        "division 'Open' round 1 is draft",
    )

    round_one_started = round_one_draft.set_draft_round(
        DIV_A, 1, (Board(1, (P1, P2)), Board(2, (P3, P4)))
    ).start_round(DIV_A, 1)
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        round_one_started.complete()
    assert exc_info.value.reasons == (
        "division 'Open' is missing round 2 of 2 planned rounds",
        "division 'Open' round 1 is in_progress",
    )

    round_one_done = round_one_started.record_game_result(DIV_A, 1, 1, 400, 300)
    round_one_done = round_one_done.record_game_result(DIV_A, 1, 2, 350, 350)
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        round_one_done.complete()
    assert exc_info.value.reasons == ("division 'Open' is missing round 2 of 2 planned rounds",)

    round_two_draft = round_one_done.create_round(DIV_A).set_draft_round(
        DIV_A, 2, (Board(1, (P1, P3)), Board(2, (P2, P4)))
    )
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        round_two_draft.complete()
    assert exc_info.value.reasons == ("division 'Open' round 2 is draft",)

    round_two_started = round_two_draft.start_round(DIV_A, 2)
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        round_two_started.complete()
    assert exc_info.value.reasons == ("division 'Open' round 2 is in_progress",)

    ready = round_two_started.record_game_result(DIV_A, 2, 1, 400, 300)
    ready = ready.record_game_result(DIV_A, 2, 2, 350, 350)
    completed = ready.complete()
    assert completed.status is TournamentStatus.COMPLETED
    assert completed.state_version == ready.state_version + 1


def test_completion_guard_names_every_incomplete_division() -> None:
    tournament = _new_tournament(planned_rounds=1)
    tournament = tournament.add_division(DIV_A, "Open")
    tournament = tournament.add_division(DIV_B, "Intermediate")
    tournament = tournament.add_player(DIV_A, P1, 1, confirmed_player("Alice"))
    tournament = tournament.add_player(DIV_A, P2, 2, confirmed_player("Bob"))
    tournament = tournament.add_player(DIV_B, P3, 1, confirmed_player("Cara"))
    tournament = tournament.add_player(DIV_B, P4, 2, confirmed_player("Dana"))
    started = tournament.start()

    with pytest.raises(TournamentNotCompletableError) as exc_info:
        started.complete()

    assert exc_info.value.reasons == (
        "division 'Open' is missing round 1 of 1 planned rounds",
        "division 'Intermediate' is missing round 1 of 1 planned rounds",
    )


def test_start_round_reports_missing_active_players_with_readable_identity() -> None:
    tournament = _started_tournament(4).create_round(DIV_A)
    partial = tournament.add_draft_board(DIV_A, 1, 1, P1, P2)

    with pytest.raises(RoundNotReadyError) as exc_info:
        partial.start_round(DIV_A, 1)

    assert exc_info.value.round_number == 1
    assert exc_info.value.reasons == (
        f"active players without a board or bye/forfeit: #3 Player 3 ({P3}), #4 Player 4 ({P4})",
    )
    assert partial.state_version == tournament.state_version + 1


def test_start_round_reports_stale_draft_with_withdrawn_player_wrongly_included() -> None:
    draft = _started_tournament(4, planned_rounds=1).create_round(DIV_A)
    draft = draft.add_draft_board(DIV_A, 1, 1, P1, P2)
    draft = draft.add_draft_standalone_outcome(DIV_A, 1, P3, StandaloneOutcomeKind.BYE)

    # Public withdrawal workflows remove withdrawn players from draft entries, so
    # simulate a stale draft fixture to exercise start_round's defensive coverage check.
    division = draft.divisions[0]
    stale_players = tuple(
        Player(player.id, player.display_number, player.details, PlayerStatus.WITHDRAWN)
        if player.id == P3
        else player
        for player in division.players
    )
    stale_division = Division(division.id, division.name, stale_players, division.rounds)
    object.__setattr__(draft, "divisions", (stale_division,))
    version_before = draft.state_version

    with pytest.raises(RoundNotReadyError) as exc_info:
        draft.start_round(DIV_A, 1)

    assert exc_info.value.round_number == 1
    assert exc_info.value.reasons == (
        f"active players without a board or bye/forfeit: #4 Player 4 ({P4})",
        f"assigned players who are not active: #3 Player 3 ({P3})",
    )
    assert draft.state_version == version_before
