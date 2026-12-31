from dataclasses import FrozenInstanceError
from uuid import UUID

import pytest

from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    DuplicateError,
    GameOutcome,
    InvalidTransitionError,
    InvalidValueError,
    PairingProvenance,
    Player,
    PlayerId,
    PlayerNotActiveError,
    PlayerStatus,
    Round,
    RoundNotFoundError,
    RoundNotReadyError,
    RoundStateError,
    RoundStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentNotInProgressError,
    TournamentNotInSetupError,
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
PROVENANCE = PairingProvenance(
    ruleset=RULESET,
    strategy_identifier="seeded_random",
    strategy_version="1",
    input_snapshot='{"options":{"kind":"seeded_random"},"round_number":1,"seed":42}',
    seed=42,
)


def _new_tournament(planned_rounds: int = 6) -> Tournament:
    return Tournament.create(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
    )


def _started_tournament(count: int = 4, *, planned_rounds: int = 6) -> Tournament:
    tournament = _new_tournament(planned_rounds).add_division(DIV_A, "Open")
    for index in range(count):
        tournament = tournament.add_player(
            DIV_A,
            PLAYERS[index],
            index + 1,
            confirmed_player(f"Player {index + 1}"),
        )
    return tournament.start()


def _two_division_tournament() -> Tournament:
    tournament = _new_tournament()
    tournament = tournament.add_division(DIV_A, "Open")
    tournament = tournament.add_division(DIV_B, "Intermediate")
    for division_id, players in ((DIV_A, (P1, P2)), (DIV_B, (P3, P4))):
        for number, player_id in enumerate(players, start=1):
            tournament = tournament.add_player(
                division_id,
                player_id,
                number,
                confirmed_player(f"Player {number}"),
            )
    return tournament.start()


def _round(tournament: Tournament, division_id: DivisionId = DIV_A) -> Round:
    division = next(item for item in tournament.divisions if item.id == division_id)
    return division.rounds[0]


def test_pairing_provenance_validates_and_cleans_its_fields() -> None:
    provenance = PairingProvenance(
        ruleset=RulesetRef(" wespa ", " 0.1 "),
        strategy_identifier="  round_robin  ",
        strategy_version=" 1 ",
        input_snapshot="  exact canonical text  ",
        seed=None,
    )

    assert provenance.ruleset == RULESET
    assert provenance.strategy_identifier == "round_robin"
    assert provenance.strategy_version == "1"
    assert provenance.input_snapshot == "  exact canonical text  "
    assert provenance.seed is None
    assert provenance == PairingProvenance(
        ruleset=RULESET,
        strategy_identifier="round_robin",
        strategy_version="1",
        input_snapshot="  exact canonical text  ",
        seed=None,
    )
    assert provenance != PROVENANCE
    assert hash(provenance) == hash(
        PairingProvenance(
            ruleset=RULESET,
            strategy_identifier="round_robin",
            strategy_version="1",
            input_snapshot="  exact canonical text  ",
            seed=None,
        )
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("strategy_identifier", ""),
        ("strategy_identifier", "   "),
        ("strategy_identifier", 1),
        ("strategy_version", "\t"),
        ("strategy_version", None),
        ("input_snapshot", ""),
        ("input_snapshot", "  \n "),
        ("input_snapshot", 123),
        ("seed", True),
        ("seed", False),
        ("seed", "42"),
        ("seed", 1.5),
    ],
)
def test_pairing_provenance_rejects_invalid_fields(field: str, value: object) -> None:
    arguments: dict[str, object] = {
        "ruleset": RULESET,
        "strategy_identifier": "seeded_random",
        "strategy_version": "1",
        "input_snapshot": "{}",
        "seed": 42,
    }
    arguments[field] = value

    with pytest.raises(InvalidValueError, match=field):
        PairingProvenance(**arguments)  # type: ignore[arg-type]


