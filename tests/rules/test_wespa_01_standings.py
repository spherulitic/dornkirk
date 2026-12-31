from decimal import Decimal
from uuid import UUID

import pytest

from dornkirk.domain import (
    Board,
    DivisionId,
    DivisionNotFoundError,
    DomainError,
    PlayerId,
    PlayerStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
)
from dornkirk.rules import (
    WESPA_0_1,
    DivisionStandings,
    RulesError,
    StandingsRow,
    UnsupportedRulesetError,
    Wespa01Profile,
    calculate_standings,
    get_profile,
    registered_rulesets,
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


def _started_tournament(
    count: int = 4,
    *,
    division_id: DivisionId = DIV_A,
    name: str = "Open",
    ruleset: RulesetRef = WESPA_0_1,
    planned_rounds: int = 6,
    bye_spread: int | None = None,
    forfeit_spread: int | None = None,
) -> Tournament:
    tournament = Tournament.create(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=ruleset,
        planned_rounds=planned_rounds,
    )
    if bye_spread is not None or forfeit_spread is not None:
        tournament = tournament.reconfigure(
            default_bye_spread=bye_spread,
            default_forfeit_spread=forfeit_spread,
        )
    tournament = tournament.add_division(division_id, name)
    for index in range(count):
        tournament = tournament.add_player(
            division_id,
            PLAYERS[index],
            index + 1,
            confirmed_player(f"Player {index + 1}"),
        )
    return tournament.start()


def _round_tournament(
    boards: tuple[Board, ...],
    *,
    count: int = 4,
    division_id: DivisionId = DIV_A,
) -> Tournament:
    tournament = _started_tournament(count, division_id=division_id)
    tournament = tournament.create_round(division_id)
    tournament = tournament.set_draft_round(division_id, 1, boards)
    return tournament.start_round(division_id, 1)


def _row(standings: DivisionStandings, player_id: PlayerId) -> StandingsRow:
    return next(row for row in standings.rows if row.player_id == player_id)


def test_game_wins_losses_and_decisive_spreads() -> None:
    tournament = _round_tournament(
        (
            Board(1, (P1, P2), first_player_id=P2),
            Board(2, (P3, P4)),
        )
    )
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 350)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 300, 450)

    standings = calculate_standings(tournament, DIV_A)

    assert standings.division_id == DIV_A
    assert standings.division_name == "Open"
    assert standings.ruleset == WESPA_0_1
    assert [row.player_id for row in standings.rows] == [P4, P1, P2, P3]

    fourth = _row(standings, P4)
    assert fourth == StandingsRow(
        rank=1,
        player_id=P4,
        display_number=4,
        player_name="Player 4",
        player_status=PlayerStatus.ACTIVE,
        wins=1,
        draws=0,
        losses=0,
        byes=0,
        forfeits=0,
        games_played=1,
        points_half_units=2,
        spread=150,
    )
    assert fourth.points == Decimal("1")

    first = _row(standings, P1)
    assert first.rank == 2
    assert first.wins == 1
    assert first.losses == 0
    assert first.games_played == 1
    assert first.points == Decimal("1")
    assert first.spread == 50

    second = _row(standings, P2)
    assert second.rank == 3
    assert second.wins == 0
    assert second.losses == 1
    assert second.games_played == 1
    assert second.points == Decimal("0")
    assert second.spread == -50

    third = _row(standings, P3)
    assert third.rank == 4
    assert third.losses == 1
    assert third.spread == -150


def test_draw_scores_half_point_with_zero_spread() -> None:
    tournament = _round_tournament((Board(1, (P1, P2)),), count=2)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 350, 350)

    standings = calculate_standings(tournament, DIV_A)

    assert [row.rank for row in standings.rows] == [1, 1]
    assert [row.player_id for row in standings.rows] == [P1, P2]
    for row in standings.rows:
        assert row.wins == 0
        assert row.draws == 1
        assert row.losses == 0
        assert row.games_played == 1
        assert row.points_half_units == 1
        assert row.points == Decimal("0.5")
        assert row.spread == 0


