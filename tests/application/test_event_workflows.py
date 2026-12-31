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
    BoardNotFoundError,
    ByeForfeitOutcome,
    CompletedGameLockedError,
    Division,
    DivisionId,
    GameOutcome,
    InvalidTransitionError,
    InvalidValueError,
    Player,
    PlayerId,
    PlayerStatus,
    PlayerStatusError,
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
from dornkirk.rules import DivisionStandings, StandingsRow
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


def _round(tournament: Tournament, number: int = 1) -> Round:
    return tournament.divisions[0].rounds[number - 1]


def _board(tournament: Tournament, round_number: int, board_number: int) -> Board:
    return next(
        board for board in _round(tournament, round_number).boards if board.number == board_number
    )


def _participants_text(*player_ids: PlayerId) -> str:
    return ",".join(str(player_id) for player_id in sorted(player_ids, key=str))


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
    assert entry.timestamp == NOW
    return after, entry.details_dict()


def _assert_unchanged(
    service: TournamentService,
    snapshot: Tournament,
    history: tuple[object, ...],
) -> None:
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history


def _populated_setup(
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
    return tournament, division_id


def _populated_started(
    service: TournamentService,
    *,
    planned_rounds: int = 2,
    division_name: str = "Open",
    players: tuple[str, ...] = ("Alice", "Bob", "Cara", "Dan"),
    default_bye_spread: int = 100,
    default_forfeit_spread: int = -100,
) -> tuple[Tournament, DivisionId]:
    _, division_id = _populated_setup(
        service,
        planned_rounds=planned_rounds,
        division_name=division_name,
        players=players,
        default_bye_spread=default_bye_spread,
        default_forfeit_spread=default_forfeit_spread,
    )
    return service.start_tournament(context=HUMAN), division_id


def test_withdraw_player_updates_rounds_audits_changes_and_affects_standings() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(
        service,
        planned_rounds=4,
        default_bye_spread=75,
        default_forfeit_spread=-50,
    )
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 360, 340, context=HUMAN)

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        2,
        (Board(1, (p1, p3)), Board(2, (p2, p4))),
        context=HUMAN,
    )
    service.start_round(division_id, 2, context=HUMAN)

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        3,
        (Board(1, (p2, p3)),),
        (
            StandaloneOutcome(p1, StandaloneOutcomeKind.FORFEIT, -50),
            StandaloneOutcome(p4, StandaloneOutcomeKind.BYE, 75),
        ),
        context=HUMAN,
    )

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        4,
        (Board(1, (p1, p2)),),
        (StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 75),),
        context=HUMAN,
    )

    before = service.get_tournament()
    assert _round(before, 1).status is RoundStatus.COMPLETED
    assert _round(before, 2).status is RoundStatus.IN_PROGRESS
    assert _round(before, 3).status is RoundStatus.DRAFT
    assert _round(before, 4).status is RoundStatus.DRAFT
    completed_round_before = _round(before, 1)

    withdrawn, details = _mutate(
        service,
        "player.withdraw",
        lambda: service.withdraw_player(p1, context=HUMAN),
    )

    assert _player_named(withdrawn, "Alice").status is PlayerStatus.WITHDRAWN
    assert _round(withdrawn, 1) == completed_round_before

    second = _round(withdrawn, 2)
    assert [board.players for board in second.boards] == [(p2, p4)]
    assert second.boards[0].outcome is None
    assert second.standalone_outcomes == (StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 75),)
    assert second.participants == tuple(sorted((p2, p3, p4), key=str))
    assert second.status is RoundStatus.IN_PROGRESS

    third = _round(withdrawn, 3)
    assert [board.players for board in third.boards] == [(p2, p3)]
    assert third.standalone_outcomes == (StandaloneOutcome(p4, StandaloneOutcomeKind.BYE, 75),)
    assert third.status is RoundStatus.DRAFT

    fourth = _round(withdrawn, 4)
    assert fourth.boards == ()
    assert fourth.standalone_outcomes == (
        StandaloneOutcome(p2, StandaloneOutcomeKind.BYE, 75),
        StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 75),
    )
    assert fourth.status is RoundStatus.DRAFT

    assert details["player_id"] == str(p1)
    assert details["division_id"] == str(division_id)
    assert details["before_status"] == "active"
    assert details["after_status"] == "withdrawn"
    assert details["opponents_get_bye"] is True
    assert details["affected_rounds"] == (
        f"round=2;before_status=in_progress;after_status=in_progress;"
        f"before_participants={_participants_text(p1, p2, p3, p4)};"
        f"after_participants={_participants_text(p2, p3, p4)}",
        "round=3;before_status=draft;after_status=draft;"
        "before_participants=none;after_participants=none",
        "round=4;before_status=draft;after_status=draft;"
        "before_participants=none;after_participants=none",
    )
    assert details["removed_boards"] == (
        f"round=2;board=1;players={p1},{p3};first=none;outcome=none",
        f"round=4;board=1;players={p1},{p2};first=none;outcome=none",
    )
    assert details["removed_standalone_outcomes"] == (
        f"round=3;player={p1};kind=forfeit;spread=-50",
    )
    assert details["awarded_byes"] == (
        f"round=2;player={p3};kind=bye;spread=75",
        f"round=4;player={p2};kind=bye;spread=75",
    )
    assert all(not token.startswith("round=1;") for token in details["affected_rounds"])
    assert all(not token.startswith("round=1;") for token in details["removed_boards"])

    standings = service.get_division_standings(division_id)
    assert _standing_row(standings, p3).points == Decimal("2")
    assert _standing_row(standings, p3).spread == 95
    assert _standing_row(standings, p3).byes == 1
    assert _standing_row(standings, p1).points == Decimal("1")
    assert _standing_row(standings, p1).spread == 50
    assert _standing_row(standings, p4).points == Decimal("0")
    assert _standing_row(standings, p4).spread == -20
    assert _standing_row(standings, p2).points == Decimal("0")
    assert _standing_row(standings, p2).spread == -50
    assert [row.player_id for row in standings.rows] == [p3, p1, p4, p2]

    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(PlayerStatusError):
        service.withdraw_player(p1, context=HUMAN)
    _assert_unchanged(service, snapshot, history)