def test_pairing_provenance_rejects_non_ruleset_reference_and_is_immutable() -> None:
    with pytest.raises(InvalidValueError, match="ruleset"):
        PairingProvenance(
            ruleset="wespa 0.1",  # type: ignore[arg-type]
            strategy_identifier="seeded_random",
            strategy_version="1",
            input_snapshot="{}",
        )

    with pytest.raises(FrozenInstanceError):
        PROVENANCE.__setattr__("seed", 7)
    with pytest.raises(FrozenInstanceError):
        PROVENANCE.__setattr__("input_snapshot", "changed")


def test_round_carries_optional_provenance_without_changing_validation_or_status() -> None:
    board = Board(1, (P1, P2), first_player_id=P1)
    bye = StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 100)
    draft = Round(1, boards=(board,), standalone_outcomes=(bye,), pairing_provenance=PROVENANCE)
    equivalent = Round(
        1, boards=(board,), standalone_outcomes=(bye,), pairing_provenance=PROVENANCE
    )
    without_provenance = Round(1, boards=(board,), standalone_outcomes=(bye,))

    assert draft == equivalent
    assert draft != without_provenance
    assert without_provenance.pairing_provenance is None
    assert draft.status is RoundStatus.DRAFT
    assert draft.entry_player_ids == frozenset({P1, P2, P3})

    in_progress = Round(
        1,
        boards=(board,),
        standalone_outcomes=(bye,),
        participants=(P1, P2, P3),
        pairing_provenance=PROVENANCE,
    )
    completed = Round(
        1,
        boards=(Board(1, (P1, P2), outcome=GameOutcome(400, 350)),),
        standalone_outcomes=(bye,),
        participants=(P1, P2, P3),
        pairing_provenance=PROVENANCE,
    )
    assert in_progress.status is RoundStatus.IN_PROGRESS
    assert completed.status is RoundStatus.COMPLETED
    assert completed.pairing_provenance == PROVENANCE

    with pytest.raises(InvalidValueError, match="pairing_provenance"):
        Round(1, pairing_provenance="not provenance")  # type: ignore[arg-type]


def test_outcome_values_allow_signed_and_equal_scores() -> None:
    game = GameOutcome(-25, -25)
    bye_forfeit = ByeForfeitOutcome(P1, -10, 25)
    bye = StandaloneOutcome(P1, StandaloneOutcomeKind.BYE, 125)
    forfeit = StandaloneOutcome(P2, StandaloneOutcomeKind.FORFEIT, -75)

    assert game.score_1 == -25
    assert game.score_2 == -25
    assert bye_forfeit.bye_spread == -10
    assert bye_forfeit.forfeit_spread == 25
    assert bye.spread == 125
    assert forfeit.spread == -75


def test_outcome_values_reject_non_integer_inputs() -> None:
    with pytest.raises(InvalidValueError, match="score_1"):
        GameOutcome(True, 0)
    with pytest.raises(InvalidValueError, match="score_2"):
        GameOutcome(0, False)
    with pytest.raises(InvalidValueError, match="bye_spread"):
        ByeForfeitOutcome(P1, True, -100)
    with pytest.raises(InvalidValueError, match="forfeit_spread"):
        ByeForfeitOutcome(P1, 100, True)
    with pytest.raises(InvalidValueError, match="spread"):
        StandaloneOutcome(P1, StandaloneOutcomeKind.BYE, True)


def test_board_validates_players_orientation_and_outcome_owner() -> None:
    board = Board(
        1,
        (P1, P2),
        first_player_id=P2,
        outcome=ByeForfeitOutcome(P1, 100, -100),
    )

    assert board.number == 1
    assert board.first_player_id == P2
    assert isinstance(board.outcome, ByeForfeitOutcome)

    with pytest.raises(InvalidValueError, match="two different players"):
        Board(1, (P1, P1))
    with pytest.raises(InvalidValueError, match="first_player_id"):
        Board(1, (P1, P2), first_player_id=P3)
    with pytest.raises(InvalidValueError, match="bye_player_id"):
        Board(1, (P1, P2), outcome=ByeForfeitOutcome(P3, 100, -100))
    with pytest.raises(InvalidValueError, match="board number"):
        Board(0, (P1, P2))