def test_negative_scores_are_compared_and_scored_normally() -> None:
    tournament = _round_tournament(
        (
            Board(1, (P1, P2)),
            Board(2, (P3, P4)),
        )
    )
    tournament = tournament.record_game_result(DIV_A, 1, 1, -50, -100)
    tournament = tournament.record_game_result(DIV_A, 1, 2, -300, -300)

    standings = calculate_standings(tournament, DIV_A)

    first = _row(standings, P1)
    assert first.rank == 1
    assert first.wins == 1
    assert first.losses == 0
    assert first.games_played == 1
    assert first.points == Decimal("1")
    assert first.spread == 50

    second = _row(standings, P2)
    assert second.losses == 1
    assert second.spread == -50

    for player_id in (P3, P4):
        row = _row(standings, player_id)
        assert row.draws == 1
        assert row.games_played == 1
        assert row.points == Decimal("0.5")
        assert row.spread == 0


def test_standalone_byes_and_forfeits_use_signed_spreads_and_are_not_games() -> None:
    tournament = _started_tournament(4)
    outcomes = (
        StandaloneOutcome(P1, StandaloneOutcomeKind.BYE, 125),
        StandaloneOutcome(P2, StandaloneOutcomeKind.BYE, -25),
        StandaloneOutcome(P3, StandaloneOutcomeKind.FORFEIT, -75),
        StandaloneOutcome(P4, StandaloneOutcomeKind.FORFEIT, 10),
    )
    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 1, (), outcomes)
    tournament = tournament.start_round(DIV_A, 1)

    standings = calculate_standings(tournament, DIV_A)

    assert [row.player_id for row in standings.rows] == [P1, P2, P4, P3]
    assert [row.rank for row in standings.rows] == [1, 2, 3, 4]

    first = _row(standings, P1)
    assert first.byes == 1
    assert first.forfeits == 0
    assert first.wins == 0
    assert first.draws == 0
    assert first.losses == 0
    assert first.games_played == 0
    assert first.points == Decimal("1")
    assert first.spread == 125

    second = _row(standings, P2)
    assert second.byes == 1
    assert second.games_played == 0
    assert second.points == Decimal("1")
    assert second.spread == -25

    third = _row(standings, P4)
    assert third.forfeits == 1
    assert third.byes == 0
    assert third.wins == 0
    assert third.draws == 0
    assert third.losses == 0
    assert third.games_played == 0
    assert third.points == Decimal("0")
    assert third.spread == 10

    fourth = _row(standings, P3)
    assert fourth.forfeits == 1
    assert fourth.games_played == 0
    assert fourth.points == Decimal("0")
    assert fourth.spread == -75


def test_board_bye_forfeit_pairs_use_defaults_and_per_outcome_overrides() -> None:
    tournament = _round_tournament(
        (
            Board(1, (P1, P2)),
            Board(2, (P3, P4)),
        )
    )
    tournament = tournament.record_no_show(DIV_A, 1, 1, P2)
    tournament = tournament.record_no_show(DIV_A, 1, 2, P3, bye_spread=-25, forfeit_spread=15)

    standings = calculate_standings(tournament, DIV_A)

    assert [row.player_id for row in standings.rows] == [P1, P4, P3, P2]
    assert [row.rank for row in standings.rows] == [1, 2, 3, 4]

    first = _row(standings, P1)
    assert first.byes == 1
    assert first.forfeits == 0
    assert first.games_played == 0
    assert first.points == Decimal("1")
    assert first.spread == 100

    fourth = _row(standings, P4)
    assert fourth.byes == 1
    assert fourth.games_played == 0
    assert fourth.points == Decimal("1")
    assert fourth.spread == -25

    third = _row(standings, P3)
    assert third.forfeits == 1
    assert third.games_played == 0
    assert third.points == Decimal("0")
    assert third.spread == 15

    second = _row(standings, P2)
    assert second.forfeits == 1
    assert second.games_played == 0
    assert second.points == Decimal("0")
    assert second.spread == -100


