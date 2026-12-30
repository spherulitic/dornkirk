from uuid import UUID

import pytest

from dornkirk.domain import (
    Division,
    DivisionId,
    DuplicateError,
    InvalidValueError,
    Player,
    PlayerDetails,
    PlayerId,
    RulesetRef,
    Tournament,
    TournamentId,
    TournamentNotReadyError,
    TournamentStatus,
)

TOURNAMENT_ID = TournamentId(UUID(int=1))
DIVISION_A = DivisionId(UUID(int=2))
DIVISION_B = DivisionId(UUID(int=3))
PLAYER_A = PlayerId(UUID(int=4))
PLAYER_B = PlayerId(UUID(int=5))
RULESET = RulesetRef("wespa", "2026.1")


def test_ids_render_as_their_underlying_uuid() -> None:
    assert str(DIVISION_A) == str(UUID(int=2))


def test_ruleset_ref_trims_identity_and_version() -> None:
    ruleset = RulesetRef("  wespa  ", "  2026.1  ")

    assert ruleset.identifier == "wespa"
    assert ruleset.version == "2026.1"


@pytest.mark.parametrize(("identifier", "version"), [("", "1"), ("   ", "1"), ("we", "")])
def test_ruleset_ref_rejects_blank_components(identifier: str, version: str) -> None:
    with pytest.raises(InvalidValueError):
        RulesetRef(identifier, version)


def test_player_details_trim_values_and_preserve_valid_optionals() -> None:
    details = PlayerDetails(" Alice ", " W123 ", 1800, " USA ")

    assert details == PlayerDetails("Alice", "W123", 1800, "USA")


def test_player_details_allow_clearing_optional_attributes() -> None:
    details = PlayerDetails("Alice")

    assert details.wespa_id is None
    assert details.rating is None
    assert details.country is None


@pytest.mark.parametrize("name", ["", "   "])
def test_player_details_reject_blank_name(name: str) -> None:
    with pytest.raises(InvalidValueError, match="name"):
        PlayerDetails(name)


def test_player_details_reject_blank_optional_text() -> None:
    with pytest.raises(InvalidValueError, match="wespa_id"):
        PlayerDetails("Alice", wespa_id="   ")
    with pytest.raises(InvalidValueError, match="country"):
        PlayerDetails("Alice", country="   ")


@pytest.mark.parametrize("rating", [-1, True])
def test_player_details_reject_invalid_rating(rating: int) -> None:
    with pytest.raises(InvalidValueError, match="rating"):
        PlayerDetails("Alice", rating=rating)


@pytest.mark.parametrize("display_number", [0, -1, True])
def test_player_rejects_non_positive_display_number(display_number: int) -> None:
    with pytest.raises(InvalidValueError, match="display_number"):
        Player(PLAYER_A, display_number, PlayerDetails("Alice"))


def test_division_trims_name_sorts_players_and_keeps_numbers_unique() -> None:
    players = (
        Player(PLAYER_B, 3, PlayerDetails("Bob")),
        Player(PLAYER_A, 1, PlayerDetails("Alice")),
    )

    division = Division(DIVISION_A, "  Open  ", players)

    assert division.name == "Open"
    assert [player.display_number for player in division.players] == [1, 3]


def test_division_rejects_duplicate_player_ids() -> None:
    players = (
        Player(PLAYER_A, 1, PlayerDetails("Alice")),
        Player(PLAYER_A, 2, PlayerDetails("Another Alice")),
    )

    with pytest.raises(DuplicateError, match="Player id"):
        Division(DIVISION_A, "Open", players)


def test_division_rejects_duplicate_display_numbers() -> None:
    players = (
        Player(PLAYER_A, 1, PlayerDetails("Alice")),
        Player(PLAYER_B, 1, PlayerDetails("Bob")),
    )

    with pytest.raises(DuplicateError, match="Display number"):
        Division(DIVISION_A, "Open", players)


def test_tournament_create_trims_name_and_starts_in_setup() -> None:
    tournament = Tournament.create(
        id=TOURNAMENT_ID,
        name="  Spring Open  ",
        ruleset=RULESET,
        planned_rounds=8,
    )

    assert tournament.name == "Spring Open"
    assert tournament.status is TournamentStatus.SETUP
    assert tournament.state_version == 1
    assert tournament.divisions == ()


@pytest.mark.parametrize("planned_rounds", [0, -2, True])
def test_tournament_rejects_invalid_planned_rounds(planned_rounds: int) -> None:
    with pytest.raises(InvalidValueError, match="planned_rounds"):
        Tournament.create(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=planned_rounds,
        )


def test_tournament_rejects_empty_name() -> None:
    with pytest.raises(InvalidValueError, match="tournament name"):
        Tournament.create(
            id=TOURNAMENT_ID,
            name="   ",
            ruleset=RULESET,
            planned_rounds=8,
        )


def test_tournament_rejects_non_positive_state_version() -> None:
    with pytest.raises(InvalidValueError, match="state_version"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=8,
            state_version=0,
        )


def test_tournament_rejects_duplicate_division_ids() -> None:
    first = Division(DIVISION_A, "Open")
    second = Division(DIVISION_A, "Intermediate")

    with pytest.raises(DuplicateError, match="Division id"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=8,
            divisions=(first, second),
        )


def test_tournament_rejects_duplicate_division_names_case_insensitively() -> None:
    first = Division(DIVISION_A, "Open")
    second = Division(DIVISION_B, "open")

    with pytest.raises(DuplicateError, match="Division name"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=8,
            divisions=(first, second),
        )


def test_tournament_rejects_player_id_shared_between_divisions() -> None:
    open_players = (Player(PLAYER_A, 1, PlayerDetails("Alice")),)
    intermediate_players = (Player(PLAYER_A, 1, PlayerDetails("Alice Again")),)

    with pytest.raises(DuplicateError, match="Player id"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=8,
            divisions=(
                Division(DIVISION_A, "Open", open_players),
                Division(DIVISION_B, "Intermediate", intermediate_players),
            ),
        )


def test_tournament_rejects_wespa_id_shared_between_divisions() -> None:
    open_players = (Player(PLAYER_A, 1, PlayerDetails("Alice", wespa_id="W1")),)
    intermediate_players = (Player(PLAYER_B, 1, PlayerDetails("Bob", wespa_id="W1")),)

    with pytest.raises(DuplicateError, match="WESPA id"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=8,
            divisions=(
                Division(DIVISION_A, "Open", open_players),
                Division(DIVISION_B, "Intermediate", intermediate_players),
            ),
        )


def test_non_setup_tournament_cannot_be_constructed_unready() -> None:
    with pytest.raises(TournamentNotReadyError, match="at least one division"):
        Tournament(
            id=TOURNAMENT_ID,
            name="Spring Open",
            ruleset=RULESET,
            planned_rounds=8,
            status=TournamentStatus.IN_PROGRESS,
        )
