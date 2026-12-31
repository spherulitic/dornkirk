from uuid import UUID

import pytest

from dornkirk.application import (
    AmbiguousReferenceError,
    DivisionCandidate,
    InvalidOperationInputError,
    PlayerCandidate,
    ReferenceKind,
    ReferenceNotFoundError,
    ReferenceResolutionError,
    division_candidates,
    player_candidates,
    resolve_division,
    resolve_player,
)
from dornkirk.domain import (
    Division,
    DivisionId,
    Player,
    PlayerId,
    RulesetRef,
    Tournament,
    TournamentId,
)
from tests.support import confirmed_player


def _uuid(value: int) -> UUID:
    return UUID(int=value)


def _player_candidates(candidates: tuple[object, ...]) -> tuple[PlayerCandidate, ...]:
    result: list[PlayerCandidate] = []
    for candidate in candidates:
        assert isinstance(candidate, PlayerCandidate)
        result.append(candidate)
    return tuple(result)


def _snapshot() -> Tournament:
    open_division = Division(
        id=DivisionId(_uuid(1)),
        name="Open",
        players=(
            Player(PlayerId(_uuid(101)), 1, confirmed_player("Alice")),
            Player(PlayerId(_uuid(102)), 2, confirmed_player("Bob")),
        ),
    )
    intermediate = Division(
        id=DivisionId(_uuid(2)),
        name="Intermediate",
        players=(
            Player(PlayerId(_uuid(201)), 1, confirmed_player("Cara")),
            Player(PlayerId(_uuid(202)), 2, confirmed_player("Alice")),
        ),
    )
    return Tournament(
        id=TournamentId(_uuid(10)),
        name="Spring Open",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=3,
        divisions=(open_division, intermediate),
    )


def test_resolve_division_case_insensitive_and_not_found() -> None:
    tournament = _snapshot()
    open_division = tournament.divisions[0]

    assert resolve_division(tournament, "Open") is open_division
    assert resolve_division(tournament, "  open  ") is open_division
    assert resolve_division(tournament, "INTERMEDIATE") is tournament.divisions[1]

    for missing in ("Novice", "", "   "):
        with pytest.raises(ReferenceNotFoundError) as error:
            resolve_division(tournament, missing)
        assert isinstance(error.value, ReferenceResolutionError)
        assert error.value.kind is ReferenceKind.DIVISION
        assert error.value.query == missing
        assert str(missing) in str(error.value)


def test_resolve_division_reports_structured_ambiguous_candidates() -> None:
    candidates = (
        DivisionCandidate(DivisionId(_uuid(1)), "Open"),
        DivisionCandidate(DivisionId(_uuid(2)), "open"),
    )
    error = AmbiguousReferenceError(ReferenceKind.DIVISION, "open", candidates)
    assert isinstance(error, ReferenceResolutionError)
    assert error.kind is ReferenceKind.DIVISION
    assert error.query == "open"
    assert error.candidates == candidates
    assert str(candidates[0].division_id) in str(error)
    assert str(candidates[1].division_id) in str(error)


def test_resolve_player_by_unique_name_and_display_number() -> None:
    tournament = _snapshot()
    open_division, intermediate = tournament.divisions
    bob = open_division.players[1]
    cara = intermediate.players[0]

    assert resolve_player(tournament, name="Bob") is bob
    assert resolve_player(tournament, name="  bob  ") is bob
    assert resolve_player(tournament, display_number=1, division_id=intermediate.id) is cara
    assert resolve_player(tournament, display_number=2, division_name=" open ") is bob
    assert resolve_player(tournament, name="Cara", display_number=1) is cara
    assert (
        resolve_player(
            tournament,
            name="Alice",
            display_number=1,
            division_id=open_division.id,
        )
        is open_division.players[0]
    )
    assert (
        resolve_player(
            tournament,
            name="Alice",
            display_number=2,
            division_name="Intermediate",
        )
        is intermediate.players[1]
    )


