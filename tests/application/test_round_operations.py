from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from dornkirk.application import (
    Actor,
    AuditValue,
    ChangeSource,
    InMemoryTournamentRepository,
    RequestContext,
    TournamentService,
)
from dornkirk.domain import (
    Board,
    Division,
    DivisionId,
    DivisionNotFoundError,
    InvalidTransitionError,
    InvalidValueError,
    Player,
    PlayerId,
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
    TournamentNotCompletableError,
    TournamentNotInProgressError,
    TournamentNotInSetupError,
    TournamentStatus,
)
from dornkirk.rules import DivisionStandings, StandingsRow, calculate_standings
from tests.support import confirmed_player

NOW = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
ASSISTANT = RequestContext(Actor("assistant", "Dornkirk Assistant"), ChangeSource.ASSISTANT)
RULESET = RulesetRef("wespa", "0.1")


class FixedClock:
    def now(self) -> datetime:
        return NOW


class SequentialIdGenerator:
    def __init__(self) -> None:
        self._tournament_value = 1000
        self._division_value = 2000
        self._player_value = 3000

    def new_tournament_id(self) -> TournamentId:
        self._tournament_value += 1
        return TournamentId(UUID(int=self._tournament_value))

    def new_division_id(self) -> DivisionId:
        self._division_value += 1
        return DivisionId(UUID(int=self._division_value))

    def new_player_id(self) -> PlayerId:
        self._player_value += 1
        return PlayerId(UUID(int=self._player_value))


def _new_service() -> tuple[TournamentService, InMemoryTournamentRepository]:
    repository = InMemoryTournamentRepository()
    service = TournamentService(
        repository,
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )
    return service, repository


def _division_named(tournament: Tournament, name: str) -> Division:
    for division in tournament.divisions:
        if division.name == name:
            return division
    raise AssertionError(f"Division {name!r} was not found in test tournament.")


def _player_named(tournament: Tournament, name: str) -> Player:
    for division in tournament.divisions:
        for player in division.players:
            if player.details.name == name:
                return player
    raise AssertionError(f"Player {name!r} was not found in test tournament.")


def _standing_row(standings: DivisionStandings, player_id: PlayerId) -> StandingsRow:
    return next(row for row in standings.rows if row.player_id == player_id)


def _mutate(
    service: TournamentService,
    operation: str,
    action: Callable[[], Tournament],
) -> tuple[Tournament, dict[str, AuditValue]]:
    before = service.get_tournament()
    previous_history = service.audit_history()
    after = action()
    assert after.state_version == before.state_version + 1
    history = service.audit_history()
    assert len(history) == len(previous_history) + 1
    assert history[:-1] == previous_history
    entry = history[-1]
    assert entry.version == after.state_version
    assert entry.operation == operation
    return after, entry.details_dict()


def _populated_started(
    service: TournamentService,
    *,
    planned_rounds: int = 2,
    division_name: str = "Open",
    players: tuple[str, ...] = ("Alice", "Bob", "Cara", "Dan"),
    default_bye_spread: int = 100,
    default_forfeit_spread: int = -100,
) -> tuple[Tournament, DivisionId]:
    tournament = service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
        default_bye_spread=default_bye_spread,
        default_forfeit_spread=default_forfeit_spread,
        context=HUMAN,
    )
    tournament = service.add_division(division_name, context=HUMAN)
    division_id = tournament.divisions[0].id
    for name in players:
        tournament = service.add_player(
            division_id,
            confirmed_player(name),
            context=HUMAN,
        )
    return service.start_tournament(context=HUMAN), division_id