def test_withdrawal_without_opponent_bye_leaves_opponent_for_manual_repair() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)

    withdrawn, details = _mutate(
        service,
        "player.withdraw",
        lambda: service.withdraw_player(p1, opponents_get_bye=False, context=HUMAN),
    )

    round_ = _round(withdrawn, 1)
    assert [board.players for board in round_.boards] == [(p3, p4)]
    assert round_.standalone_outcomes == ()
    assert round_.participants == tuple(sorted((p2, p3, p4), key=str))
    assert round_.status is RoundStatus.IN_PROGRESS
    assert details["opponents_get_bye"] is False
    assert details["awarded_byes"] == ()
    assert details["removed_boards"] == (
        f"round=1;board=1;players={p1},{p2};first=none;outcome=none",
    )
    assert details["affected_rounds"] == (
        f"round=1;before_status=in_progress;after_status=in_progress;"
        f"before_participants={_participants_text(p1, p2, p3, p4)};"
        f"after_participants={_participants_text(p2, p3, p4)}",
    )

    service.repair_round(
        division_id,
        1,
        (Board(2, (p3, p4)),),
        (StandaloneOutcome(p2, StandaloneOutcomeKind.BYE, 100),),
        context=HUMAN,
    )
    assert _round(service.get_tournament(), 1).status is RoundStatus.IN_PROGRESS
    finished = service.record_game_result(division_id, 1, 2, 400, 300, context=HUMAN)
    assert _round(finished, 1).status is RoundStatus.COMPLETED

    setup_service, _ = _new_service()
    setup_tournament, _ = _populated_setup(setup_service, planned_rounds=1)
    setup_p1 = _player_named(setup_tournament, "Alice").id
    snapshot = setup_service.get_tournament()
    history = setup_service.audit_history()
    with pytest.raises(TournamentNotInProgressError):
        setup_service.withdraw_player(setup_p1, context=HUMAN)
    _assert_unchanged(setup_service, snapshot, history)


def test_reinstate_is_status_only_and_enables_future_draft_and_older_round_repair() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(
        service,
        planned_rounds=2,
        players=("Alice", "Bob", "Cara", "Dan", "Eve"),
    )
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id
    p5 = _player_named(tournament, "Eve").id

    service.withdraw_player(p5, context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_no_show(division_id, 1, 1, p2, context=HUMAN)
    service.record_no_show(division_id, 1, 2, p4, context=HUMAN)

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        2,
        (Board(1, (p1, p3)), Board(2, (p2, p4))),
        context=HUMAN,
    )

    before = service.get_tournament()
    round_one_before = _round(before, 1)
    round_two_before = _round(before, 2)
    assert round_one_before.status is RoundStatus.COMPLETED
    assert _player_named(before, "Eve").status is PlayerStatus.WITHDRAWN

    reinstated, details = _mutate(
        service,
        "player.reinstate",
        lambda: service.reinstate_player(p5, context=HUMAN),
    )

    assert _player_named(reinstated, "Eve").status is PlayerStatus.ACTIVE
    assert _round(reinstated, 1) == round_one_before
    assert _round(reinstated, 2) == round_two_before
    assert details == {
        "player_id": str(p5),
        "division_id": str(division_id),
        "before_status": "withdrawn",
        "after_status": "active",
    }

    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(RoundNotReadyError):
        service.start_round(division_id, 2, context=HUMAN)
    _assert_unchanged(service, snapshot, history)

    service.set_draft_round(
        division_id,
        2,
        (Board(1, (p1, p3)), Board(2, (p2, p5))),
        (StandaloneOutcome(p4, StandaloneOutcomeKind.BYE, 100),),
        context=HUMAN,
    )
    started = service.start_round(division_id, 2, context=HUMAN)
    participants = _round(started, 2).participants
    assert participants is not None
    assert p5 in participants

    repaired, details = _mutate(
        service,
        "round.repair",
        lambda: service.repair_round(
            division_id,
            1,
            (
                Board(1, (p1, p2), outcome=ByeForfeitOutcome(p1, 100, -100)),
                Board(2, (p3, p5)),
            ),
            (StandaloneOutcome(p4, StandaloneOutcomeKind.BYE, 100),),
            context=HUMAN,
        ),
    )
    round_after = _round(repaired, 1)
    assert round_after.participants is not None
    assert p5 in round_after.participants
    assert round_after.status is RoundStatus.IN_PROGRESS
    assert round_after.boards[0] == Board(1, (p1, p2), outcome=ByeForfeitOutcome(p1, 100, -100))
    assert round_after.boards[1].players == (p3, p5)
    assert round_after.boards[1].outcome is None
    assert round_after.standalone_outcomes == (
        StandaloneOutcome(p4, StandaloneOutcomeKind.BYE, 100),
    )
    assert details["before_status"] == "completed"
    assert details["after_status"] == "in_progress"
    before_participants = details["before_participants"]
    after_participants = details["after_participants"]
    assert isinstance(before_participants, tuple)
    assert isinstance(after_participants, tuple)
    assert str(p5) not in before_participants
    assert str(p5) in after_participants

    finished = service.record_game_result(division_id, 1, 2, 380, 350, context=HUMAN)
    assert _round(finished, 1).status is RoundStatus.COMPLETED

    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(PlayerStatusError):
        service.reinstate_player(p5, context=HUMAN)
    _assert_unchanged(service, snapshot, history)


