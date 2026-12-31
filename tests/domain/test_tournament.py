from uuid import UUID

import pytest

from dornkirk.domain import (
    Division,
    DivisionId,
    DivisionNotEmptyError,
    DivisionNotFoundError,
    DuplicateError,
    InvalidTransitionError,
    InvalidValueError,
    Player,
    PlayerId,
    PlayerNotFoundError,
    PlayerStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentNotInSetupError,
    TournamentNotReadyError,
    TournamentStatus,
)
from tests.support import confirmed_player

TOURNAMENT_ID = TournamentId(UUID(int=1))
DIV_A = DivisionId(UUID(int=2))
DIV_B = DivisionId(UUID(int=3))
DIV_C = DivisionId(UUID(int=4))
P1 = PlayerId(UUID(int=11))
P2 = PlayerId(UUID(int=12))
P3 = PlayerId(UUID(int=13))
P4 = PlayerId(UUID(int=14))
P5 = PlayerId(UUID(int=15))
RULESET = RulesetRef("wespa", "2026.1")


def _new_tournament() -> Tournament:
    return Tournament.create(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=8,
    )


def _setup_tournament() -> Tournament:
    tournament = _new_tournament()
    tournament = tournament.add_division(DIV_A, "Open")
    tournament = tournament.add_division(DIV_B, "Intermediate")
    tournament = tournament.add_player(DIV_A, P1, 1, confirmed_player("Alice", "W1", 1800, "USA"))
    tournament = tournament.add_player(DIV_A, P2, 3, confirmed_player("Bob", "W2", 1700))
    tournament = tournament.add_player(DIV_B, P3, 1, confirmed_player("Cara"))
    return tournament


def _division(tournament: Tournament, division_id: DivisionId) -> Division:
    for division in tournament.divisions:
        if division.id == division_id:
            return division
    raise AssertionError(f"Division {division_id} was not found in test tournament.")


def _player(tournament: Tournament, player_id: PlayerId) -> Player:
    for division in tournament.divisions:
        for player in division.players:
            if player.id == player_id:
                return player
    raise AssertionError(f"Player {player_id} was not found in test tournament.")


def _numbers(tournament: Tournament, division_id: DivisionId) -> list[int]:
    return [player.display_number for player in _division(tournament, division_id).players]


def _complete_all_rounds(tournament: Tournament) -> Tournament:
    for division_id in (division.id for division in tournament.divisions):
        for round_number in range(1, tournament.planned_rounds + 1):
            division = _division(tournament, division_id)
            outcomes = tuple(
                StandaloneOutcome(player.id, StandaloneOutcomeKind.BYE, 100)
                for player in division.players
                if player.status is PlayerStatus.ACTIVE
            )
            tournament = tournament.create_round(division_id)
            tournament = tournament.set_draft_round(division_id, round_number, (), outcomes)
            tournament = tournament.start_round(division_id, round_number)
    return tournament


def _assert_setup_only_operations_refused(tournament: Tournament) -> None:
    with pytest.raises(TournamentNotInSetupError):
        tournament.reconfigure(name="Changed")
    with pytest.raises(TournamentNotInSetupError):
        tournament.add_division(DIV_C, "Novice")
    with pytest.raises(TournamentNotInSetupError):
        tournament.rename_division(DIV_A, "Premier")
    with pytest.raises(TournamentNotInSetupError):
        tournament.remove_division(DIV_A)
    with pytest.raises(TournamentNotInSetupError):
        tournament.reorder_divisions((DIV_B, DIV_A))
    with pytest.raises(TournamentNotInSetupError):
        tournament.add_player(DIV_A, P4, 5, confirmed_player("Dana"))
    with pytest.raises(TournamentNotInSetupError):
        tournament.update_player(P1, confirmed_player("Alice Smith"))
    with pytest.raises(TournamentNotInSetupError):
        tournament.move_player(P3, DIV_A, 5)
    with pytest.raises(TournamentNotInSetupError):
        tournament.renumber_player(P1, 9)
    with pytest.raises(TournamentNotInSetupError):
        tournament.remove_player(P1)


def test_setup_tournament_has_expected_roster_and_version() -> None:
    tournament = _setup_tournament()

    assert tournament.status is TournamentStatus.SETUP
    assert tournament.state_version == 6
    assert [division.id for division in tournament.divisions] == [DIV_A, DIV_B]
    assert _numbers(tournament, DIV_A) == [1, 3]
    assert _numbers(tournament, DIV_B) == [1]
    assert _player(tournament, P1).details == confirmed_player("Alice", "W1", 1800, "USA")


def test_start_requires_at_least_one_division() -> None:
    tournament = _new_tournament()

    with pytest.raises(TournamentNotReadyError) as exc_info:
        tournament.start()

    assert exc_info.value.reasons == ("at least one division is required",)
    assert tournament.status is TournamentStatus.SETUP
    assert tournament.state_version == 1