def test_default_spreads_are_configured_at_creation_and_locked_after_start() -> None:
    service, _ = _new_service()

    tournament = service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=2,
        default_bye_spread=60,
        default_forfeit_spread=-80,
        context=HUMAN,
    )
    assert tournament.default_bye_spread == 60
    assert tournament.default_forfeit_spread == -80
    assert service.audit_history()[0].details_dict() == {
        "name": "Spring Open",
        "ruleset_identifier": "wespa",
        "ruleset_version": "0.1",
        "planned_rounds": 2,
        "default_bye_spread": 60,
        "default_forfeit_spread": -80,
    }

    reconfigured, details = _mutate(
        service,
        "tournament.reconfigure",
        lambda: service.reconfigure_tournament(default_bye_spread=75, context=ASSISTANT),
    )
    assert reconfigured.default_bye_spread == 75
    assert reconfigured.default_forfeit_spread == -80
    assert details == {"default_bye_spread": 75}

    reconfigured, details = _mutate(
        service,
        "tournament.reconfigure",
        lambda: service.reconfigure_tournament(default_forfeit_spread=-50, context=HUMAN),
    )
    assert reconfigured.default_bye_spread == 75
    assert reconfigured.default_forfeit_spread == -50
    assert details == {"default_forfeit_spread": -50}

    reconfigured = service.add_division("Open", context=HUMAN)
    open_id = reconfigured.divisions[0].id
    service.add_player(open_id, confirmed_player("Alice"), context=HUMAN)
    service.add_player(open_id, confirmed_player("Bob"), context=HUMAN)
    started = service.start_tournament(context=HUMAN)

    frozen = service.get_tournament()
    frozen_history = service.audit_history()
    with pytest.raises(TournamentNotInSetupError):
        service.reconfigure_tournament(default_bye_spread=10, context=HUMAN)
    assert service.get_tournament() == frozen
    assert service.audit_history() == frozen_history

    alice = _player_named(started, "Alice")
    bob = _player_named(started, "Bob")
    created, _ = _mutate(
        service, "round.create", lambda: service.create_round(open_id, context=HUMAN)
    )
    planned, _ = _mutate(
        service,
        "round.standalone.add",
        lambda: service.add_draft_standalone_outcome(
            open_id, 1, alice.id, StandaloneOutcomeKind.BYE, context=HUMAN
        ),
    )
    planned, _ = _mutate(
        service,
        "round.standalone.add",
        lambda: service.add_draft_standalone_outcome(
            open_id, 1, bob.id, StandaloneOutcomeKind.FORFEIT, context=HUMAN
        ),
    )
    round_ = service.get_round(open_id, 1)
    assert round_.standalone_outcomes == (
        StandaloneOutcome(alice.id, StandaloneOutcomeKind.BYE, 75),
        StandaloneOutcome(bob.id, StandaloneOutcomeKind.FORFEIT, -50),
    )
    assert created.state_version < planned.state_version