def test_repair_re_pairs_missed_game_boards_and_preserves_actual_game_boards() -> None:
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

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2), first_player_id=p1),
            Board(2, (p3, p4)),
            Board(3, (p5, p6)),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    service.record_no_show(division_id, 1, 2, p4, context=HUMAN)
    service.record_no_show(division_id, 1, 3, p6, context=HUMAN)
    completed_board = _board(service.get_tournament(), 1, 1)
    assert _round(service.get_tournament(), 1).status is RoundStatus.COMPLETED

    repaired, details = _mutate(
        service,
        "round.repair",
        lambda: service.repair_round(
            division_id,
            1,
            (
                completed_board,
                Board(2, (p3, p5)),
                Board(3, (p4, p6)),
            ),
            context=HUMAN,
        ),
    )

    assert _board(repaired, 1, 1) == completed_board
    assert _board(repaired, 1, 2) == Board(2, (p3, p5))
    assert _board(repaired, 1, 3) == Board(3, (p4, p6))
    participants = tuple(sorted((p1, p2, p3, p4, p5, p6), key=str))
    assert _round(repaired, 1).participants == participants
    assert _round(repaired, 1).status is RoundStatus.IN_PROGRESS
    assert details["division_id"] == str(division_id)
    assert details["round_number"] == 1
    assert details["before_status"] == "completed"
    assert details["after_status"] == "in_progress"
    assert details["before_participants"] == tuple(str(p) for p in participants)
    assert details["after_participants"] == tuple(str(p) for p in participants)
    assert details["before_boards"] == (
        f"board=1;players={p1},{p2};first={p1};outcome=game:400-350",
        f"board=2;players={p3},{p4};first=none;outcome=bye_forfeit:{p3}:100:-100",
        f"board=3;players={p5},{p6};first=none;outcome=bye_forfeit:{p5}:100:-100",
    )
    assert details["after_boards"] == (
        f"board=1;players={p1},{p2};first={p1};outcome=game:400-350",
        f"board=2;players={p3},{p5};first=none;outcome=none",
        f"board=3;players={p4},{p6};first=none;outcome=none",
    )
    assert details["before_standalone_outcomes"] == ()
    assert details["after_standalone_outcomes"] == ()

    finished = service.record_game_result(division_id, 1, 2, 360, 350, context=HUMAN)
    finished = service.record_game_result(division_id, 1, 3, 350, 360, context=HUMAN)
    assert _round(finished, 1).status is RoundStatus.COMPLETED
    assert _board(finished, 1, 1) == completed_board