def test_board_bye_forfeit_pairs_use_configured_tournament_defaults() -> None:
    tournament = _started_tournament(2, bye_spread=60, forfeit_spread=-80)
    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 1, (Board(1, (P1, P2)),))
    tournament = tournament.start_round(DIV_A, 1)
    tournament = tournament.record_no_show(DIV_A, 1, 1, P1)

    standings = calculate_standings(tournament, DIV_A)

    row = _row(standings, P2)
    assert row.byes == 1
    assert row.points == Decimal("1")
    assert row.spread == 60
    assert row.games_played == 0

    forfeiting = _row(standings, P1)
    assert forfeiting.forfeits == 1
    assert forfeiting.points == Decimal("0")
    assert forfeiting.spread == -80
    assert forfeiting.games_played == 0


def test_draft_rounds_do_not_count_and_started_rounds_count_immediately() -> None:
    tournament = _started_tournament(5)
    outcomes = (StandaloneOutcome(P5, StandaloneOutcomeKind.BYE, 100),)
    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(
        DIV_A,
        1,
        (Board(1, (P1, P2)), Board(2, (P3, P4))),
        outcomes,
    )

    draft_standings = calculate_standings(tournament, DIV_A)
    assert [row.rank for row in draft_standings.rows] == [1, 1, 1, 1, 1]
    for row in draft_standings.rows:
        assert row.games_played == 0
        assert row.byes == 0
        assert row.points == Decimal("0")
        assert row.spread == 0

    tournament = tournament.start_round(DIV_A, 1)
    started_standings = calculate_standings(tournament, DIV_A)
    assert [row.player_id for row in started_standings.rows] == [P5, P1, P2, P3, P4]
    assert [row.rank for row in started_standings.rows] == [1, 2, 2, 2, 2]
    bye_row = _row(started_standings, P5)
    assert bye_row.byes == 1
    assert bye_row.points == Decimal("1")
    assert bye_row.spread == 100
    assert bye_row.games_played == 0
    assert _row(started_standings, P1).games_played == 0

    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 300)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 350, 350)
    completed_standings = calculate_standings(tournament, DIV_A)

    first = _row(completed_standings, P1)
    assert first.rank == 1
    assert first.wins == 1
    assert first.games_played == 1
    assert first.points == Decimal("1")
    assert first.spread == 100

    second = _row(completed_standings, P5)
    assert second.rank == 1
    assert second.byes == 1
    assert second.games_played == 0
    assert second.points == Decimal("1")
    assert second.spread == 100

    last = _row(completed_standings, P2)
    assert last.rank == 5
    assert last.losses == 1
    assert last.games_played == 1
    assert last.points == Decimal("0")
    assert last.spread == -100

    for player_id in (P3, P4):
        row = _row(completed_standings, player_id)
        assert row.rank == 3
        assert row.draws == 1
        assert row.games_played == 1
        assert row.points == Decimal("0.5")
        assert row.spread == 0


def test_withdrawn_players_with_recorded_outcomes_remain_in_standings() -> None:
    tournament = _round_tournament(
        (
            Board(1, (P1, P2)),
            Board(2, (P3, P4)),
        )
    )
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 300)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 400, 300)
    tournament = tournament.withdraw_player(P2)

    standings = calculate_standings(tournament, DIV_A)

    assert {row.player_id for row in standings.rows} == {P1, P2, P3, P4}
    withdrawn = _row(standings, P2)
    assert withdrawn.player_status is PlayerStatus.WITHDRAWN
    assert withdrawn.losses == 1
    assert withdrawn.games_played == 1
    assert withdrawn.points == Decimal("0")
    assert withdrawn.spread == -100


def test_players_with_no_outcomes_are_included_with_zero_records() -> None:
    tournament = _started_tournament(3)

    standings = calculate_standings(tournament, DIV_A)

    assert [row.player_id for row in standings.rows] == [P1, P2, P3]
    assert [row.rank for row in standings.rows] == [1, 1, 1]
    for row in standings.rows:
        assert row.wins == 0
        assert row.draws == 0
        assert row.losses == 0
        assert row.byes == 0
        assert row.forfeits == 0
        assert row.games_played == 0
        assert row.points_half_units == 0
        assert row.points == Decimal("0")
        assert row.spread == 0