def test_granular_draft_planning_and_whole_plan_replacement_are_audited() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(
        service,
        planned_rounds=2,
        players=("P1", "P2", "P3", "P4", "P5", "P6"),
    )
    p1 = _player_named(tournament, "P1").id
    p2 = _player_named(tournament, "P2").id
    p3 = _player_named(tournament, "P3").id
    p4 = _player_named(tournament, "P4").id
    p5 = _player_named(tournament, "P5").id
    p6 = _player_named(tournament, "P6").id

    _, details = _mutate(
        service,
        "round.create",
        lambda: service.create_round(division_id, context=HUMAN),
    )
    assert details == {
        "division_id": str(division_id),
        "round_number": 1,
        "before_status": None,
        "after_status": "draft",
        "before_participants": None,
        "after_participants": None,
        "before_boards": (),
        "after_boards": (),
        "before_standalone_outcomes": (),
        "after_standalone_outcomes": (),
    }

    added, details = _mutate(
        service,
        "round.board.add",
        lambda: service.add_draft_board(
            division_id,
            1,
            1,
            p1,
            p2,
            first_player_id=p1,
            context=HUMAN,
        ),
    )
    assert details["board_number"] == 1
    assert details["player_1_id"] == str(p1)
    assert details["player_2_id"] == str(p2)
    assert details["first_player_id"] == str(p1)
    assert details["before_boards"] == ()
    assert details["after_boards"] == (f"board=1;players={p1},{p2};first={p1};outcome=none",)

    added, _ = _mutate(
        service,
        "round.board.add",
        lambda: service.add_draft_board(division_id, 1, 2, p3, p4, context=ASSISTANT),
    )
    oriented, details = _mutate(
        service,
        "round.board.set_first_player",
        lambda: service.set_draft_board_first_player(division_id, 1, 2, p4, context=HUMAN),
    )
    assert details["before_first_player_id"] is None
    assert details["after_first_player_id"] == str(p4)
    assert details["players"] == (str(p3), str(p4))

    cleared, details = _mutate(
        service,
        "round.board.set_first_player",
        lambda: service.set_draft_board_first_player(division_id, 1, 2, None, context=HUMAN),
    )
    assert details["before_first_player_id"] == str(p4)
    assert details["after_first_player_id"] is None

    renumbered, details = _mutate(
        service,
        "round.board.set_number",
        lambda: service.set_draft_board_number(division_id, 1, 2, 4, context=HUMAN),
    )
    assert details["before_board_number"] == 2
    assert details["after_board_number"] == 4
    assert details["after_boards"] == (
        f"board=1;players={p1},{p2};first={p1};outcome=none",
        f"board=4;players={p3},{p4};first=none;outcome=none",
    )

    players_replaced, details = _mutate(
        service,
        "round.board.set_players",
        lambda: service.set_draft_board_players(division_id, 1, 1, p1, p5, context=HUMAN),
    )
    assert details["before_players"] == (str(p1), str(p2))
    assert details["after_players"] == (str(p1), str(p5))
    assert details["before_first_player_id"] == str(p1)
    assert details["after_first_player_id"] == str(p1)

    orientation_cleared, details = _mutate(
        service,
        "round.board.set_players",
        lambda: service.set_draft_board_players(division_id, 1, 1, p2, p6, context=HUMAN),
    )
    assert details["before_players"] == (str(p1), str(p5))
    assert details["after_players"] == (str(p2), str(p6))
    assert details["before_first_player_id"] == str(p1)
    assert details["after_first_player_id"] is None

    with_standalone, details = _mutate(
        service,
        "round.standalone.add",
        lambda: service.add_draft_standalone_outcome(
            division_id, 1, p5, StandaloneOutcomeKind.BYE, context=HUMAN
        ),
    )
    assert details["player_id"] == str(p5)
    assert details["kind"] == "bye"
    assert details["before_spread"] is None
    assert details["after_spread"] == 100
    assert details["after_standalone_outcomes"] == (f"player={p5};kind=bye;spread=100",)

    with_override, details = _mutate(
        service,
        "round.standalone.add",
        lambda: service.add_draft_standalone_outcome(
            division_id, 1, p1, StandaloneOutcomeKind.FORFEIT, spread=-25, context=HUMAN
        ),
    )
    assert details["before_spread"] is None
    assert details["after_spread"] == -25

    without_p5, details = _mutate(
        service,
        "round.standalone.remove",
        lambda: service.remove_draft_standalone_outcome(division_id, 1, p5, context=HUMAN),
    )
    assert details["player_id"] == str(p5)
    assert details["kind"] == "bye"
    assert details["before_spread"] == 100
    assert details["after_spread"] is None

    without_board, details = _mutate(
        service,
        "round.board.remove",
        lambda: service.remove_draft_board(division_id, 1, 4, context=HUMAN),
    )
    assert details["board_number"] == 4
    assert details["player_1_id"] == str(p3)
    assert details["player_2_id"] == str(p4)
    assert details["first_player_id"] is None
    assert details["after_boards"] == (f"board=1;players={p2},{p6};first=none;outcome=none",)

    before_replacement = service.get_tournament()
    replaced, details = _mutate(
        service,
        "round.draft.replace",
        lambda: service.set_draft_round(
            division_id,
            1,
            (
                Board(2, (p3, p4), first_player_id=p3),
                Board(1, (p1, p2)),
            ),
            (
                StandaloneOutcome(p5, StandaloneOutcomeKind.BYE, 125),
                StandaloneOutcome(p6, StandaloneOutcomeKind.FORFEIT, -50),
            ),
            context=HUMAN,
        ),
    )
    assert details["before_boards"] == (f"board=1;players={p2},{p6};first=none;outcome=none",)
    assert details["before_standalone_outcomes"] == (f"player={p1};kind=forfeit;spread=-25",)
    assert details["after_boards"] == (
        f"board=1;players={p1},{p2};first=none;outcome=none",
        f"board=2;players={p3},{p4};first={p3};outcome=none",
    )
    assert details["after_standalone_outcomes"] == (
        f"player={p5};kind=bye;spread=125",
        f"player={p6};kind=forfeit;spread=-50",
    )
    assert replaced.state_version == before_replacement.state_version + 1

    assert (
        added.state_version
        < oriented.state_version
        < cleared.state_version
        < renumbered.state_version
        < players_replaced.state_version
        < orientation_cleared.state_version
        < with_standalone.state_version
        < with_override.state_version
        < without_p5.state_version
        < without_board.state_version
        < replaced.state_version
    )
    assert len(service.audit_history()) == replaced.state_version

    started, _ = _mutate(
        service,
        "round.start",
        lambda: service.start_round(division_id, 1, context=HUMAN),
    )
    snapshot = service.get_tournament()
    history = service.audit_history()
    granular_attempts: tuple[Callable[[], Tournament], ...] = (
        lambda: service.add_draft_board(division_id, 1, 3, p1, p2, context=HUMAN),
        lambda: service.remove_draft_board(division_id, 1, 1, context=HUMAN),
        lambda: service.set_draft_board_players(division_id, 1, 1, p1, p2, context=HUMAN),
        lambda: service.set_draft_board_number(division_id, 1, 1, 9, context=HUMAN),
        lambda: service.set_draft_board_first_player(division_id, 1, 1, p1, context=HUMAN),
        lambda: service.add_draft_standalone_outcome(
            division_id, 1, p1, StandaloneOutcomeKind.BYE, context=HUMAN
        ),
        lambda: service.remove_draft_standalone_outcome(division_id, 1, p5, context=HUMAN),
        lambda: service.set_draft_round(division_id, 1, (), context=HUMAN),
    )
    for attempt in granular_attempts:
        with pytest.raises(RoundStateError):
            attempt()
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert started.status is TournamentStatus.IN_PROGRESS


