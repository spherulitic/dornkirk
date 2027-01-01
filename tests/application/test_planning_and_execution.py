import dataclasses
import typing
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

import pytest

from dornkirk.application import (
    OPERATION_REGISTRY,
    ROUND_ROBIN_STRATEGY,
    Actor,
    AddDivisionInput,
    AddDraftBoardInput,
    AddDraftStandaloneOutcomeInput,
    AddPlayerInput,
    AddWespaPlayerInput,
    ApplyWespaPlayerRecordInput,
    AssignPlayerBoardInput,
    AuditHistoryInput,
    ChangeSource,
    ClearPlayerBoardInput,
    CompleteTournamentInput,
    ConvertGameToByeForfeitInput,
    CorrectByeForfeitSpreadInput,
    CorrectGameResultInput,
    CorrectStandaloneOutcomeSpreadInput,
    CreateRoundInput,
    CreateTournamentInput,
    GetDivisionRoundsInput,
    GetDivisionStandingsInput,
    GetRoundInput,
    GetTournamentInput,
    GetTournamentPlanInput,
    InMemoryTournamentRepository,
    InvalidOperationInputError,
    ManualOptions,
    MarkPlayerNewUnratedInput,
    MovePlayerInput,
    MutationPlan,
    OperationDispatcher,
    OperationKind,
    PairingError,
    PairRoundInput,
    PrepareTournamentInput,
    ReconfigureTournamentInput,
    RecordGameResultInput,
    RecordMakeUpGameInput,
    RecordNoShowInput,
    ReinstatePlayerInput,
    RemoveDivisionInput,
    RemoveDraftBoardInput,
    RemoveDraftStandaloneOutcomeInput,
    RemovePlayerInput,
    RenameDivisionInput,
    RenumberPlayerInput,
    ReopenTournamentInput,
    ReorderDivisionsInput,
    RepairRoundInput,
    RequestContext,
    RoundRobinOptions,
    SetDraftBoardFirstPlayerInput,
    SetDraftBoardNumberInput,
    SetDraftBoardPlayersInput,
    SetDraftRoundInput,
    StaleStateError,
    StartRoundInput,
    StartTournamentInput,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
    TournamentService,
    UnknownOperationError,
    UpdatePlayerInput,
    WithdrawPlayerInput,
    get_operation,
)
from dornkirk.domain import (
    Board,
    BoardNotFoundError,
    Division,
    DivisionId,
    DivisionNotFoundError,
    DuplicateError,
    InvalidTransitionError,
    InvalidValueError,
    Player,
    PlayerId,
    PlayerNotFoundError,
    PlayerStatusError,
    RoundNotReadyError,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentNotCompletableError,
    TournamentNotInSetupError,
    TournamentNotReadyError,
)
from dornkirk.tournament_plan import ROUND_ROBIN_STRATEGY as PLAN_ROUND_ROBIN_STRATEGY
from dornkirk.tournament_plan import (
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    PlanPlayer,
    RoundRange,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    TournamentPlan,
)
from dornkirk.tournament_plan import PlayerDetails as PlanPlayerDetails
from dornkirk.tournament_plan import RoundRobinOptions as PlanRoundRobinOptions
from dornkirk.tournament_plan import RulesetRef as PlanRulesetRef
from dornkirk.wespa import WespaPlayerRecord
from tests.support import confirmed_player

NOW = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
RULESET = RulesetRef("wespa", "0.1")


class CountingClock:
    def __init__(self) -> None:
        self.calls = 0

    def now(self) -> datetime:
        self.calls += 1
        return NOW


class SequentialIdGenerator:
    def __init__(self) -> None:
        self._tournament_value = 1000
        self._division_value = 2000
        self._player_value = 3000
        self.tournament_ids = 0
        self.division_ids = 0
        self.player_ids = 0

    def new_tournament_id(self) -> TournamentId:
        self.tournament_ids += 1
        self._tournament_value += 1
        return TournamentId(UUID(int=self._tournament_value))

    def new_division_id(self) -> DivisionId:
        self.division_ids += 1
        self._division_value += 1
        return DivisionId(UUID(int=self._division_value))

    def new_player_id(self) -> PlayerId:
        self.player_ids += 1
        self._player_value += 1
        return PlayerId(UUID(int=self._player_value))


def _new_service() -> tuple[
    TournamentService, InMemoryTournamentRepository, CountingClock, SequentialIdGenerator
]:
    repository = InMemoryTournamentRepository()
    clock = CountingClock()
    generator = SequentialIdGenerator()
    service = TournamentService(
        repository,
        clock=clock,
        id_generator=generator,
    )
    return service, repository, clock, generator