def test_repair_can_add_active_leave_participants_unpaired_and_resolve_with_standalone() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(
        service,
        planned_rounds=1,
        players=("P1", "P2", "P3", "P4", "P5"),
    )
    p1 = _player_named(tournament, "P1").id
    p2 = _player_named(tournament, "P2").id
    p3 = _player_named(tournament, "P3").id
    p4 = _player_named(tournament, "P4").id
    p5 = _player_named(tournament, "P5").id

    service.withdraw_player(p5, context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_no_show(division_id, 1, 1, p2, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 400, 300, context=HUMAN)
    assert _round(service.get_tournament(), 1).status is RoundStatus.COMPLETED

    service.reinstate_player(p5, context=HUMAN)
    locked_board = _board(service.get_tournament(), 1, 2)

    repaired, details = _mutate(
        service,
        "round.repair",
        lambda: service.repair_round(
            division_id,
            1,
            (Board(1, (p1, p5)), locked_board),
            (StandaloneOutcome(p2, StandaloneOutcomeKind.BYE, 100),),
            context=HUMAN,
        ),
    )
    round_after = _round(repaired, 1)
    assert round_after.participants == tuple(sorted((p1, p2, p3, p4, p5), key=str))
    assert p5 in round_after.participants
    assert _board(repaired, 1, 2) == locked_board
    assert _board(repaired, 1, 1) == Board(1, (p1, p5))
    assert round_after.status is RoundStatus.IN_PROGRESS
    assert details["before_status"] == "completed"
    assert details["after_status"] == "in_progress"
    before_participants = details["before_participants"]
    after_participants = details["after_participants"]
    assert isinstance(before_participants, tuple)
    assert isinstance(after_participants, tuple)
    assert str(p5) not in before_participants
    assert str(p5) in after_participants

    unpaired, details = _mutate(
        service,
        "round.repair",
        lambda: service.repair_round(division_id, 1, (locked_board,), context=HUMAN),
    )
    round_unpaired = _round(unpaired, 1)
    assert round_unpaired.boards == (locked_board,)
    assert round_unpaired.standalone_outcomes == ()
    assert round_unpaired.participants == tuple(sorted((p1, p2, p3, p4, p5), key=str))
    assert round_unpaired.status is RoundStatus.IN_PROGRESS
    assert details["before_status"] == "in_progress"
    assert details["after_status"] == "in_progress"
    assert details["after_boards"] == (
        f"board=2;players={p3},{p4};first=none;outcome=game:400-300",
    )
    assert details["after_standalone_outcomes"] == ()

    outcomes = (
        StandaloneOutcome(p1, StandaloneOutcomeKind.BYE, 100),
        StandaloneOutcome(p2, StandaloneOutcomeKind.BYE, 100),
        StandaloneOutcome(p5, StandaloneOutcomeKind.FORFEIT, -50),
    )
    resolved, details = _mutate(
        service,
        "round.repair",
        lambda: service.repair_round(
            division_id,
            1,
            (locked_board,),
            outcomes,
            context=HUMAN,
        ),
    )
    round_resolved = _round(resolved, 1)
    assert round_resolved.boards == (locked_board,)
    assert round_resolved.standalone_outcomes == tuple(
        sorted(outcomes, key=lambda outcome: str(outcome.player_id))
    )
    assert round_resolved.status is RoundStatus.COMPLETED
    assert details["before_status"] == "in_progress"
    assert details["after_status"] == "completed"
    assert details["after_standalone_outcomes"] == tuple(
        f"player={outcome.player_id};kind={outcome.kind.value};spread={outcome.spread}"
        for outcome in sorted(outcomes, key=lambda outcome: str(outcome.player_id))
    )


def test_repair_refuses_completed_game_changes_and_introduced_results_atomically() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2), first_player_id=p1),
            Board(2, (p3, p4)),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    service.record_no_show(division_id, 1, 2, p4, context=HUMAN)
    assert _round(service.get_tournament(), 1).status is RoundStatus.COMPLETED
    completed_board = _board(service.get_tournament(), 1, 1)
    non_game_board = _board(service.get_tournament(), 1, 2)

    snapshot = service.get_tournament()
    history = service.audit_history()
    attempts: tuple[Callable[[], Tournament], ...] = (
        lambda: service.repair_round(division_id, 1, (non_game_board,), context=HUMAN),
        lambda: service.repair_round(
            division_id,
            1,
            (
                Board(
                    3,
                    (p1, p2),
                    first_player_id=p1,
                    outcome=GameOutcome(400, 350),
                ),
                non_game_board,
            ),
            context=HUMAN,
        ),
        lambda: service.repair_round(
            division_id,
            1,
            (
                Board(
                    1,
                    (p1, p2),
                    first_player_id=p2,
                    outcome=GameOutcome(400, 350),
                ),
                non_game_board,
            ),
            context=HUMAN,
        ),
        lambda: service.repair_round(
            division_id,
            1,
            (
                Board(
                    1,
                    (p1, p2),
                    first_player_id=p1,
                    outcome=GameOutcome(410, 350),
                ),
                non_game_board,
            ),
            context=HUMAN,
        ),
        lambda: service.repair_round(
            division_id,
            1,
            (
                Board(
                    1,
                    (p1, p3),
                    first_player_id=p1,
                    outcome=GameOutcome(400, 350),
                ),
            ),
            context=HUMAN,
        ),
    )
    for attempt in attempts:
        with pytest.raises(CompletedGameLockedError) as exc_info:
            attempt()
        assert exc_info.value.board_number == 1
        _assert_unchanged(service, snapshot, history)

    with pytest.raises(InvalidValueError, match="introduce a game result") as introduced_exc:
        service.repair_round(
            division_id,
            1,
            (
                completed_board,
                Board(2, (p3, p4), outcome=GameOutcome(300, 250)),
            ),
            context=HUMAN,
        )
    assert introduced_exc.value.field == "boards"
    _assert_unchanged(service, snapshot, history)