def test_start_round_reports_coverage_errors_and_succeeds_after_planning() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.add_draft_board(division_id, 1, 1, p1, p2, context=HUMAN)
    before_failure = service.get_tournament()
    history_before_failure = service.audit_history()

    with pytest.raises(RoundNotReadyError) as exc_info:
        service.start_round(division_id, 1, context=HUMAN)
    assert exc_info.value.reasons == (
        f"active players without a board or bye/forfeit: #3 Cara ({p3}), #4 Dan ({p4})",
    )
    assert service.get_tournament() == before_failure
    assert service.audit_history() == history_before_failure

    service.add_draft_standalone_outcome(
        division_id, 1, p3, StandaloneOutcomeKind.BYE, context=HUMAN
    )
    prep = service.get_tournament()
    prep_history = service.audit_history()
    with pytest.raises(RoundStateError, match="draft"):
        service.correct_standalone_outcome_spread(division_id, 1, p3, 150, context=HUMAN)
    assert service.get_tournament() == prep
    assert service.audit_history() == prep_history

    service.add_draft_standalone_outcome(
        division_id, 1, p4, StandaloneOutcomeKind.FORFEIT, context=HUMAN
    )
    started, details = _mutate(
        service,
        "round.start",
        lambda: service.start_round(division_id, 1, context=ASSISTANT),
    )
    round_ = started.divisions[0].rounds[0]
    assert round_.status is RoundStatus.IN_PROGRESS
    assert round_.participants == tuple(sorted((p1, p2, p3, p4), key=str))
    assert details["before_status"] == "draft"
    assert details["after_status"] == "in_progress"
    assert details["before_participants"] is None
    assert details["after_participants"] == tuple(
        str(player_id) for player_id in sorted((p1, p2, p3, p4), key=str)
    )