def test_start_requires_players_in_every_division() -> None:
    tournament = _new_tournament()
    tournament = tournament.add_division(DIV_A, "Open")
    tournament = tournament.add_division(DIV_B, "Intermediate")

    with pytest.raises(TournamentNotReadyError) as exc_info:
        tournament.start()

    assert exc_info.value.reasons == (
        "division 'Open' has no players",
        "division 'Intermediate' has no players",
    )
    assert tournament.status is TournamentStatus.SETUP
    assert tournament.state_version == 3


def test_ready_tournament_starts_and_preserves_its_roster() -> None:
    tournament = _setup_tournament()

    started = tournament.start()

    assert started.status is TournamentStatus.IN_PROGRESS
    assert started.state_version == tournament.state_version + 1
    assert started.divisions == tournament.divisions
    assert tournament.status is TournamentStatus.SETUP
    assert tournament.state_version == 6


def test_lifecycle_rejects_every_other_transition() -> None:
    tournament = _setup_tournament()

    with pytest.raises(InvalidTransitionError, match="Cannot complete"):
        tournament.complete()

    started = tournament.start()
    with pytest.raises(InvalidTransitionError, match="Cannot start"):
        started.start()

    ready = _complete_all_rounds(started)
    completed = ready.complete()
    assert completed.status is TournamentStatus.COMPLETED
    assert completed.state_version == ready.state_version + 1
    with pytest.raises(InvalidTransitionError, match="Cannot start"):
        completed.start()
    with pytest.raises(InvalidTransitionError, match="Cannot complete"):
        completed.complete()


def test_setup_operations_are_refused_while_in_progress() -> None:
    _assert_setup_only_operations_refused(_setup_tournament().start())


def test_setup_operations_are_refused_after_completion() -> None:
    completed = _complete_all_rounds(_setup_tournament().start()).complete()
    _assert_setup_only_operations_refused(completed)


def test_reconfigure_updates_editable_fields_and_increments_version() -> None:
    tournament = _setup_tournament()
    new_ruleset = RulesetRef("wespa", "2027.1")

    updated = tournament.reconfigure(
        name="Autumn Open",
        ruleset=new_ruleset,
        planned_rounds=10,
    )

    assert updated.name == "Autumn Open"
    assert updated.ruleset == new_ruleset
    assert updated.planned_rounds == 10
    assert updated.id == tournament.id
    assert updated.status is TournamentStatus.SETUP
    assert updated.divisions == tournament.divisions
    assert updated.state_version == tournament.state_version + 1
    assert tournament.name == "Spring Open"


def test_reconfigure_requires_at_least_one_field() -> None:
    tournament = _setup_tournament()

    with pytest.raises(InvalidValueError, match="at least one configuration value"):
        tournament.reconfigure()

    assert tournament.state_version == 6


def test_reconfigure_rejects_invalid_values_without_changing_state() -> None:
    tournament = _setup_tournament()

    with pytest.raises(InvalidValueError, match="tournament name"):
        tournament.reconfigure(name="   ")
    with pytest.raises(InvalidValueError, match="planned_rounds"):
        tournament.reconfigure(planned_rounds=0)

    assert tournament.name == "Spring Open"
    assert tournament.planned_rounds == 8
    assert tournament.state_version == 6


def test_add_division_appends_to_display_order() -> None:
    tournament = _new_tournament()

    first = tournament.add_division(DIV_A, "Open")
    second = first.add_division(DIV_B, "Intermediate")

    assert [division.id for division in second.divisions] == [DIV_A, DIV_B]
    assert second.state_version == 3


def test_add_division_rejects_duplicate_id_or_name() -> None:
    tournament = _setup_tournament()

    with pytest.raises(DuplicateError, match="Division id"):
        tournament.add_division(DIV_A, "Novice")
    with pytest.raises(DuplicateError, match="Division name"):
        tournament.add_division(DIV_C, " open ")

    assert tournament.state_version == 6
    assert len(tournament.divisions) == 2


def test_rename_division_keeps_identity_order_and_players() -> None:
    tournament = _setup_tournament()

    renamed = tournament.rename_division(DIV_A, "  Premier  ")

    assert _division(renamed, DIV_A).name == "Premier"
    assert _division(renamed, DIV_A).players == _division(tournament, DIV_A).players
    assert [division.id for division in renamed.divisions] == [DIV_A, DIV_B]
    assert renamed.state_version == tournament.state_version + 1
    assert _division(tournament, DIV_A).name == "Open"

    with pytest.raises(DuplicateError, match="Division name"):
        tournament.rename_division(DIV_A, " intermediate ")
    with pytest.raises(DivisionNotFoundError):
        tournament.rename_division(DIV_C, "Novice")