def test_equal_records_share_rank_with_standard_competition_ranking() -> None:
    tournament = _started_tournament(4)
    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 1, (Board(1, (P1, P4)), Board(2, (P2, P3))))
    tournament = tournament.start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 300)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 400, 300)

    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 2, (Board(1, (P1, P2)), Board(2, (P3, P4))))
    tournament = tournament.start_round(DIV_A, 2)
    tournament = tournament.record_game_result(DIV_A, 2, 1, 400, 300)
    tournament = tournament.record_game_result(DIV_A, 2, 2, 400, 300)

    standings = calculate_standings(tournament, DIV_A)

    assert [row.player_id for row in standings.rows] == [P1, P2, P3, P4]
    assert [row.rank for row in standings.rows] == [1, 2, 2, 4]
    assert _row(standings, P1).points == Decimal("2")
    assert _row(standings, P1).spread == 200
    assert _row(standings, P2).points == Decimal("1")
    assert _row(standings, P2).spread == 0
    assert _row(standings, P3).points == Decimal("1")
    assert _row(standings, P3).spread == 0
    assert _row(standings, P4).points == Decimal("0")
    assert _row(standings, P4).spread == -200


def test_display_number_orders_tied_rows_without_breaking_their_rank() -> None:
    tournament = Tournament.create(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=WESPA_0_1,
        planned_rounds=3,
    ).add_division(DIV_A, "Open")
    tournament = tournament.add_player(DIV_A, P1, 3, confirmed_player("Alice"))
    tournament = tournament.add_player(DIV_A, P2, 1, confirmed_player("Zoe"))
    tournament = tournament.add_player(DIV_A, P3, 2, confirmed_player("Bob"))
    tournament = tournament.start()

    standings = calculate_standings(tournament, DIV_A)

    assert [row.player_id for row in standings.rows] == [P2, P3, P1]
    assert [row.display_number for row in standings.rows] == [1, 2, 3]
    assert [row.player_name for row in standings.rows] == ["Zoe", "Bob", "Alice"]
    assert [row.rank for row in standings.rows] == [1, 1, 1]


def test_multiple_divisions_have_independent_standings() -> None:
    tournament = Tournament.create(
        id=TOURNAMENT_ID,
        name="Spring Open",
        ruleset=WESPA_0_1,
        planned_rounds=3,
    )
    tournament = tournament.add_division(DIV_A, "Open")
    tournament = tournament.add_division(DIV_B, "Intermediate")
    for division_id, name, players in (
        (DIV_A, "Division A", (P1, P2)),
        (DIV_B, "Division B", (P3, P4)),
    ):
        for number, player_id in enumerate(players, start=1):
            tournament = tournament.add_player(
                division_id, player_id, number, confirmed_player(f"{name} {number}")
            )
    tournament = tournament.start()

    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 1, (Board(1, (P1, P2)),))
    tournament = tournament.start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 300)

    tournament = tournament.create_round(DIV_B)
    tournament = tournament.set_draft_round(DIV_B, 1, (Board(1, (P3, P4)),))
    tournament = tournament.start_round(DIV_B, 1)
    tournament = tournament.record_game_result(DIV_B, 1, 1, 300, 300)

    standings_a = calculate_standings(tournament, DIV_A)
    standings_b = calculate_standings(tournament, DIV_B)

    assert standings_a.division_id == DIV_A
    assert standings_a.division_name == "Open"
    assert standings_a.ruleset == WESPA_0_1
    assert [row.player_id for row in standings_a.rows] == [P1, P2]
    assert [row.rank for row in standings_a.rows] == [1, 2]
    assert _row(standings_a, P1).points == Decimal("1")
    assert _row(standings_a, P2).points == Decimal("0")

    assert standings_b.division_id == DIV_B
    assert standings_b.division_name == "Intermediate"
    assert standings_b.ruleset == WESPA_0_1
    assert [row.player_id for row in standings_b.rows] == [P3, P4]
    assert [row.rank for row in standings_b.rows] == [1, 1]
    assert _row(standings_b, P3).points == Decimal("0.5")
    assert _row(standings_b, P4).points == Decimal("0.5")
    assert _row(standings_b, P3).spread == 0