def test_multi_division_round_lifecycle_results_corrections_and_standings() -> None:
    service, _ = _new_service()
    tournament = service.create_tournament(
        name="Two Division Open",
        ruleset=RULESET,
        planned_rounds=2,
        default_bye_spread=60,
        default_forfeit_spread=-80,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    tournament = service.add_division("Intermediate", context=HUMAN)
    open_id = _division_named(tournament, "Open").id
    intermediate_id = _division_named(tournament, "Intermediate").id
    for name in ("Alice", "Bob", "Cara", "Dan"):
        tournament = service.add_player(open_id, confirmed_player(name), context=HUMAN)
    for name in ("Eve", "Finn", "Gia"):
        tournament = service.add_player(intermediate_id, confirmed_player(name), context=HUMAN)
    started = service.start_tournament(context=HUMAN)
    alice = _player_named(started, "Alice").id
    bob = _player_named(started, "Bob").id
    cara = _player_named(started, "Cara").id
    dan = _player_named(started, "Dan").id
    eve = _player_named(started, "Eve").id
    finn = _player_named(started, "Finn").id
    gia = _player_named(started, "Gia").id

    # Round 1: wins, a draw, and negative scores across two divisions.
    service.create_round(open_id, context=HUMAN)
    service.set_draft_round(
        open_id,
        1,
        (
            Board(1, (alice, bob), first_player_id=alice),
            Board(2, (cara, dan)),
        ),
        context=HUMAN,
    )
    service.start_round(open_id, 1, context=HUMAN)
    after_game_one, details = _mutate(
        service,
        "result.game.record",
        lambda: service.record_game_result(open_id, 1, 1, 400, 350, context=HUMAN),
    )
    assert details["division_id"] == str(open_id)
    assert details["round_number"] == 1
    assert details["board_number"] == 1
    assert details["before_status"] == "in_progress"
    assert details["after_status"] == "in_progress"
    assert details["before_outcome_type"] is None
    assert details["before_player_1_id"] == str(alice)
    assert details["before_player_2_id"] == str(bob)
    assert details["before_first_player_id"] == str(alice)
    assert details["after_outcome_type"] == "game"
    assert details["after_score_1"] == 400
    assert details["after_score_2"] == 350
    assert details["after_boards"] == (
        f"board=1;players={alice},{bob};first={alice};outcome=game:400-350",
        f"board=2;players={cara},{dan};first=none;outcome=none",
    )

    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(InvalidValueError, match="already has an outcome"):
        service.record_game_result(open_id, 1, 1, 410, 300, context=HUMAN)
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history

    completed_round, details = _mutate(
        service,
        "result.game.record",
        lambda: service.record_game_result(open_id, 1, 2, 350, 350, context=HUMAN),
    )
    assert details["before_status"] == "in_progress"
    assert details["after_status"] == "completed"
    assert details["after_score_1"] == 350
    assert details["after_score_2"] == 350

    service.create_round(intermediate_id, context=HUMAN)
    service.set_draft_round(
        intermediate_id,
        1,
        (Board(1, (eve, finn)),),
        (StandaloneOutcome(gia, StandaloneOutcomeKind.BYE, 125),),
        context=HUMAN,
    )
    service.start_round(intermediate_id, 1, context=HUMAN)
    service.record_game_result(intermediate_id, 1, 1, -50, -100, context=HUMAN)

    # Round 2: no-shows with tournament defaults and explicit overrides.
    service.create_round(open_id, context=HUMAN)
    service.set_draft_round(
        open_id,
        2,
        (
            Board(1, (alice, cara), first_player_id=alice),
            Board(2, (bob, dan)),
        ),
        context=HUMAN,
    )
    service.start_round(open_id, 2, context=HUMAN)
    after_default_no_show, details = _mutate(
        service,
        "result.no_show.record",
        lambda: service.record_no_show(open_id, 2, 1, cara, context=HUMAN),
    )
    assert details["absent_player_id"] == str(cara)
    assert details["bye_player_id"] == str(alice)
    assert details["before_outcome_type"] is None
    assert details["after_outcome_type"] == "bye_forfeit"
    assert details["after_bye_player_id"] == str(alice)
    assert details["after_bye_spread"] == 60
    assert details["after_forfeit_spread"] == -80
    assert details["after_first_player_id"] == str(alice)
    assert details["after_status"] == "in_progress"

    after_override_no_show, details = _mutate(
        service,
        "result.no_show.record",
        lambda: service.record_no_show(
            open_id,
            2,
            2,
            bob,
            bye_spread=40,
            forfeit_spread=-20,
            context=HUMAN,
        ),
    )
    assert details["bye_player_id"] == str(dan)
    assert details["after_bye_spread"] == 40
    assert details["after_forfeit_spread"] == -20
    assert details["after_status"] == "completed"

    service.create_round(intermediate_id, context=HUMAN)
    service.set_draft_round(
        intermediate_id,
        2,
        (Board(1, (eve, finn)),),
        (StandaloneOutcome(gia, StandaloneOutcomeKind.FORFEIT, -10),),
        context=HUMAN,
    )
    service.start_round(intermediate_id, 2, context=HUMAN)
    service.record_no_show(intermediate_id, 2, 1, finn, context=HUMAN)

    open_standings = service.get_division_standings(open_id)
    assert open_standings == calculate_standings(service.get_tournament(), open_id)
    assert _standing_row(open_standings, alice).points == Decimal("2")
    assert _standing_row(open_standings, alice).spread == 110
    assert _standing_row(open_standings, dan).points == Decimal("1.5")
    assert _standing_row(open_standings, dan).spread == 40
    assert _standing_row(open_standings, cara).points == Decimal("0.5")
    assert _standing_row(open_standings, cara).spread == -80
    assert _standing_row(open_standings, bob).points == Decimal("0")
    assert _standing_row(open_standings, bob).spread == -70
    assert [row.player_id for row in open_standings.rows] == [alice, dan, cara, bob]

    intermediate_standings = service.get_division_standings(intermediate_id)
    assert _standing_row(intermediate_standings, eve).points == Decimal("2")
    assert _standing_row(intermediate_standings, eve).spread == 110
    assert _standing_row(intermediate_standings, gia).points == Decimal("1")
    assert _standing_row(intermediate_standings, gia).spread == 115
    assert _standing_row(intermediate_standings, finn).points == Decimal("0")
    assert _standing_row(intermediate_standings, finn).spread == -130

    # Corrections apply in completed rounds while the tournament is in progress.
    corrected_game, details = _mutate(
        service,
        "result.game.correct",
        lambda: service.correct_game_result(open_id, 1, 1, 390, 360, context=HUMAN),
    )
    assert details["before_outcome_type"] == "game"
    assert details["after_outcome_type"] == "game"
    assert details["before_score_1"] == 400
    assert details["before_score_2"] == 350
    assert details["after_score_1"] == 390
    assert details["after_score_2"] == 360
    assert details["before_player_1_id"] == str(alice)
    assert details["after_player_1_id"] == str(alice)
    assert _standing_row(service.get_division_standings(open_id), alice).spread == 90
    assert _standing_row(service.get_division_standings(open_id), bob).spread == -50

    corrected_bye, details = _mutate(
        service,
        "result.bye_forfeit.correct_spread",
        lambda: service.correct_bye_forfeit_spread(open_id, 2, 1, bye_spread=70, context=HUMAN),
    )
    assert details["before_bye_player_id"] == str(alice)
    assert details["after_bye_player_id"] == str(alice)
    assert details["before_bye_spread"] == 60
    assert details["after_bye_spread"] == 70
    assert details["before_forfeit_spread"] == -80
    assert details["after_forfeit_spread"] == -80
    assert details["before_first_player_id"] == str(alice)
    assert details["after_first_player_id"] == str(alice)
    assert _standing_row(service.get_division_standings(open_id), alice).spread == 100
    assert _standing_row(service.get_division_standings(open_id), cara).spread == -80

    corrected_forfeit, details = _mutate(
        service,
        "result.bye_forfeit.correct_spread",
        lambda: service.correct_bye_forfeit_spread(
            open_id, 2, 1, forfeit_spread=-90, context=HUMAN
        ),
    )
    assert details["before_bye_spread"] == 70
    assert details["after_bye_spread"] == 70
    assert details["before_forfeit_spread"] == -80
    assert details["after_forfeit_spread"] == -90
    assert _standing_row(service.get_division_standings(open_id), alice).spread == 100
    assert _standing_row(service.get_division_standings(open_id), cara).spread == -90

    corrected_standalone, details = _mutate(
        service,
        "result.standalone.correct_spread",
        lambda: service.correct_standalone_outcome_spread(
            intermediate_id, 1, gia, 150, context=HUMAN
        ),
    )
    assert details["player_id"] == str(gia)
    assert details["before_kind"] == "bye"
    assert details["after_kind"] == "bye"
    assert details["before_spread"] == 125
    assert details["after_spread"] == 150
    assert _standing_row(service.get_division_standings(intermediate_id), gia).spread == 140

    assert (
        after_game_one.state_version
        < completed_round.state_version
        < after_default_no_show.state_version
        < after_override_no_show.state_version
        < corrected_game.state_version
        < corrected_bye.state_version
        < corrected_forfeit.state_version
        < corrected_standalone.state_version
    )
    assert service.get_tournament().state_version == len(service.audit_history())


def test_completion_guard_refusals_and_locked_state_after_completion() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(
        service,
        planned_rounds=2,
        players=("Alice", "Bob", "Cara"),
    )
    alice = _player_named(tournament, "Alice").id
    bob = _player_named(tournament, "Bob").id
    cara = _player_named(tournament, "Cara").id

    before_failure = service.get_tournament()
    history_before_failure = service.audit_history()
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        service.complete_tournament(context=HUMAN)
    assert exc_info.value.reasons == ("division 'Open' is missing rounds 1, 2 of 2 planned rounds",)
    assert service.get_tournament() == before_failure
    assert service.audit_history() == history_before_failure

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (alice, bob)),),
        (StandaloneOutcome(cara, StandaloneOutcomeKind.BYE, 100),),
        context=HUMAN,
    )
    draft = service.get_tournament()
    draft_history = service.audit_history()
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        service.complete_tournament(context=HUMAN)
    assert exc_info.value.reasons == (
        "division 'Open' is missing round 2 of 2 planned rounds",
        "division 'Open' round 1 is draft",
    )
    assert service.get_tournament() == draft
    assert service.audit_history() == draft_history

    service.start_round(division_id, 1, context=HUMAN)
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        service.complete_tournament(context=HUMAN)
    assert exc_info.value.reasons == (
        "division 'Open' is missing round 2 of 2 planned rounds",
        "division 'Open' round 1 is in_progress",
    )
    service.record_game_result(division_id, 1, 1, 400, 300, context=HUMAN)

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        2,
        (Board(1, (alice, cara)),),
        (StandaloneOutcome(bob, StandaloneOutcomeKind.FORFEIT, -100),),
        context=HUMAN,
    )
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        service.complete_tournament(context=HUMAN)
    assert exc_info.value.reasons == ("division 'Open' round 2 is draft",)
    service.start_round(division_id, 2, context=HUMAN)
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        service.complete_tournament(context=HUMAN)
    assert exc_info.value.reasons == ("division 'Open' round 2 is in_progress",)
    service.record_no_show(division_id, 2, 1, cara, context=HUMAN)

    completed, details = _mutate(
        service,
        "tournament.complete",
        lambda: service.complete_tournament(context=HUMAN),
    )
    assert completed.status is TournamentStatus.COMPLETED
    assert completed.divisions[0].rounds[0].status is RoundStatus.COMPLETED
    assert completed.divisions[0].rounds[1].status is RoundStatus.COMPLETED
    assert details == {"status": "completed"}

    snapshot = service.get_tournament()
    history = service.audit_history()
    refused_mutations: tuple[Callable[[], Tournament], ...] = (
        lambda: service.create_round(division_id, context=HUMAN),
        lambda: service.set_draft_round(division_id, 1, (), context=HUMAN),
        lambda: service.add_draft_board(division_id, 1, 1, alice, bob, context=HUMAN),
        lambda: service.remove_draft_board(division_id, 1, 1, context=HUMAN),
        lambda: service.set_draft_board_players(division_id, 1, 1, alice, bob, context=HUMAN),
        lambda: service.set_draft_board_number(division_id, 1, 1, 3, context=HUMAN),
        lambda: service.set_draft_board_first_player(division_id, 1, 1, alice, context=HUMAN),
        lambda: service.add_draft_standalone_outcome(
            division_id, 1, alice, StandaloneOutcomeKind.BYE, context=HUMAN
        ),
        lambda: service.remove_draft_standalone_outcome(division_id, 1, cara, context=HUMAN),
        lambda: service.start_round(division_id, 1, context=HUMAN),
        lambda: service.record_game_result(division_id, 1, 1, 410, 300, context=HUMAN),
        lambda: service.record_no_show(division_id, 1, 1, bob, context=HUMAN),
        lambda: service.correct_game_result(division_id, 1, 1, 410, 300, context=HUMAN),
        lambda: service.correct_bye_forfeit_spread(division_id, 2, 1, bye_spread=50, context=HUMAN),
        lambda: service.correct_standalone_outcome_spread(division_id, 2, bob, 50, context=HUMAN),
    )
    for attempt in refused_mutations:
        with pytest.raises(TournamentNotInProgressError):
            attempt()
    with pytest.raises(TournamentNotInSetupError):
        service.reconfigure_tournament(name="Locked", context=HUMAN)

    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert snapshot.state_version == len(history)

    with pytest.raises(InvalidTransitionError):
        service.complete_tournament(context=HUMAN)