def test_make_up_result_replaces_bye_forfeit_after_later_rounds_and_recalculates_standings() -> (
    None
):
    service, _ = _new_service()
    tournament, division_id = _populated_started(service, planned_rounds=2)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2), first_player_id=p1),
            Board(2, (p3, p4)),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_no_show(division_id, 1, 1, p2, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 400, 300, context=HUMAN)
    assert _round(service.get_tournament(), 1).status is RoundStatus.COMPLETED

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        2,
        (
            Board(1, (p1, p3), first_player_id=p1),
            Board(2, (p2, p4)),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 2, context=HUMAN)
    service.record_game_result(division_id, 2, 1, 350, 350, context=HUMAN)
    service.record_game_result(division_id, 2, 2, 500, 400, context=HUMAN)
    later_round_before = _round(service.get_tournament(), 2)
    assert later_round_before.status is RoundStatus.COMPLETED

    standings_before = service.get_division_standings(division_id)
    assert _standing_row(standings_before, p1).points == Decimal("1.5")
    assert _standing_row(standings_before, p1).spread == 100
    assert _standing_row(standings_before, p2).points == Decimal("1")
    assert _standing_row(standings_before, p2).spread == 0
    assert _standing_row(standings_before, p3).points == Decimal("1.5")
    assert _standing_row(standings_before, p3).spread == 100

    before = service.get_tournament()
    made_up, details = _mutate(
        service,
        "result.make_up.record",
        lambda: service.record_make_up_game(division_id, 1, 1, 350, 360, context=HUMAN),
    )

    board = _board(made_up, 1, 1)
    assert board.players == (p1, p2)
    assert board.first_player_id == p1
    assert board.outcome == GameOutcome(350, 360)
    assert _round(made_up, 1).status is RoundStatus.COMPLETED
    assert _round(made_up, 2) == later_round_before
    assert _round(made_up, 1).participants == _round(before, 1).participants

    assert details["division_id"] == str(division_id)
    assert details["round_number"] == 1
    assert details["board_number"] == 1
    assert details["before_status"] == "completed"
    assert details["after_status"] == "completed"
    assert details["before_outcome_type"] == "bye_forfeit"
    assert details["before_player_1_id"] == str(p1)
    assert details["before_player_2_id"] == str(p2)
    assert details["before_first_player_id"] == str(p1)
    assert details["before_score_1"] is None
    assert details["before_score_2"] is None
    assert details["before_bye_player_id"] == str(p1)
    assert details["before_bye_spread"] == 100
    assert details["before_forfeit_spread"] == -100
    assert details["after_outcome_type"] == "game"
    assert details["after_player_1_id"] == str(p1)
    assert details["after_player_2_id"] == str(p2)
    assert details["after_first_player_id"] == str(p1)
    assert details["after_score_1"] == 350
    assert details["after_score_2"] == 360
    assert details["after_bye_player_id"] is None
    assert details["after_bye_spread"] is None
    assert details["after_forfeit_spread"] is None

    standings_after = service.get_division_standings(division_id)
    assert _standing_row(standings_after, p2).points == Decimal("2")
    assert _standing_row(standings_after, p2).spread == 110
    assert _standing_row(standings_after, p3).points == Decimal("1.5")
    assert _standing_row(standings_after, p3).spread == 100
    assert _standing_row(standings_after, p1).points == Decimal("0.5")
    assert _standing_row(standings_after, p1).spread == -10
    assert _standing_row(standings_after, p4).points == Decimal("0")
    assert _standing_row(standings_after, p4).spread == -200
    assert [row.player_id for row in standings_after.rows] == [p2, p3, p1, p4]

    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(InvalidValueError, match="does not contain a bye/forfeit") as exc_info:
        service.record_make_up_game(division_id, 1, 2, 300, 250, context=HUMAN)
    assert exc_info.value.field == "board_number"
    _assert_unchanged(service, snapshot, history)

    unresolved_service, _ = _new_service()
    unresolved_tournament, unresolved_division = _populated_started(
        unresolved_service, planned_rounds=1
    )
    up1 = _player_named(unresolved_tournament, "Alice").id
    up2 = _player_named(unresolved_tournament, "Bob").id
    up3 = _player_named(unresolved_tournament, "Cara").id
    up4 = _player_named(unresolved_tournament, "Dan").id
    unresolved_service.create_round(unresolved_division, context=HUMAN)
    unresolved_service.set_draft_round(
        unresolved_division,
        1,
        (Board(1, (up1, up2)), Board(2, (up3, up4))),
        context=HUMAN,
    )
    unresolved_service.start_round(unresolved_division, 1, context=HUMAN)
    unresolved_snapshot = unresolved_service.get_tournament()
    unresolved_history = unresolved_service.audit_history()
    with pytest.raises(InvalidValueError, match="does not contain a bye/forfeit"):
        unresolved_service.record_make_up_game(unresolved_division, 1, 1, 400, 300, context=HUMAN)
    _assert_unchanged(unresolved_service, unresolved_snapshot, unresolved_history)

    completed = service.complete_tournament(context=HUMAN)
    assert completed.status is TournamentStatus.COMPLETED
    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(TournamentNotInProgressError):
        service.record_make_up_game(division_id, 1, 1, 300, 200, context=HUMAN)
    _assert_unchanged(service, snapshot, history)