def test_round_sorts_entries_and_exposes_player_sets() -> None:
    board_one = Board(1, (P1, P2), outcome=GameOutcome(400, 350))
    board_three = Board(3, (P3, P4))
    round_ = Round(
        1,
        boards=(board_three, board_one),
        standalone_outcomes=(StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),),
        participants=(P1, P2, P3, P4, P5),
    )

    assert [board.number for board in round_.boards] == [1, 3]
    assert round_.entry_player_ids == frozenset({P1, P2, P3, P4, P5})
    assert round_.resolved_player_ids == frozenset({P1, P2, P5})
    assert round_.unresolved_player_ids == frozenset({P3, P4})
    assert round_.status is RoundStatus.IN_PROGRESS


def test_round_rejects_duplicate_entries() -> None:
    with pytest.raises(DuplicateError, match="Board number"):
        Round(1, boards=(Board(1, (P1, P2)), Board(1, (P3, P4))))
    with pytest.raises(DuplicateError, match="more than once"):
        Round(1, boards=(Board(1, (P1, P2)), Board(2, (P1, P3))))
    with pytest.raises(DuplicateError, match="both on a board"):
        Round(
            1,
            boards=(Board(1, (P1, P2)),),
            standalone_outcomes=(StandaloneOutcome(P1, StandaloneOutcomeKind.BYE, 100),),
        )
    with pytest.raises(DuplicateError, match="standalone outcome"):
        Round(
            1,
            standalone_outcomes=(
                StandaloneOutcome(P1, StandaloneOutcomeKind.BYE, 100),
                StandaloneOutcome(P1, StandaloneOutcomeKind.FORFEIT, -100),
            ),
        )


def test_draft_round_rejects_board_outcomes_and_invalid_participants() -> None:
    with pytest.raises(InvalidValueError, match="draft round"):
        Round(1, boards=(Board(1, (P1, P2), outcome=GameOutcome(400, 350)),))

    with pytest.raises(InvalidValueError, match="not a round participant"):
        Round(
            1,
            boards=(Board(1, (P1, P2)),),
            participants=(P1,),
        )

    with pytest.raises(DuplicateError, match="participants"):
        Round(1, participants=(P1, P1))


def test_round_status_is_derived_from_participants_and_outcomes() -> None:
    board = Board(1, (P1, P2))
    bye = StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 100)
    in_progress = Round(1, boards=(board,), standalone_outcomes=(bye,), participants=(P1, P2, P3))

    assert in_progress.status is RoundStatus.IN_PROGRESS
    assert in_progress.unresolved_player_ids == frozenset({P1, P2})

    completed = Round(
        1,
        boards=(Board(1, (P1, P2), outcome=GameOutcome(350, 350)),),
        standalone_outcomes=(bye,),
        participants=(P3, P1, P2),
    )

    assert completed.participants == (P1, P2, P3)
    assert completed.status is RoundStatus.COMPLETED
    assert completed.unresolved_player_ids == frozenset()
    assert Round(1, participants=()).status is RoundStatus.COMPLETED


def test_tournament_spread_defaults_and_reconfiguration() -> None:
    tournament = _new_tournament()

    assert tournament.default_bye_spread == 100
    assert tournament.default_forfeit_spread == -100

    updated = tournament.reconfigure(default_bye_spread=75, default_forfeit_spread=-50)

    assert updated.default_bye_spread == 75
    assert updated.default_forfeit_spread == -50
    assert updated.state_version == tournament.state_version + 1
    assert tournament.default_bye_spread == 100

    with pytest.raises(InvalidValueError, match="default_bye_spread"):
        tournament.reconfigure(default_bye_spread=True)
    with pytest.raises(InvalidValueError, match="default_forfeit_spread"):
        tournament.reconfigure(default_forfeit_spread=True)
    with pytest.raises(TournamentNotInSetupError):
        _started_tournament().reconfigure(default_bye_spread=50)