def test_round_and_standings_queries_do_not_mutate_state() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(service, planned_rounds=2)
    unknown_division = DivisionId(UUID(int=9999))

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(
                1,
                (
                    _player_named(tournament, "Alice").id,
                    _player_named(tournament, "Bob").id,
                ),
            ),
        ),
        (
            StandaloneOutcome(_player_named(tournament, "Cara").id, StandaloneOutcomeKind.BYE, 100),
            StandaloneOutcome(
                _player_named(tournament, "Dan").id, StandaloneOutcomeKind.FORFEIT, -100
            ),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 300, context=HUMAN)

    snapshot = service.get_tournament()
    history = service.audit_history()
    round_ = service.get_round(division_id, 1)
    rounds = service.get_division_rounds(division_id)
    standings = service.get_division_standings(division_id)
    assert isinstance(round_, Round)
    assert round_ == snapshot.divisions[0].rounds[0]
    assert rounds == snapshot.divisions[0].rounds
    assert standings == calculate_standings(snapshot, division_id)
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history

    with pytest.raises(RoundNotFoundError):
        service.get_round(division_id, 2)
    with pytest.raises(DivisionNotFoundError):
        service.get_round(unknown_division, 1)
    with pytest.raises(DivisionNotFoundError):
        service.get_division_rounds(unknown_division)
    with pytest.raises(DivisionNotFoundError):
        service.get_division_standings(unknown_division)