def test_convert_game_to_bye_forfeit_preserves_identity_and_restores_game() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(
        service,
        planned_rounds=1,
        default_bye_spread=60,
        default_forfeit_spread=-80,
    )
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2), first_player_id=p1),
            Board(2, (p3, p4), first_player_id=p3),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 300, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 350, 350, context=HUMAN)
    assert _round(service.get_tournament(), 1).status is RoundStatus.COMPLETED

    before_standings = service.get_division_standings(division_id)
    assert _standing_row(before_standings, p1).points == Decimal("1")
    assert _standing_row(before_standings, p1).spread == 100
    assert _standing_row(before_standings, p2).points == Decimal("0")
    assert _standing_row(before_standings, p2).spread == -100
    assert _standing_row(before_standings, p3).points == Decimal("0.5")
    assert _standing_row(before_standings, p3).spread == 0

    converted, details = _mutate(
        service,
        "result.game.convert_to_bye_forfeit",
        lambda: service.convert_game_to_bye_forfeit(division_id, 1, 1, p1, context=HUMAN),
    )
    board = _board(converted, 1, 1)
    assert board.number == 1
    assert board.players == (p1, p2)
    assert board.first_player_id == p1
    assert board.outcome == ByeForfeitOutcome(p2, 60, -80)
    assert _round(converted, 1).status is RoundStatus.COMPLETED
    assert details["division_id"] == str(division_id)
    assert details["round_number"] == 1
    assert details["board_number"] == 1
    assert details["forfeiting_player_id"] == str(p1)
    assert details["bye_player_id"] == str(p2)
    assert details["before_status"] == "completed"
    assert details["after_status"] == "completed"
    assert details["before_outcome_type"] == "game"
    assert details["before_player_1_id"] == str(p1)
    assert details["before_player_2_id"] == str(p2)
    assert details["before_first_player_id"] == str(p1)
    assert details["before_score_1"] == 400
    assert details["before_score_2"] == 300
    assert details["before_bye_player_id"] is None
    assert details["before_bye_spread"] is None
    assert details["before_forfeit_spread"] is None
    assert details["after_outcome_type"] == "bye_forfeit"
    assert details["after_player_1_id"] == str(p1)
    assert details["after_player_2_id"] == str(p2)
    assert details["after_first_player_id"] == str(p1)
    assert details["after_score_1"] is None
    assert details["after_score_2"] is None
    assert details["after_bye_player_id"] == str(p2)
    assert details["after_bye_spread"] == 60
    assert details["after_forfeit_spread"] == -80

    after_first = service.get_division_standings(division_id)
    assert _standing_row(after_first, p2).points == Decimal("1")
    assert _standing_row(after_first, p2).spread == 60
    assert _standing_row(after_first, p1).points == Decimal("0")
    assert _standing_row(after_first, p1).spread == -80
    assert _standing_row(after_first, p3).points == Decimal("0.5")
    assert _standing_row(after_first, p4).points == Decimal("0.5")

    converted_second, details = _mutate(
        service,
        "result.game.convert_to_bye_forfeit",
        lambda: service.convert_game_to_bye_forfeit(
            division_id,
            1,
            2,
            p4,
            bye_spread=40,
            forfeit_spread=-20,
            context=HUMAN,
        ),
    )
    second_board = _board(converted_second, 1, 2)
    assert second_board.players == (p3, p4)
    assert second_board.first_player_id == p3
    assert second_board.outcome == ByeForfeitOutcome(p3, 40, -20)
    assert details["forfeiting_player_id"] == str(p4)
    assert details["bye_player_id"] == str(p3)
    assert details["before_outcome_type"] == "game"
    assert details["before_score_1"] == 350
    assert details["before_score_2"] == 350
    assert details["before_first_player_id"] == str(p3)
    assert details["before_player_1_id"] == str(p3)
    assert details["before_player_2_id"] == str(p4)
    assert details["after_outcome_type"] == "bye_forfeit"
    assert details["after_first_player_id"] == str(p3)
    assert details["after_bye_player_id"] == str(p3)
    assert details["after_bye_spread"] == 40
    assert details["after_forfeit_spread"] == -20

    after_both = service.get_division_standings(division_id)
    assert _standing_row(after_both, p2).points == Decimal("1")
    assert _standing_row(after_both, p2).spread == 60
    assert _standing_row(after_both, p3).points == Decimal("1")
    assert _standing_row(after_both, p3).spread == 40
    assert _standing_row(after_both, p4).points == Decimal("0")
    assert _standing_row(after_both, p4).spread == -20
    assert _standing_row(after_both, p1).points == Decimal("0")
    assert _standing_row(after_both, p1).spread == -80

    restored, details = _mutate(
        service,
        "result.make_up.record",
        lambda: service.record_make_up_game(division_id, 1, 1, 320, 380, context=HUMAN),
    )
    restored_board = _board(restored, 1, 1)
    assert restored_board.number == 1
    assert restored_board.players == (p1, p2)
    assert restored_board.first_player_id == p1
    assert restored_board.outcome == GameOutcome(320, 380)
    assert _round(restored, 1).status is RoundStatus.COMPLETED
    assert details["before_outcome_type"] == "bye_forfeit"
    assert details["before_bye_player_id"] == str(p2)
    assert details["before_bye_spread"] == 60
    assert details["before_forfeit_spread"] == -80
    assert details["after_outcome_type"] == "game"
    assert details["after_score_1"] == 320
    assert details["after_score_2"] == 380

    after_restore = service.get_division_standings(division_id)
    assert _standing_row(after_restore, p2).points == Decimal("1")
    assert _standing_row(after_restore, p2).spread == 60
    assert _standing_row(after_restore, p3).points == Decimal("1")
    assert _standing_row(after_restore, p3).spread == 40
    assert _standing_row(after_restore, p4).points == Decimal("0")
    assert _standing_row(after_restore, p4).spread == -20
    assert _standing_row(after_restore, p1).points == Decimal("0")
    assert _standing_row(after_restore, p1).spread == -60

    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(InvalidValueError) as exc_info:
        service.convert_game_to_bye_forfeit(division_id, 1, 1, p3, context=HUMAN)
    assert exc_info.value.field == "forfeiting_player_id"
    _assert_unchanged(service, snapshot, history)

    with pytest.raises(
        InvalidValueError, match="does not contain a recorded game result"
    ) as invalid_exc:
        service.convert_game_to_bye_forfeit(division_id, 1, 2, p3, context=HUMAN)
    assert invalid_exc.value.field == "board_number"
    _assert_unchanged(service, snapshot, history)