def test_half_point_values_display_as_exact_decimals() -> None:
    tournament = _started_tournament(4)
    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 1, (Board(1, (P1, P2)), Board(2, (P3, P4))))
    tournament = tournament.start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 350)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 350, 350)

    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 2, (Board(1, (P1, P3)), Board(2, (P2, P4))))
    tournament = tournament.start_round(DIV_A, 2)
    tournament = tournament.record_game_result(DIV_A, 2, 1, 350, 350)
    tournament = tournament.record_game_result(DIV_A, 2, 2, 400, 300)

    standings = calculate_standings(tournament, DIV_A)

    assert _row(standings, P1).points_half_units == 3
    assert _row(standings, P1).points == Decimal("1.5")
    assert _row(standings, P2).points_half_units == 2
    assert _row(standings, P2).points == Decimal("1")
    assert _row(standings, P3).points_half_units == 2
    assert _row(standings, P3).points == Decimal("1")
    assert _row(standings, P4).points_half_units == 1
    assert _row(standings, P4).points == Decimal("0.5")
    for row in standings.rows:
        assert isinstance(row.points, Decimal)


def test_registered_profile_and_unknown_ruleset_error() -> None:
    profile = get_profile(RulesetRef("wespa", "0.1"))

    assert isinstance(profile, Wespa01Profile)
    assert profile.ruleset == WESPA_0_1
    assert registered_rulesets() == (WESPA_0_1,)

    unknown = RulesetRef("wespa", "9.9")
    with pytest.raises(UnsupportedRulesetError) as exc_info:
        get_profile(unknown)
    assert exc_info.value.ruleset == unknown
    assert isinstance(exc_info.value, RulesError)
    assert not isinstance(exc_info.value, DomainError)

    tournament = _started_tournament(2, ruleset=unknown)
    with pytest.raises(UnsupportedRulesetError, match=r"wespa 9\.9"):
        calculate_standings(tournament, DIV_A)


def test_unknown_division_raises_domain_not_found_error() -> None:
    tournament = _started_tournament(2)

    with pytest.raises(DivisionNotFoundError):
        calculate_standings(tournament, DIV_B)


def test_calculate_standings_can_project_through_an_explicit_round() -> None:
    tournament = _started_tournament(4)
    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 1, (Board(1, (P1, P2)), Board(2, (P3, P4))))
    tournament = tournament.start_round(DIV_A, 1)
    tournament = tournament.record_game_result(DIV_A, 1, 1, 400, 300)
    tournament = tournament.record_game_result(DIV_A, 1, 2, 400, 300)

    tournament = tournament.create_round(DIV_A)
    tournament = tournament.set_draft_round(DIV_A, 2, (Board(1, (P1, P3)), Board(2, (P2, P4))))
    tournament = tournament.start_round(DIV_A, 2)
    tournament = tournament.record_game_result(DIV_A, 2, 1, 350, 450)
    tournament = tournament.record_game_result(DIV_A, 2, 2, 350, 450)

    current = calculate_standings(tournament, DIV_A)
    through_one = calculate_standings(tournament, DIV_A, through_round=1)

    assert _row(current, P1).points_half_units == 2
    assert _row(current, P3).points_half_units == 4
    assert _row(through_one, P1).points_half_units == 2
    assert _row(through_one, P1).spread == 100
    assert _row(through_one, P2).points_half_units == 0
    assert _row(through_one, P2).spread == -100
    assert _row(through_one, P3).points_half_units == 2
    assert _row(through_one, P3).spread == 100
    assert _row(through_one, P4).points_half_units == 0
    assert _row(through_one, P4).spread == -100