def test_rounds_are_created_consecutively_within_planned_count() -> None:
    tournament = _started_tournament(planned_rounds=2)

    first = tournament.create_round(DIV_A)
    second = first.create_round(DIV_A)

    assert [round_.number for round_ in second.divisions[0].rounds] == [1, 2]
    assert first.divisions[0].rounds[0].status is RoundStatus.DRAFT
    assert second.state_version == tournament.state_version + 2

    with pytest.raises(InvalidValueError, match="consecutive"):
        _started_tournament(planned_rounds=3).create_round(DIV_A, 2)
    with pytest.raises(InvalidValueError, match="exceeds the planned count"):
        second.create_round(DIV_A)
    with pytest.raises(RoundNotFoundError):
        second.set_draft_round(DIV_A, 9, (), ())


def test_round_creation_and_mutation_require_an_in_progress_tournament() -> None:
    setup = _new_tournament()
    with pytest.raises(TournamentNotInProgressError):
        setup.create_round(DIV_A)

    ready = _started_tournament(planned_rounds=1).create_round(DIV_A)
    ready = ready.set_draft_round(
        DIV_A,
        1,
        (),
        tuple(
            StandaloneOutcome(player_id, StandaloneOutcomeKind.BYE, 100)
            for player_id in (P1, P2, P3, P4)
        ),
    ).start_round(DIV_A, 1)
    completed = ready.complete()
    with pytest.raises(TournamentNotInProgressError):
        completed.create_round(DIV_A)

    with pytest.raises(TournamentNotInProgressError):
        setup.withdraw_player(P1)
    with pytest.raises(InvalidTransitionError):
        setup.reopen()
    with pytest.raises(InvalidTransitionError):
        _started_tournament().reopen()


def test_divisions_have_independent_round_numbers() -> None:
    tournament = _two_division_tournament()

    with_round_a = tournament.create_round(DIV_A)
    with_round_b = with_round_a.create_round(DIV_B)

    division_a = next(item for item in with_round_b.divisions if item.id == DIV_A)
    division_b = next(item for item in with_round_b.divisions if item.id == DIV_B)
    assert [round_.number for round_ in division_a.rounds] == [1]
    assert [round_.number for round_ in division_b.rounds] == [1]


def test_draft_plan_can_be_replaced_before_start_only() -> None:
    tournament = _started_tournament(5).create_round(DIV_A)
    boards = (
        Board(2, (P3, P4), first_player_id=P3),
        Board(1, (P1, P2), first_player_id=P1),
    )
    bye = StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100)

    with_bye = tournament.set_draft_round(DIV_A, 1, boards, (bye,))
    round_ = _round(with_bye)

    assert [board.number for board in round_.boards] == [1, 2]
    assert round_.boards[0].first_player_id == P1
    assert round_.boards[1].first_player_id == P3
    assert round_.standalone_outcomes == (bye,)
    assert round_.status is RoundStatus.DRAFT
    assert with_bye.state_version == tournament.state_version + 1

    replaced = with_bye.set_draft_round(DIV_A, 1, (Board(1, (P1, P3)), Board(2, (P2, P4))))
    assert _round(replaced, DIV_A).standalone_outcomes == ()
    assert _round(replaced).boards[0].players == (P1, P3)

    started = with_bye.start_round(DIV_A, 1)
    with pytest.raises(RoundStateError, match="change a draft round"):
        started.set_draft_round(DIV_A, 1, ())


def test_draft_plan_rejects_outcomes_in_draft_and_withdrawn_players() -> None:
    tournament = _started_tournament(4).create_round(DIV_A)

    with pytest.raises(InvalidValueError, match="draft round"):
        tournament.set_draft_round(
            DIV_A,
            1,
            (Board(1, (P1, P2), outcome=GameOutcome(400, 300)),),
        )

    withdrawn = tournament.withdraw_player(P1)
    with pytest.raises(PlayerNotActiveError):
        withdrawn.set_draft_round(DIV_A, 1, (Board(1, (P1, P2)),))