def test_reopen_unlocks_operations_preserves_rounds_and_reapplies_completion_guard() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2), first_player_id=p1),
            Board(2, (p3, p4), first_player_id=p3),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 360, 340, context=HUMAN)
    completed = service.complete_tournament(context=HUMAN)
    assert completed.status is TournamentStatus.COMPLETED
    completed_rounds = completed.divisions[0].rounds

    snapshot = service.get_tournament()
    history = service.audit_history()
    refused: tuple[Callable[[], Tournament], ...] = (
        lambda: service.withdraw_player(p4, context=HUMAN),
        lambda: service.reinstate_player(p4, context=HUMAN),
        lambda: service.repair_round(division_id, 1, (), context=HUMAN),
        lambda: service.record_make_up_game(division_id, 1, 1, 400, 300, context=HUMAN),
        lambda: service.convert_game_to_bye_forfeit(division_id, 1, 1, p1, context=HUMAN),
    )
    for attempt in refused:
        with pytest.raises(TournamentNotInProgressError):
            attempt()
    _assert_unchanged(service, snapshot, history)

    reopened, details = _mutate(
        service,
        "tournament.reopen",
        lambda: service.reopen_tournament(context=HUMAN),
    )
    assert reopened.status is TournamentStatus.IN_PROGRESS
    assert details == {"before_status": "completed", "after_status": "in_progress"}
    assert reopened.divisions[0].rounds == completed_rounds

    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(InvalidTransitionError):
        service.reopen_tournament(context=HUMAN)
    _assert_unchanged(service, snapshot, history)

    corrected, _ = _mutate(
        service,
        "result.game.correct",
        lambda: service.correct_game_result(division_id, 1, 1, 390, 360, context=HUMAN),
    )
    assert _board(corrected, 1, 1).outcome == GameOutcome(390, 360)

    converted, _ = _mutate(
        service,
        "result.game.convert_to_bye_forfeit",
        lambda: service.convert_game_to_bye_forfeit(division_id, 1, 1, p1, context=HUMAN),
    )
    assert _board(converted, 1, 1).outcome == ByeForfeitOutcome(p2, 100, -100)

    restored, _ = _mutate(
        service,
        "result.make_up.record",
        lambda: service.record_make_up_game(division_id, 1, 1, 320, 380, context=HUMAN),
    )
    assert _board(restored, 1, 1).outcome == GameOutcome(320, 380)

    withdrawn, _ = _mutate(
        service,
        "player.withdraw",
        lambda: service.withdraw_player(p4, context=HUMAN),
    )
    assert _player_named(withdrawn, "Dan").status is PlayerStatus.WITHDRAWN
    assert _round(withdrawn, 1) == _round(restored, 1)

    reinstated, _ = _mutate(
        service,
        "player.reinstate",
        lambda: service.reinstate_player(p4, context=HUMAN),
    )
    assert _player_named(reinstated, "Dan").status is PlayerStatus.ACTIVE

    converted_again, _ = _mutate(
        service,
        "result.game.convert_to_bye_forfeit",
        lambda: service.convert_game_to_bye_forfeit(division_id, 1, 1, p1, context=HUMAN),
    )
    locked_board = _board(converted_again, 1, 2)

    in_progress_round, details = _mutate(
        service,
        "round.repair",
        lambda: service.repair_round(division_id, 1, (locked_board,), context=HUMAN),
    )
    assert _round(in_progress_round, 1).status is RoundStatus.IN_PROGRESS
    assert details["before_status"] == "completed"
    assert details["after_status"] == "in_progress"

    guard_snapshot = service.get_tournament()
    guard_history = service.audit_history()
    with pytest.raises(TournamentNotCompletableError) as exc_info:
        service.complete_tournament(context=HUMAN)
    assert exc_info.value.reasons == ("division 'Open' round 1 is in_progress",)
    _assert_unchanged(service, guard_snapshot, guard_history)

    completed_round, details = _mutate(
        service,
        "round.repair",
        lambda: service.repair_round(
            division_id,
            1,
            (locked_board,),
            (
                StandaloneOutcome(p1, StandaloneOutcomeKind.BYE, 100),
                StandaloneOutcome(p2, StandaloneOutcomeKind.BYE, 100),
            ),
            context=HUMAN,
        ),
    )
    assert _round(completed_round, 1).status is RoundStatus.COMPLETED
    assert details["before_status"] == "in_progress"
    assert details["after_status"] == "completed"

    final, details = _mutate(
        service,
        "tournament.complete",
        lambda: service.complete_tournament(context=HUMAN),
    )
    assert final.status is TournamentStatus.COMPLETED
    assert details == {"status": "completed"}