def _create(service: TournamentService, *, planned_rounds: int = 2) -> Tournament:
    return service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
        context=HUMAN,
    )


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


def _populated(
    service: TournamentService,
    *,
    planned_rounds: int = 2,
    players: tuple[str, ...] = ("Alice", "Bob", "Cara", "Dan"),
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    tournament = _create(service, planned_rounds=planned_rounds)
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for name in players:
        tournament = service.add_player(division_id, confirmed_player(name), context=HUMAN)
    ids = tuple(player.id for player in tournament.divisions[0].players)
    return tournament, division_id, ids


def _started(
    service: TournamentService,
    *,
    planned_rounds: int = 2,
    players: tuple[str, ...] = ("Alice", "Bob", "Cara", "Dan"),
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    _, division_id, ids = _populated(service, planned_rounds=planned_rounds, players=players)
    return service.start_tournament(context=HUMAN), division_id, ids


def _draft_round(
    service: TournamentService,
    *,
    with_boards: bool = True,
    planned_rounds: int = 2,
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    _, division_id, ids = _started(service, planned_rounds=planned_rounds)
    service.create_round(division_id, context=HUMAN)
    if with_boards:
        p1, p2, p3, p4 = ids
        service.set_draft_round(
            division_id,
            1,
            (Board(1, (p1, p2)), Board(2, (p3, p4))),
            context=HUMAN,
        )
    return service.get_tournament(), division_id, ids


def _started_round(
    service: TournamentService,
    *,
    planned_rounds: int = 2,
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    _, division_id, ids = _draft_round(service, planned_rounds=planned_rounds)
    service.start_round(division_id, 1, context=HUMAN)
    return service.get_tournament(), division_id, ids


def _round_with_game(
    service: TournamentService,
    *,
    planned_rounds: int = 2,
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    _, division_id, ids = _started_round(service, planned_rounds=planned_rounds)
    service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    return service.get_tournament(), division_id, ids


def _round_with_no_show(
    service: TournamentService,
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    _, division_id, ids = _started_round(service)
    service.record_no_show(division_id, 1, 1, ids[1], context=HUMAN)
    return service.get_tournament(), division_id, ids


def _complete_ready(
    service: TournamentService,
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    _, division_id, ids = _started_round(service, planned_rounds=1)
    service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 360, 340, context=HUMAN)
    return service.get_tournament(), division_id, ids


def _scenario_create_tournament(service: TournamentService) -> object:
    del service
    return CreateTournamentInput(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=2,
        default_bye_spread=100,
        default_forfeit_spread=-100,
    )


def _sample_plan() -> TournamentPlan:
    return TournamentPlan(
        name="Planned Spring Open",
        planned_rounds=2,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=(
            PlanPlayer("alice", PlanPlayerDetails("Alice", rating=1800)),
            PlanPlayer("bob", PlanPlayerDetails("Bob", rating=1700)),
            PlanPlayer("cara", PlanPlayerDetails("Cara", rating=1600)),
        ),
        grouping=ExplicitGroupingConfig(
            divisions=(ExplicitDivisionConfig("open", "Open", ("alice", "bob", "cara")),)
        ),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector(ranges=(RoundRange(1, 2),)),
                    strategy=PLAN_ROUND_ROBIN_STRATEGY,
                    options=PlanRoundRobinOptions(),
                ),
            )
        ),
    )


def _scenario_prepare_tournament(service: TournamentService) -> object:
    del service
    return PrepareTournamentInput(plan=_sample_plan())


def _scenario_reconfigure_tournament(service: TournamentService) -> object:
    _populated(service)
    return ReconfigureTournamentInput(name="Autumn Open", planned_rounds=3)


def _scenario_add_division(service: TournamentService) -> object:
    _create(service)
    return AddDivisionInput(name="Open")


def _scenario_rename_division(service: TournamentService) -> object:
    tournament, division_id, _ = _populated(service)
    del tournament
    return RenameDivisionInput(division_id=division_id, name="Premier")


def _scenario_remove_division(service: TournamentService) -> object:
    _create(service)
    service.add_division("Open", context=HUMAN)
    service.add_division("Intermediate", context=HUMAN)
    return RemoveDivisionInput(
        division_id=_division_named(service.get_tournament(), "Intermediate").id
    )


def _scenario_reorder_divisions(service: TournamentService) -> object:
    _create(service)
    service.add_division("Open", context=HUMAN)
    service.add_division("Intermediate", context=HUMAN)
    tournament = service.get_tournament()
    return ReorderDivisionsInput(
        division_ids=tuple(division.id for division in reversed(tournament.divisions))
    )


def _scenario_add_player(service: TournamentService) -> object:
    _, division_id, _ = _populated(service)
    return AddPlayerInput(
        division_id=division_id,
        details=confirmed_player("Erin", "W9", 1600, "NZL"),
    )


def _scenario_add_wespa_player(service: TournamentService) -> object:
    _, division_id, _ = _populated(service)
    return AddWespaPlayerInput(
        division_id=division_id,
        record=WespaPlayerRecord(
            "4040",
            "Erin",
            "NZL",
            1600,
            "https://wespa-api.example/v2/player/4040",
        ),
        retrieved_at=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
        display_number=9,
    )


def _scenario_update_player(service: TournamentService) -> object:
    tournament, _, _ = _populated(service)
    return UpdatePlayerInput(
        player_id=_player_named(tournament, "Alice").id,
        details=confirmed_player("Alice Smith", "W1", 1850, "CAN"),
    )


def _scenario_apply_wespa_player_record(service: TournamentService) -> object:
    tournament, _, _ = _populated(service)
    return ApplyWespaPlayerRecordInput(
        player_id=_player_named(tournament, "Alice").id,
        record=WespaPlayerRecord(
            "3039",
            "Alice Smith",
            "USA",
            1777,
            "https://wespa-api.example/v2/player/3039",
        ),
        retrieved_at=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )


def _scenario_mark_player_new_unrated(service: TournamentService) -> object:
    tournament, _, _ = _populated(service)
    return MarkPlayerNewUnratedInput(
        player_id=_player_named(tournament, "Alice").id,
    )


def _scenario_move_player(service: TournamentService) -> object:
    tournament, _, _ = _populated(service, players=("Alice",))
    tournament = service.add_division("Intermediate", context=HUMAN)
    intermediate_id = _division_named(tournament, "Intermediate").id
    return MovePlayerInput(
        player_id=_player_named(tournament, "Alice").id,
        target_division_id=intermediate_id,
        display_number=None,
    )


def _scenario_renumber_player(service: TournamentService) -> object:
    tournament, _, _ = _populated(service)
    return RenumberPlayerInput(
        player_id=_player_named(tournament, "Bob").id,
        display_number=5,
    )


def _scenario_assign_player_board(service: TournamentService) -> object:
    tournament, _, _ = _populated(service)
    return AssignPlayerBoardInput(
        player_id=_player_named(tournament, "Alice").id,
        board_number=4,
    )


def _scenario_clear_player_board(service: TournamentService) -> object:
    tournament, _, _ = _populated(service)
    alice = _player_named(tournament, "Alice")
    service.assign_player_board(alice.id, 4, context=HUMAN)
    return ClearPlayerBoardInput(player_id=alice.id)


def _scenario_remove_player(service: TournamentService) -> object:
    tournament, _, _ = _populated(service)
    return RemovePlayerInput(player_id=_player_named(tournament, "Cara").id)


def _scenario_start_tournament(service: TournamentService) -> object:
    _populated(service)
    return StartTournamentInput()


def _scenario_complete_tournament(service: TournamentService) -> object:
    _complete_ready(service)
    return CompleteTournamentInput()


def _scenario_reopen_tournament(service: TournamentService) -> object:
    _complete_ready(service)
    service.complete_tournament(context=HUMAN)
    return ReopenTournamentInput()


def _scenario_withdraw_player(service: TournamentService) -> object:
    tournament, _, ids = _started_round(service)
    del tournament
    return WithdrawPlayerInput(player_id=ids[0], opponents_get_bye=True)


def _scenario_reinstate_player(service: TournamentService) -> object:
    _, _, ids = _started(service)
    service.withdraw_player(ids[0], context=HUMAN)
    return ReinstatePlayerInput(player_id=ids[0])


def _scenario_create_round(service: TournamentService) -> object:
    _, division_id, _ = _started(service)
    return CreateRoundInput(division_id=division_id)


def _scenario_set_draft_round(service: TournamentService) -> object:
    _, division_id, ids = _draft_round(service, with_boards=False)
    p1, p2, p3, p4 = ids
    return SetDraftRoundInput(
        division_id=division_id,
        round_number=1,
        boards=(Board(1, (p1, p2)), Board(2, (p3, p4))),
    )


def _scenario_pair_round(service: TournamentService) -> object:
    _, division_id, _ = _draft_round(service, with_boards=False)
    return PairRoundInput(
        division_id=division_id,
        round_number=1,
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
        seed=None,
    )


def _scenario_add_draft_board(service: TournamentService) -> object:
    _, division_id, ids = _draft_round(service, with_boards=False)
    p1, p2, _, _ = ids
    return AddDraftBoardInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        player_1_id=p1,
        player_2_id=p2,
        first_player_id=p1,
    )


def _scenario_remove_draft_board(service: TournamentService) -> object:
    _, division_id, _ = _draft_round(service)
    return RemoveDraftBoardInput(division_id=division_id, round_number=1, board_number=1)


def _scenario_set_draft_board_players(service: TournamentService) -> object:
    _, division_id, ids = _draft_round(service, with_boards=False)
    p1, p2, p3, p4 = ids
    service.set_draft_round(division_id, 1, (Board(1, (p1, p2)),), context=HUMAN)
    return SetDraftBoardPlayersInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        player_1_id=p3,
        player_2_id=p4,
    )


def _scenario_set_draft_board_number(service: TournamentService) -> object:
    _, division_id, ids = _draft_round(service, with_boards=False)
    p1, p2, _, _ = ids
    service.set_draft_round(division_id, 1, (Board(1, (p1, p2)),), context=HUMAN)
    return SetDraftBoardNumberInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        new_board_number=2,
    )