def test_reorder_divisions_validates_exact_permutation() -> None:
    tournament = _setup_tournament()

    reordered = tournament.reorder_divisions((DIV_B, DIV_A))

    assert [division.id for division in reordered.divisions] == [DIV_B, DIV_A]
    assert reordered.divisions[0] == tournament.divisions[1]
    assert reordered.divisions[1] == tournament.divisions[0]
    assert reordered.state_version == tournament.state_version + 1

    invalid_orders: tuple[tuple[DivisionId, ...], ...] = (
        (DIV_A,),
        (DIV_A, DIV_A),
        (DIV_A, DIV_C),
        (DIV_A, DIV_B, DIV_C),
    )
    for order in invalid_orders:
        with pytest.raises(InvalidValueError, match="every division exactly once"):
            tournament.reorder_divisions(order)

    assert [division.id for division in tournament.divisions] == [DIV_A, DIV_B]
    assert tournament.state_version == 6


def test_remove_division_requires_an_empty_known_division() -> None:
    tournament = _setup_tournament()

    with pytest.raises(DivisionNotEmptyError):
        tournament.remove_division(DIV_A)

    with_empty = tournament.add_division(DIV_C, "Novice")
    removed = with_empty.remove_division(DIV_C)

    assert [division.id for division in removed.divisions] == [DIV_A, DIV_B]
    assert removed.state_version == with_empty.state_version + 1
    assert with_empty.divisions[-1].id == DIV_C

    with pytest.raises(DivisionNotFoundError):
        tournament.remove_division(DIV_C)


def test_add_player_sorts_roster_and_accepts_matching_numbers_across_divisions() -> None:
    tournament = _new_tournament().add_division(DIV_A, "Open")
    tournament = tournament.add_player(DIV_A, P2, 3, confirmed_player("Bob"))
    tournament = tournament.add_player(DIV_A, P1, 1, confirmed_player("Alice"))
    tournament = tournament.add_division(DIV_B, "Intermediate")
    added = tournament.add_player(DIV_B, P3, 1, confirmed_player("Cara"))

    assert _numbers(added, DIV_A) == [1, 3]
    assert _numbers(added, DIV_B) == [1]
    assert added.state_version == tournament.state_version + 1


def test_add_player_rejects_duplicate_display_number_in_same_division() -> None:
    tournament = _setup_tournament()

    with pytest.raises(DuplicateError, match="Display number 1"):
        tournament.add_player(DIV_A, P4, 1, confirmed_player("Dana"))

    assert _numbers(tournament, DIV_A) == [1, 3]
    assert tournament.state_version == 6


def test_add_player_rejects_duplicate_internal_id_across_divisions() -> None:
    tournament = _setup_tournament()

    with pytest.raises(DuplicateError, match="Player id"):
        tournament.add_player(DIV_B, P1, 2, confirmed_player("Another Alice"))

    assert _numbers(tournament, DIV_B) == [1]
    assert tournament.state_version == 6


def test_add_player_rejects_duplicate_wespa_id_but_allows_missing_ids() -> None:
    tournament = _setup_tournament()

    with pytest.raises(DuplicateError, match="WESPA id 'W1'"):
        tournament.add_player(DIV_B, P4, 2, confirmed_player("Dana", wespa_id="W1"))

    with_new_players = tournament.add_player(DIV_B, P4, 2, confirmed_player("Dana")).add_player(
        DIV_B, P5, 3, confirmed_player("Eli")
    )
    assert _numbers(with_new_players, DIV_B) == [1, 2, 3]


def test_add_player_requires_a_known_division() -> None:
    tournament = _setup_tournament()

    with pytest.raises(DivisionNotFoundError):
        tournament.add_player(DIV_C, P4, 2, confirmed_player("Dana"))


def test_update_player_preserves_identity_number_and_roster_order() -> None:
    tournament = _setup_tournament()
    details = confirmed_player("Alice Smith", "W1", 1850, "CAN")

    updated = tournament.update_player(P1, details)

    player = _player(updated, P1)
    assert player.id == P1
    assert player.display_number == 1
    assert player.details == details
    assert _numbers(updated, DIV_A) == [1, 3]
    assert updated.state_version == tournament.state_version + 1
    assert _player(tournament, P1).details.name == "Alice"

    cleared = tournament.update_player(P1, confirmed_player("Alice"))
    assert _player(cleared, P1).details.wespa_id is None
    assert _player(cleared, P1).details.rating is None
    assert _player(cleared, P1).details.country is None


