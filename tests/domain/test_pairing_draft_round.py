"""Domain tests for attaching a generated pairing plan and provenance atomically."""

from uuid import UUID

import pytest

from dornkirk.domain import (
    Board,
    DivisionId,
    PairingProvenance,
    PlayerId,
    PlayerNotActiveError,
    Round,
    RoundNotFoundError,
    RoundStateError,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentNotInProgressError,
)
from tests.support import confirmed_player

RULESET = RulesetRef("wespa", "0.1")
TOURNAMENT_ID = TournamentId(UUID(int=1))
DIVISION_ID = DivisionId(UUID(int=2))
P1 = PlayerId(UUID(int=11))
P2 = PlayerId(UUID(int=12))
P3 = PlayerId(UUID(int=13))
PROVENANCE = PairingProvenance(
    ruleset=RULESET,
    strategy_identifier="manual",
    strategy_version="1",
    input_snapshot='{"round_number":1}',
)


def _setup_tournament() -> Tournament:
    tournament = Tournament.create(
        id=TOURNAMENT_ID,
        name="Domain Pairing",
        ruleset=RULESET,
        planned_rounds=2,
        default_bye_spread=70,
    )
    tournament = tournament.add_division(DIVISION_ID, "Open")
    for number, player_id in enumerate((P1, P2, P3), start=1):
        tournament = tournament.add_player(
            DIVISION_ID,
            player_id,
            number,
            confirmed_player(f"Player {number}"),
        )
    return tournament


def _started_draft() -> Tournament:
    return _setup_tournament().start().create_round(DIVISION_ID)


def test_set_paired_draft_round_attaches_plan_and_provenance_atomically() -> None:
    draft = _started_draft()
    boards = (Board(1, (P1, P2), first_player_id=P2),)
    outcomes = (StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 70),)

    paired = draft.set_paired_draft_round(DIVISION_ID, 1, boards, outcomes, PROVENANCE)

    assert paired.state_version == draft.state_version + 1
    round_ = paired.divisions[0].rounds[0]
    assert round_ == Round(
        number=1,
        boards=boards,
        standalone_outcomes=outcomes,
        participants=None,
        pairing_provenance=PROVENANCE,
    )
    assert round_.status.value == "draft"

    manual = paired.set_draft_round(DIVISION_ID, 1, boards, outcomes)
    assert manual.divisions[0].rounds[0].pairing_provenance is None


def test_set_paired_draft_round_refuses_wrong_lifecycle_round_and_inactive_players() -> None:
    setup = _setup_tournament()
    boards = (Board(1, (P1, P2), first_player_id=P1),)
    with pytest.raises(TournamentNotInProgressError):
        setup.set_paired_draft_round(DIVISION_ID, 1, boards, (), PROVENANCE)

    draft = _started_draft()
    with pytest.raises(RoundNotFoundError):
        draft.set_paired_draft_round(DIVISION_ID, 2, boards, (), PROVENANCE)

    started = draft.set_draft_round(
        DIVISION_ID,
        1,
        (Board(1, (P1, P2)),),
        (StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 70),),
    ).start_round(DIVISION_ID, 1)
    with pytest.raises(RoundStateError):
        started.set_paired_draft_round(DIVISION_ID, 1, boards, (), PROVENANCE)

    withdrawn = draft.withdraw_player(P2).create_round(DIVISION_ID)
    with pytest.raises(PlayerNotActiveError):
        withdrawn.set_paired_draft_round(
            DIVISION_ID,
            2,
            (Board(1, (P1, P2)),),
            (StandaloneOutcome(P3, StandaloneOutcomeKind.BYE, 70),),
            PROVENANCE,
        )