def _scenario_set_draft_board_first_player(service: TournamentService) -> object:
    _, division_id, ids = _draft_round(service, with_boards=False)
    p1, p2, _, _ = ids
    service.set_draft_round(division_id, 1, (Board(1, (p1, p2)),), context=HUMAN)
    return SetDraftBoardFirstPlayerInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        first_player_id=p2,
    )


def _scenario_add_draft_standalone_outcome(service: TournamentService) -> object:
    _, division_id, ids = _draft_round(service, with_boards=False)
    return AddDraftStandaloneOutcomeInput(
        division_id=division_id,
        round_number=1,
        player_id=ids[0],
        kind=StandaloneOutcomeKind.BYE,
        spread=None,
    )


def _scenario_remove_draft_standalone_outcome(service: TournamentService) -> object:
    _, division_id, ids = _draft_round(service, with_boards=False)
    p1 = ids[0]
    service.set_draft_round(
        division_id,
        1,
        (),
        (StandaloneOutcome(p1, StandaloneOutcomeKind.BYE, 100),),
        context=HUMAN,
    )
    return RemoveDraftStandaloneOutcomeInput(
        division_id=division_id,
        round_number=1,
        player_id=p1,
    )


def _scenario_start_round(service: TournamentService) -> object:
    _, division_id, _ = _draft_round(service)
    return StartRoundInput(division_id=division_id, round_number=1)