def test_withdrawal_from_in_progress_round_preserves_recorded_game_and_awards_opponent_bye() -> (
    None
):
    service, _ = _new_service()
    tournament, division_id = _populated_started(
        service,
        planned_rounds=1,
        players=("P1", "P2", "P3", "P4", "P5", "P6"),
    )
    p1 = _player_named(tournament, "P1").id
    p2 = _player_named(tournament, "P2").id
    p3 = _player_named(tournament, "P3").id
    p4 = _player_named(tournament, "P4").id
    p5 = _player_named(tournament, "P5").id
    p6 = _player_named(tournament, "P6").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2)),
            Board(2, (p3, p4), first_player_id=p3),
            Board(3, (p5, p6)),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 410, 350, context=HUMAN)
    before = service.get_tournament()
    assert _round(before, 1).status is RoundStatus.IN_PROGRESS
    recorded_board_before = _board(before, 1, 2)
    assert recorded_board_before.outcome == GameOutcome(410, 350)

    withdrawn, details = _mutate(
        service,
        "player.withdraw",
        lambda: service.withdraw_player(p1, context=HUMAN),
    )

    assert _player_named(withdrawn, "P1").status is PlayerStatus.WITHDRAWN
    round_after = _round(withdrawn, 1)
    assert round_after.status is RoundStatus.IN_PROGRESS
    assert [board.number for board in round_after.boards] == [2, 3]
    assert _board(withdrawn, 1, 2) == recorded_board_before
    assert _board(withdrawn, 1, 2).outcome == GameOutcome(410, 350)
    assert _board(withdrawn, 1, 3).outcome is None
    assert round_after.standalone_outcomes == (
        StandaloneOutcome(p2, StandaloneOutcomeKind.BYE, 100),
    )
    assert round_after.participants == tuple(sorted((p2, p3, p4, p5, p6), key=str))

    assert details["player_id"] == str(p1)
    assert details["division_id"] == str(division_id)
    assert details["before_status"] == "active"
    assert details["after_status"] == "withdrawn"
    assert details["opponents_get_bye"] is True
    assert details["affected_rounds"] == (
        f"round=1;before_status=in_progress;after_status=in_progress;"
        f"before_participants={_participants_text(p1, p2, p3, p4, p5, p6)};"
        f"after_participants={_participants_text(p2, p3, p4, p5, p6)}",
    )
    assert details["removed_boards"] == (
        f"round=1;board=1;players={p1},{p2};first=none;outcome=none",
    )
    assert details["removed_standalone_outcomes"] == ()
    assert details["awarded_byes"] == (f"round=1;player={p2};kind=bye;spread=100",)

    standings = service.get_division_standings(division_id)
    assert _standing_row(standings, p2).points == Decimal("1")
    assert _standing_row(standings, p2).spread == 100
    assert _standing_row(standings, p3).points == Decimal("1")
    assert _standing_row(standings, p3).spread == 60
    assert _standing_row(standings, p4).points == Decimal("0")
    assert _standing_row(standings, p4).spread == -60
    assert _standing_row(standings, p1).points == Decimal("0")
    assert _standing_row(standings, p1).spread == 0


def test_make_up_game_between_unpaired_players_is_refused_without_changes() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_started(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id
    p3 = _player_named(tournament, "Cara").id
    p4 = _player_named(tournament, "Dan").id

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (),
        (
            StandaloneOutcome(p1, StandaloneOutcomeKind.BYE, 100),
            StandaloneOutcome(p2, StandaloneOutcomeKind.FORFEIT, -100),
            StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 100),
            StandaloneOutcome(p4, StandaloneOutcomeKind.FORFEIT, -100),
        ),
        context=HUMAN,
    )
    started = service.start_round(division_id, 1, context=HUMAN)
    assert _round(started, 1).boards == ()
    assert _round(started, 1).status is RoundStatus.COMPLETED

    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(BoardNotFoundError) as exc_info:
        service.record_make_up_game(division_id, 1, 1, 400, 300, context=HUMAN)
    assert exc_info.value.division_id == division_id
    assert exc_info.value.round_number == 1
    assert exc_info.value.board_number == 1
    _assert_unchanged(service, snapshot, history)


def test_event_day_workflows_and_reopen_refuse_invalid_lifecycle_states() -> None:
    service, _ = _new_service()
    tournament, division_id = _populated_setup(service, planned_rounds=1)
    p1 = _player_named(tournament, "Alice").id
    p2 = _player_named(tournament, "Bob").id

    snapshot = service.get_tournament()
    history = service.audit_history()
    setup_refused: tuple[Callable[[], Tournament], ...] = (
        lambda: service.withdraw_player(p1, context=HUMAN),
        lambda: service.reinstate_player(p1, context=HUMAN),
        lambda: service.repair_round(division_id, 1, (), context=HUMAN),
        lambda: service.record_make_up_game(division_id, 1, 1, 400, 300, context=HUMAN),
        lambda: service.convert_game_to_bye_forfeit(division_id, 1, 1, p1, context=HUMAN),
    )
    for attempt in setup_refused:
        with pytest.raises(TournamentNotInProgressError):
            attempt()
    with pytest.raises(InvalidTransitionError):
        service.reopen_tournament(context=HUMAN)
    _assert_unchanged(service, snapshot, history)

    service.start_tournament(context=HUMAN)
    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(InvalidTransitionError):
        service.reopen_tournament(context=HUMAN)
    _assert_unchanged(service, snapshot, history)

    service.create_round(division_id, context=HUMAN)
    service.add_draft_board(division_id, 1, 1, p1, p2, context=HUMAN)
    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(RoundStateError):
        service.repair_round(division_id, 1, (), context=HUMAN)
    with pytest.raises(RoundStateError):
        service.record_make_up_game(division_id, 1, 1, 400, 300, context=HUMAN)
    with pytest.raises(RoundStateError):
        service.convert_game_to_bye_forfeit(division_id, 1, 1, p1, context=HUMAN)
    _assert_unchanged(service, snapshot, history)