def test_update_player_rejects_duplicate_wespa_id_and_unknown_player() -> None:
    tournament = _setup_tournament()

    with pytest.raises(DuplicateError, match="WESPA id 'W2'"):
        tournament.update_player(P1, confirmed_player("Alice", wespa_id="W2"))
    with pytest.raises(PlayerNotFoundError):
        tournament.update_player(P4, confirmed_player("Unknown"))

    assert _player(tournament, P1).details.wespa_id == "W1"
    assert tournament.state_version == 6


def test_move_player_between_divisions_preserves_identity() -> None:
    tournament = _setup_tournament()
    original = _player(tournament, P1)

    moved = tournament.move_player(P1, DIV_B, 2)

    assert [player.id for player in _division(moved, DIV_A).players] == [P2]
    assert _numbers(moved, DIV_A) == [3]
    assert [player.id for player in _division(moved, DIV_B).players] == [P3, P1]
    assert _numbers(moved, DIV_B) == [1, 2]
    assert _player(moved, P1).id == P1
    assert _player(moved, P1).display_number == 2
    assert _player(moved, P1).details == original.details
    assert moved.state_version == tournament.state_version + 1
    assert _numbers(tournament, DIV_A) == [1, 3]


def test_move_player_rejects_occupied_number_and_missing_objects() -> None:
    tournament = _setup_tournament()

    with pytest.raises(DuplicateError, match="Display number 1"):
        tournament.move_player(P1, DIV_B, 1)
    with pytest.raises(DivisionNotFoundError):
        tournament.move_player(P1, DIV_C, 2)
    with pytest.raises(PlayerNotFoundError):
        tournament.move_player(P4, DIV_B, 2)

    assert [player.id for player in _division(tournament, DIV_A).players] == [P1, P2]
    assert _numbers(tournament, DIV_B) == [1]
    assert tournament.state_version == 6


def test_renumber_player_keeps_other_numbers_unchanged() -> None:
    tournament = _setup_tournament()

    renumbered = tournament.renumber_player(P2, 5)

    assert _numbers(renumbered, DIV_A) == [1, 5]
    assert [player.id for player in _division(renumbered, DIV_A).players] == [P1, P2]
    assert _player(renumbered, P2).display_number == 5
    assert renumbered.state_version == tournament.state_version + 1
    assert _numbers(tournament, DIV_A) == [1, 3]


def test_renumber_player_rejects_occupied_number_without_swapping() -> None:
    tournament = _setup_tournament()

    with pytest.raises(DuplicateError, match="Display number 1"):
        tournament.renumber_player(P2, 1)

    assert _player(tournament, P1).display_number == 1
    assert _player(tournament, P2).display_number == 3
    assert tournament.state_version == 6


def test_remove_player_leaves_gaps_and_frees_number_and_wespa_id_for_setup() -> None:
    tournament = _setup_tournament().add_player(
        DIV_A, P4, 5, confirmed_player("Dana", wespa_id="W9")
    )

    removed = tournament.remove_player(P1)

    assert _numbers(removed, DIV_A) == [3, 5]
    assert [player.id for player in _division(removed, DIV_A).players] == [P2, P4]
    assert removed.state_version == tournament.state_version + 1
    assert _numbers(tournament, DIV_A) == [1, 3, 5]

    reused = removed.add_player(DIV_A, P5, 1, confirmed_player("New Alice", wespa_id="W1"))
    assert _numbers(reused, DIV_A) == [1, 3, 5]
    assert _player(reused, P5).details.name == "New Alice"
    assert all(player.id != P1 for player in _division(reused, DIV_A).players)


def test_remove_player_rejects_unknown_player() -> None:
    tournament = _setup_tournament()

    with pytest.raises(PlayerNotFoundError):
        tournament.remove_player(P4)

    assert tournament.state_version == 6


def test_removing_last_player_blocks_start_but_remains_valid_during_setup() -> None:
    tournament = _new_tournament()
    tournament = tournament.add_division(DIV_A, "Open")
    tournament = tournament.add_player(DIV_A, P1, 1, confirmed_player("Alice"))

    empty = tournament.remove_player(P1)

    assert _division(empty, DIV_A).players == ()
    with pytest.raises(TournamentNotReadyError) as exc_info:
        empty.start()
    assert exc_info.value.reasons == ("division 'Open' has no players",)
    assert empty.status is TournamentStatus.SETUP


def test_successful_and_failed_transitions_leave_original_snapshots_untouched() -> None:
    tournament = _setup_tournament()
    snapshot = (
        tournament.name,
        tournament.status,
        tournament.state_version,
        tournament.divisions,
    )

    tournament.add_division(DIV_C, "Novice")
    with pytest.raises(DuplicateError):
        tournament.add_player(DIV_A, P4, 1, confirmed_player("Dana"))
    with pytest.raises(InvalidValueError):
        tournament.reconfigure(planned_rounds=0)

    assert (
        tournament.name,
        tournament.status,
        tournament.state_version,
        tournament.divisions,
    ) == snapshot