def _scenario_record_game_result(service: TournamentService) -> object:
    _, division_id, _ = _started_round(service)
    return RecordGameResultInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        score_1=400,
        score_2=350,
    )


def _scenario_record_no_show(service: TournamentService) -> object:
    _, division_id, ids = _started_round(service)
    return RecordNoShowInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        absent_player_id=ids[1],
    )


def _scenario_correct_game_result(service: TournamentService) -> object:
    _, division_id, _ = _round_with_game(service)
    return CorrectGameResultInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        score_1=425,
        score_2=375,
    )


def _scenario_correct_bye_forfeit_spread(service: TournamentService) -> object:
    _, division_id, _ = _round_with_no_show(service)
    return CorrectByeForfeitSpreadInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        bye_spread=80,
        forfeit_spread=None,
    )


def _scenario_correct_standalone_outcome_spread(service: TournamentService) -> object:
    _, division_id, ids = _started(service)
    p1, p2, p3, p4 = ids
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)),),
        (
            StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 100),
            StandaloneOutcome(p4, StandaloneOutcomeKind.FORFEIT, -100),
        ),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    return CorrectStandaloneOutcomeSpreadInput(
        division_id=division_id,
        round_number=1,
        player_id=p3,
        spread=90,
    )


def _scenario_repair_round(service: TournamentService) -> object:
    _, division_id, ids = _started_round(service)
    p1, p2, p3, p4 = ids
    return RepairRoundInput(
        division_id=division_id,
        round_number=1,
        boards=(Board(1, (p1, p3)), Board(2, (p2, p4))),
    )


def _scenario_record_make_up_game(service: TournamentService) -> object:
    _, division_id, _ = _round_with_no_show(service)
    return RecordMakeUpGameInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        score_1=420,
        score_2=380,
    )