def test_start_round_requires_exact_coverage_of_active_players() -> None:
    tournament = _started_tournament(4).create_round(DIV_A)
    partial = tournament.set_draft_round(DIV_A, 1, (Board(1, (P1, P2)),))

    with pytest.raises(RoundNotReadyError) as exc_info:
        partial.start_round(DIV_A, 1)

    assert exc_info.value.round_number == 1
    assert exc_info.value.reasons == (
        f"active players without a board or bye/forfeit: #3 Player 3 ({P3}), #4 Player 4 ({P4})",
    )
    assert partial.state_version == tournament.state_version + 1


def test_start_round_snapshots_participants_and_can_complete_immediately() -> None:
    tournament = _started_tournament(3).create_round(DIV_A)
    outcomes = tuple(
        StandaloneOutcome(player_id, StandaloneOutcomeKind.BYE, 100 + number)
        for number, player_id in enumerate((P1, P2, P3))
    )
    prepared = tournament.set_draft_round(DIV_A, 1, (), outcomes)

    started = prepared.start_round(DIV_A, 1)
    round_ = _round(started)

    assert round_.participants == (P1, P2, P3)
    assert round_.status is RoundStatus.COMPLETED
    assert started.state_version == prepared.state_version + 1

    with pytest.raises(RoundStateError, match="start a round"):
        started.start_round(DIV_A, 1)


def test_started_round_has_non_null_participants_even_when_empty() -> None:
    tournament = _started_tournament(3).withdraw_player(P1)
    tournament = tournament.withdraw_player(P2).withdraw_player(P3)
    tournament = tournament.create_round(DIV_A)

    started = tournament.start_round(DIV_A, 1)

    assert _round(started).participants == ()
    assert _round(started).status is RoundStatus.COMPLETED


def test_starting_a_new_round_does_not_wait_for_an_earlier_round() -> None:
    tournament = _started_tournament(4).create_round(DIV_A)
    first = tournament.set_draft_round(DIV_A, 1, (Board(1, (P1, P2)), Board(2, (P3, P4))))
    first = first.start_round(DIV_A, 1)
    second = first.create_round(DIV_A).set_draft_round(
        DIV_A, 2, (Board(1, (P1, P3)), Board(2, (P2, P4)))
    )
    second = second.start_round(DIV_A, 2)

    division = second.divisions[0]
    assert [round_.status for round_ in division.rounds] == [
        RoundStatus.IN_PROGRESS,
        RoundStatus.IN_PROGRESS,
    ]


def test_division_and_tournament_reject_inconsistent_rounds() -> None:
    players = (
        Player(P1, 1, confirmed_player("Alice")),
        Player(P2, 2, confirmed_player("Bob")),
    )

    with pytest.raises(InvalidValueError, match="consecutively"):
        Division(DIV_A, "Open", players, rounds=(Round(2),))
    with pytest.raises(InvalidValueError, match="outside the division"):
        Division(DIV_A, "Open", players, rounds=(Round(1, participants=(P3,)),))

    two_rounds = (
        Round(1, participants=()),
        Round(2, participants=()),
    )
    with pytest.raises(InvalidValueError, match="planned_rounds"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=1,
            divisions=(Division(DIV_A, "Open", players, rounds=two_rounds),),
        )

    withdrawn = (Player(P1, 1, confirmed_player("Alice"), PlayerStatus.WITHDRAWN),)
    draft = Round(1, boards=(Board(1, (P1, P2)),))
    with pytest.raises(PlayerNotActiveError):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=3,
            divisions=(
                Division(
                    DIV_A,
                    "Open",
                    (withdrawn[0], Player(P2, 2, confirmed_player("Bob"))),
                    rounds=(draft,),
                ),
            ),
        )

    unresolved = Round(1, boards=(Board(1, (P1, P2)),), participants=(P1, P2, P3))
    with pytest.raises(InvalidValueError, match="withdrawn player"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=3,
            divisions=(
                Division(
                    DIV_A,
                    "Open",
                    (
                        withdrawn[0],
                        Player(P2, 2, confirmed_player("Bob")),
                        Player(P3, 3, confirmed_player("Cara")),
                    ),
                    rounds=(unresolved,),
                ),
            ),
        )