def test_resolve_player_ambiguous_candidates_are_deterministic() -> None:
    tournament = _snapshot()
    open_division, intermediate = tournament.divisions

    with pytest.raises(AmbiguousReferenceError) as name_error:
        resolve_player(tournament, name="alice")
    assert name_error.value.kind is ReferenceKind.PLAYER
    player_candidates_ = _player_candidates(name_error.value.candidates)
    assert [candidate.player_id for candidate in player_candidates_] == [
        open_division.players[0].id,
        intermediate.players[1].id,
    ]
    first_candidate = player_candidates_[0]
    second_candidate = player_candidates_[1]
    assert first_candidate.name == "Alice"
    assert first_candidate.display_number == 1
    assert first_candidate.division_id == open_division.id
    assert first_candidate.division_name == "Open"
    assert second_candidate.display_number == 2
    assert second_candidate.division_id == intermediate.id
    assert second_candidate.division_name == "Intermediate"
    assert "'alice'" in name_error.value.query

    with pytest.raises(AmbiguousReferenceError) as number_error:
        resolve_player(tournament, display_number=2)
    number_candidates = _player_candidates(number_error.value.candidates)
    assert [candidate.player_id for candidate in number_candidates] == [
        open_division.players[1].id,
        intermediate.players[1].id,
    ]

    repeated_queries = []
    for _ in range(3):
        with pytest.raises(AmbiguousReferenceError) as repeated:
            resolve_player(tournament, display_number=2)
        repeated_queries.append(repeated.value.candidates)
    assert repeated_queries[0] == repeated_queries[1] == repeated_queries[2]


def test_resolve_player_scoping_disambiguates_and_checks_consistency() -> None:
    tournament = _snapshot()
    open_division, intermediate = tournament.divisions

    assert (
        resolve_player(tournament, name="Alice", division_name="open") is open_division.players[0]
    )
    assert (
        resolve_player(tournament, name="Alice", division_id=intermediate.id)
        is intermediate.players[1]
    )
    assert (
        resolve_player(tournament, display_number=1, division_name="Open")
        is open_division.players[0]
    )

    with pytest.raises(InvalidOperationInputError) as error:
        resolve_player(
            tournament,
            name="Alice",
            division_id=open_division.id,
            division_name="Intermediate",
        )
    assert error.value.operation == "resolve_player"
    assert error.value.field == "division_name"

    with pytest.raises(ReferenceNotFoundError) as missing_scope:
        resolve_player(tournament, name="Alice", division_id=DivisionId(_uuid(999)))
    assert missing_scope.value.kind is ReferenceKind.DIVISION
    assert missing_scope.value.query == str(DivisionId(_uuid(999)))

    with pytest.raises(ReferenceNotFoundError) as missing_name_scope:
        resolve_player(tournament, name="Alice", division_name="Novice")
    assert missing_name_scope.value.kind is ReferenceKind.DIVISION
    assert missing_name_scope.value.query == "Novice"


def test_resolve_player_not_found_and_invalid_selectors() -> None:
    tournament = _snapshot()
    open_division = tournament.divisions[0]

    with pytest.raises(ReferenceNotFoundError) as missing_name:
        resolve_player(tournament, name="Nobody")
    assert missing_name.value.kind is ReferenceKind.PLAYER
    assert "name='Nobody'" in missing_name.value.query

    with pytest.raises(ReferenceNotFoundError) as missing_number:
        resolve_player(tournament, display_number=99, division_id=open_division.id)
    assert missing_number.value.kind is ReferenceKind.PLAYER
    assert "display_number=99" in missing_number.value.query
    assert "division='Open'" in missing_number.value.query

    with pytest.raises(ReferenceNotFoundError):
        resolve_player(tournament, name="Alice", display_number=1, division_name="Intermediate")

    with pytest.raises(InvalidOperationInputError) as no_selector:
        resolve_player(tournament)
    assert no_selector.value.operation == "resolve_player"
    assert "at least one" in no_selector.value.message

    with pytest.raises(InvalidOperationInputError) as bool_number:
        resolve_player(tournament, display_number=True)
    assert bool_number.value.field == "display_number"

    with pytest.raises(InvalidOperationInputError) as bad_name:
        resolve_division(tournament, 123)  # type: ignore[arg-type]
    assert bad_name.value.field == "name"


def test_reference_helpers_are_side_effect_free_and_expose_candidates() -> None:
    tournament = _snapshot()
    before = tournament
    before_history_state = tournament.state_version

    resolve_division(tournament, "open")
    resolve_player(tournament, name="Bob")
    assert division_candidates(tournament) == (
        DivisionCandidate(tournament.divisions[0].id, "Open"),
        DivisionCandidate(tournament.divisions[1].id, "Intermediate"),
    )
    candidates = player_candidates(tournament)
    assert [candidate.display_number for candidate in candidates] == [1, 2, 1, 2]
    assert [candidate.name for candidate in candidates] == ["Alice", "Bob", "Cara", "Alice"]
    assert player_candidates(tournament, division_id=tournament.divisions[1].id) == (
        PlayerCandidate(
            tournament.divisions[1].players[0].id,
            "Cara",
            1,
            tournament.divisions[1].id,
            "Intermediate",
        ),
        PlayerCandidate(
            tournament.divisions[1].players[1].id,
            "Alice",
            2,
            tournament.divisions[1].id,
            "Intermediate",
        ),
    )
    assert tournament == before
    assert tournament.state_version == before_history_state