def _scenario_convert_game_to_bye_forfeit(service: TournamentService) -> object:
    _, division_id, ids = _round_with_game(service)
    return ConvertGameToByeForfeitInput(
        division_id=division_id,
        round_number=1,
        board_number=1,
        forfeiting_player_id=ids[1],
    )


SCENARIOS: dict[str, Callable[[TournamentService], object]] = {
    "add_division": _scenario_add_division,
    "add_draft_board": _scenario_add_draft_board,
    "add_draft_standalone_outcome": _scenario_add_draft_standalone_outcome,
    "add_player": _scenario_add_player,
    "add_wespa_player": _scenario_add_wespa_player,
    "apply_wespa_player_record": _scenario_apply_wespa_player_record,
    "assign_player_board": _scenario_assign_player_board,
    "clear_player_board": _scenario_clear_player_board,
    "complete_tournament": _scenario_complete_tournament,
    "convert_game_to_bye_forfeit": _scenario_convert_game_to_bye_forfeit,
    "correct_bye_forfeit_spread": _scenario_correct_bye_forfeit_spread,
    "correct_game_result": _scenario_correct_game_result,
    "correct_standalone_outcome_spread": _scenario_correct_standalone_outcome_spread,
    "create_round": _scenario_create_round,
    "create_tournament": _scenario_create_tournament,
    "mark_player_new_unrated": _scenario_mark_player_new_unrated,
    "move_player": _scenario_move_player,
    "pair_round": _scenario_pair_round,
    "record_game_result": _scenario_record_game_result,
    "record_make_up_game": _scenario_record_make_up_game,
    "record_no_show": _scenario_record_no_show,
    "prepare_tournament": _scenario_prepare_tournament,
    "reconfigure_tournament": _scenario_reconfigure_tournament,
    "reinstate_player": _scenario_reinstate_player,
    "remove_division": _scenario_remove_division,
    "remove_draft_board": _scenario_remove_draft_board,
    "remove_draft_standalone_outcome": _scenario_remove_draft_standalone_outcome,
    "remove_player": _scenario_remove_player,
    "rename_division": _scenario_rename_division,
    "renumber_player": _scenario_renumber_player,
    "reopen_tournament": _scenario_reopen_tournament,
    "reorder_divisions": _scenario_reorder_divisions,
    "repair_round": _scenario_repair_round,
    "set_draft_board_first_player": _scenario_set_draft_board_first_player,
    "set_draft_board_number": _scenario_set_draft_board_number,
    "set_draft_board_players": _scenario_set_draft_board_players,
    "set_draft_round": _scenario_set_draft_round,
    "start_round": _scenario_start_round,
    "start_tournament": _scenario_start_tournament,
    "update_player": _scenario_update_player,
    "withdraw_player": _scenario_withdraw_player,
}

MUTATION_NAMES = tuple(
    entry.name for entry in OPERATION_REGISTRY if entry.kind is OperationKind.MUTATION
)


def _input_kwargs(arguments: object) -> dict[str, object]:
    assert dataclasses.is_dataclass(arguments)
    return {field.name: getattr(arguments, field.name) for field in dataclasses.fields(arguments)}


def _invoke_direct(service: TournamentService, operation: str, arguments: object) -> Tournament:
    method = typing.cast(Callable[..., Tournament], getattr(service, operation))
    return method(**_input_kwargs(arguments), context=HUMAN)


def _current_or_none(service: TournamentService) -> Tournament | None:
    try:
        return service.get_tournament()
    except TournamentNotFoundError:
        return None


def _history_or_empty(service: TournamentService) -> tuple[object, ...]:
    try:
        return service.audit_history()
    except TournamentNotFoundError:
        return ()


def test_scenarios_cover_every_registered_mutation() -> None:
    assert len(MUTATION_NAMES) == 41
    assert set(SCENARIOS) == set(MUTATION_NAMES)


@pytest.mark.parametrize("operation", MUTATION_NAMES)
def test_preview_matches_direct_execution_and_has_no_side_effects(
    operation: str,
) -> None:
    preview_service, _, preview_clock, _ = _new_service()
    preview_arguments = SCENARIOS[operation](preview_service)
    base = _current_or_none(preview_service)
    history_before = _history_or_empty(preview_service)
    clock_before = preview_clock.calls

    dispatcher = OperationDispatcher(preview_service)
    plan = dispatcher.preview(operation, preview_arguments)

    entry = get_operation(operation)
    assert isinstance(plan, MutationPlan)
    assert plan.operation == operation
    assert plan.audit_operation == entry.audit_operation
    assert plan.confirmation_policy == entry.confirmation_policy
    assert plan.details == plan.change_details
    if base is None:
        assert plan.is_initial
        assert plan.base_state_version is None
        assert plan.base_tournament_id is None
        assert plan.target.state_version == plan.target_state_version == 1
    else:
        assert not plan.is_initial
        assert plan.base_state_version == base.state_version
        assert plan.base_tournament_id == base.id == plan.target.id
        assert plan.target.state_version == plan.target_state_version == (base.state_version + 1)

    # Preview itself is side-effect-free.
    assert preview_clock.calls == clock_before
    assert _current_or_none(preview_service) == base
    assert _history_or_empty(preview_service) == history_before

    direct_service, _, _, _ = _new_service()
    direct_arguments = SCENARIOS[operation](direct_service)
    direct_result = _invoke_direct(direct_service, operation, direct_arguments)

    assert direct_result == plan.target
    direct_history = direct_service.audit_history()
    assert direct_history[:-1] == history_before
    direct_entry = direct_history[-1]
    assert direct_entry.version == plan.target_state_version
    assert direct_entry.operation == plan.audit_operation
    assert direct_entry.actor == HUMAN.actor
    assert direct_entry.source is HUMAN.source
    assert direct_entry.details == plan.details

    # Applying the stored plan commits exactly that previewed transition.
    applied = dispatcher.apply(plan, HUMAN)
    assert applied == plan.target
    assert preview_service.get_tournament() == plan.target
    applied_history = preview_service.audit_history()
    assert applied_history == direct_history


def test_preview_allocates_ids_once_and_apply_reuses_them() -> None:
    service, _, _, generator = _new_service()
    dispatcher = OperationDispatcher(service)

    create_plan = dispatcher.preview(
        "create_tournament",
        CreateTournamentInput(name="Spring Open", ruleset=RULESET, planned_rounds=2),
    )
    assert generator.tournament_ids == 1
    assert dispatcher.apply(create_plan, HUMAN) == create_plan.target
    assert generator.tournament_ids == 1

    division_plan = dispatcher.preview("add_division", AddDivisionInput(name="Open"))
    assert generator.division_ids == 1
    new_division_id = division_plan.target.divisions[-1].id
    assert division_plan.details == (
        ("division_id", str(new_division_id)),
        ("name", "Open"),
    )
    assert dispatcher.apply(division_plan, HUMAN) == division_plan.target
    assert generator.division_ids == 1
    assert service.get_tournament().divisions[-1].id == new_division_id

    player_plan = dispatcher.preview(
        "add_player",
        AddPlayerInput(
            division_id=new_division_id,
            details=confirmed_player("Alice", "W1", 1800, "USA"),
        ),
    )
    assert generator.player_ids == 1
    new_player_id = player_plan.target.divisions[0].players[0].id
    assert player_plan.details[1] == ("player_id", str(new_player_id))
    assert dispatcher.apply(player_plan, HUMAN) == player_plan.target
    assert generator.player_ids == 1
    assert service.get_tournament().divisions[0].players[0].id == new_player_id


def test_stale_plan_is_rejected_without_writes_or_clock_reads() -> None:
    service, _, clock, _ = _new_service()
    _populated(service)
    dispatcher = OperationDispatcher(service)
    plan = dispatcher.preview(
        "reconfigure_tournament", ReconfigureTournamentInput(name="Planned Name")
    )

    service.reconfigure_tournament(name="Concurrent Name", context=HUMAN)
    current = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    with pytest.raises(StaleStateError) as error:
        dispatcher.apply(plan, HUMAN)

    assert error.value.expected_version == plan.base_state_version
    assert error.value.actual_version == current.state_version
    assert service.get_tournament() == current
    assert service.audit_history() == history
    assert clock.calls == clock_before


def test_stale_create_plan_is_rejected_without_writes_or_clock_reads() -> None:
    service, _, clock, _ = _new_service()
    dispatcher = OperationDispatcher(service)
    plan = dispatcher.preview(
        "create_tournament",
        CreateTournamentInput(name="Planned Open", ruleset=RULESET, planned_rounds=2),
    )
    created = _create(service)
    history = service.audit_history()
    clock_before = clock.calls

    with pytest.raises(TournamentAlreadyExistsError):
        dispatcher.apply(plan, HUMAN)

    assert service.get_tournament() == created
    assert service.audit_history() == history
    assert clock.calls == clock_before


def test_query_dispatch_matches_service_without_side_effects() -> None:
    service, _, clock, _ = _new_service()
    _, division_id, _ = _round_with_game(service)
    dispatcher = OperationDispatcher(service)
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    queries: tuple[tuple[str, object, object], ...] = (
        ("get_tournament", GetTournamentInput(), service.get_tournament()),
        ("audit_history", AuditHistoryInput(), service.audit_history()),
        (
            "get_division_rounds",
            GetDivisionRoundsInput(division_id=division_id),
            service.get_division_rounds(division_id),
        ),
        (
            "get_round",
            GetRoundInput(division_id=division_id, round_number=1),
            service.get_round(division_id, 1),
        ),
        (
            "get_division_standings",
            GetDivisionStandingsInput(division_id=division_id),
            service.get_division_standings(division_id),
        ),
        (
            "get_tournament_plan",
            GetTournamentPlanInput(),
            service.get_tournament_plan(),
        ),
    )
    for operation, arguments, expected in queries:
        assert dispatcher.query(operation, arguments) == expected
        assert service.get_tournament() == snapshot
        assert service.audit_history() == history
        assert clock.calls == clock_before


def test_registry_dispatch_rejects_unknown_operations_and_bad_input_contracts() -> None:
    service, _, clock, _ = _new_service()
    _populated(service)
    dispatcher = OperationDispatcher(service)
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    with pytest.raises(UnknownOperationError) as unknown_preview:
        dispatcher.preview("not_an_operation", GetTournamentInput())
    assert unknown_preview.value.name == "not_an_operation"

    with pytest.raises(UnknownOperationError):
        dispatcher.query("not_an_operation", GetTournamentInput())

    with pytest.raises(InvalidOperationInputError) as wrong_preview_type:
        dispatcher.preview(
            "add_division",
            AddPlayerInput(
                division_id=snapshot.divisions[0].id,
                details=confirmed_player("Alice"),
            ),
        )
    assert wrong_preview_type.value.operation == "add_division"

    with pytest.raises(InvalidOperationInputError):
        dispatcher.preview("get_tournament", GetTournamentInput())

    with pytest.raises(InvalidOperationInputError):
        dispatcher.query("add_division", AddDivisionInput(name="Open"))

    with pytest.raises(InvalidOperationInputError) as wrong_query_type:
        dispatcher.query("get_round", GetTournamentInput())
    assert wrong_query_type.value.operation == "get_round"

    malformed_division = AddDivisionInput(name=123)  # type: ignore[arg-type]
    with pytest.raises(InvalidOperationInputError) as malformed:
        dispatcher.preview("add_division", malformed_division)
    assert malformed.value.field == "name"

    malformed_list: ReorderDivisionsInput = ReorderDivisionsInput(
        division_ids=[snapshot.divisions[0].id]  # type: ignore[arg-type]
    )
    with pytest.raises(InvalidOperationInputError) as malformed_tuple:
        dispatcher.preview("reorder_divisions", malformed_list)
    assert malformed_tuple.value.field == "division_ids"

    bad_round = GetRoundInput(
        division_id="not-a-division-id",  # type: ignore[arg-type]
        round_number=1,
    )
    with pytest.raises(InvalidOperationInputError) as nested:
        dispatcher.query("get_round", bad_round)
    assert nested.value.field == "division_id"

    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before


def _failure_scenarios() -> dict[
    str, tuple[Callable[[TournamentService], object], type[Exception]]
]:
    def create_duplicate(service: TournamentService) -> object:
        _create(service)
        return CreateTournamentInput(name="Second Open", ruleset=RULESET, planned_rounds=2)

    def reconfigure_nothing(service: TournamentService) -> object:
        _populated(service)
        return ReconfigureTournamentInput()

    def add_division_duplicate(service: TournamentService) -> object:
        _populated(service)
        return AddDivisionInput(name=" open ")

    def add_player_duplicate_number(service: TournamentService) -> object:
        _, division_id, _ = _populated(service)
        return AddPlayerInput(
            division_id=division_id,
            details=confirmed_player("Erin"),
            display_number=1,
        )

    def move_missing_player(service: TournamentService) -> object:
        _, division_id, _ = _populated(service)
        return MovePlayerInput(
            player_id=PlayerId(UUID(int=9999)),
            target_division_id=division_id,
        )

    def add_player_missing_division(service: TournamentService) -> object:
        _populated(service)
        return AddPlayerInput(
            division_id=DivisionId(UUID(int=9999)),
            details=confirmed_player("Erin"),
        )

    def start_not_ready(service: TournamentService) -> object:
        _create(service)
        service.add_division("Open", context=HUMAN)
        return StartTournamentInput()

    def roster_after_start(service: TournamentService) -> object:
        _, division_id, _ = _started(service)
        return AddPlayerInput(
            division_id=division_id,
            details=confirmed_player("Erin"),
        )

    def start_round_not_ready(service: TournamentService) -> object:
        _, division_id, ids = _draft_round(service, with_boards=False)
        del ids
        return StartRoundInput(division_id=division_id, round_number=1)

    def pair_invalid_manual(service: TournamentService) -> object:
        _, division_id, _ = _draft_round(service, with_boards=False)
        return PairRoundInput(
            division_id=division_id,
            round_number=1,
            strategy=ROUND_ROBIN_STRATEGY,
            options=ManualOptions(),
            seed=None,
        )

    def record_missing_board(service: TournamentService) -> object:
        _, division_id, _ = _started_round(service)
        return RecordGameResultInput(
            division_id=division_id,
            round_number=1,
            board_number=99,
            score_1=400,
            score_2=350,
        )

    def withdraw_already_withdrawn(service: TournamentService) -> object:
        _, _, ids = _started(service)
        service.withdraw_player(ids[0], context=HUMAN)
        return WithdrawPlayerInput(player_id=ids[0])

    def complete_too_early(service: TournamentService) -> object:
        _, _, _ = _started_round(service)
        return CompleteTournamentInput()

    def reopen_in_progress(service: TournamentService) -> object:
        _started(service)
        return ReopenTournamentInput()

    def update_missing_player(service: TournamentService) -> object:
        _populated(service)
        return UpdatePlayerInput(
            player_id=PlayerId(UUID(int=9999)),
            details=confirmed_player("Ghost"),
        )

    return {
        "create_duplicate": (create_duplicate, TournamentAlreadyExistsError),
        "reconfigure_nothing": (reconfigure_nothing, InvalidValueError),
        "add_division_duplicate": (add_division_duplicate, DuplicateError),
        "add_player_duplicate_number": (
            add_player_duplicate_number,
            DuplicateError,
        ),
        "move_missing_player": (move_missing_player, PlayerNotFoundError),
        "add_player_missing_division": (
            add_player_missing_division,
            DivisionNotFoundError,
        ),
        "start_not_ready": (start_not_ready, TournamentNotReadyError),
        "roster_after_start": (roster_after_start, TournamentNotInSetupError),
        "start_round_not_ready": (start_round_not_ready, RoundNotReadyError),
        "pair_invalid_manual": (pair_invalid_manual, PairingError),
        "record_missing_board": (record_missing_board, BoardNotFoundError),
        "withdraw_already_withdrawn": (
            withdraw_already_withdrawn,
            PlayerStatusError,
        ),
        "complete_too_early": (complete_too_early, TournamentNotCompletableError),
        "reopen_in_progress": (reopen_in_progress, InvalidTransitionError),
        "update_missing_player": (update_missing_player, PlayerNotFoundError),
    }


@pytest.mark.parametrize("failure_name", sorted(_failure_scenarios()))
def test_preview_and_direct_fail_with_same_typed_error_and_no_writes(
    failure_name: str,
) -> None:
    setup, expected_error = _failure_scenarios()[failure_name]
    operation = {
        "create_duplicate": "create_tournament",
        "reconfigure_nothing": "reconfigure_tournament",
        "add_division_duplicate": "add_division",
        "add_player_duplicate_number": "add_player",
        "move_missing_player": "move_player",
        "add_player_missing_division": "add_player",
        "start_not_ready": "start_tournament",
        "roster_after_start": "add_player",
        "start_round_not_ready": "start_round",
        "pair_invalid_manual": "pair_round",
        "record_missing_board": "record_game_result",
        "withdraw_already_withdrawn": "withdraw_player",
        "complete_too_early": "complete_tournament",
        "reopen_in_progress": "reopen_tournament",
        "update_missing_player": "update_player",
    }[failure_name]

    service, _, clock, _ = _new_service()
    arguments = setup(service)
    snapshot = _current_or_none(service)
    history = _history_or_empty(service)
    clock_before = clock.calls

    with pytest.raises(expected_error) as preview_error:
        OperationDispatcher(service).preview(operation, arguments)

    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before

    direct_service, _, _, _ = _new_service()
    direct_arguments = setup(direct_service)
    with pytest.raises(expected_error) as direct_error:
        _invoke_direct(direct_service, operation, direct_arguments)

    assert type(preview_error.value) is type(direct_error.value)
    assert str(preview_error.value) == str(direct_error.value)
    assert direct_service.get_tournament() == snapshot
    assert direct_service.audit_history() == history
