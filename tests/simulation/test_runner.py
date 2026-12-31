from collections.abc import Callable
from pathlib import Path

import pytest

from dornkirk.application import (
    AutoConfirmHandler,
    ChangeSource,
    ConfirmationDecision,
    ConfirmationPolicy,
    InMemoryTournamentRepository,
    ProposalPreview,
    TournamentNotFoundError,
    TournamentService,
)
from dornkirk.domain import (
    GameOutcome,
    RoundStatus,
    TournamentStatus,
)
from dornkirk.pairing import DiagnosticCode
from dornkirk.simulation import (
    SIMULATION_ACTOR,
    DeterministicClock,
    DeterministicIdGenerator,
    InvariantCode,
    InvariantViolation,
    PairingSeedSource,
    SimulationPhase,
    SimulationResultSource,
    SimulationRunner,
    SimulationRunStatus,
    SimulationScenario,
    check_tournament_invariants,
    derive_dummy_seed,
    derive_pairing_seed,
    rating_influence_basis_points,
    run_simulation,
)
from dornkirk.simulation.scenario import DummyResultOptions, ScriptedResult
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    FutureStrategyOptions,
    ManualBoard,
    ManualOptions,
    PlanPlayer,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    SeededRandomOptions,
    StrategyOptions,
    StrategyRef,
    TournamentPlan,
    plan_digest,
)
from dornkirk.tournament_plan import PlayerDetails as PlanPlayerDetails
from dornkirk.tournament_plan import RulesetRef as PlanRulesetRef


def _player(key: str, rating: int | None) -> PlanPlayer:
    return PlanPlayer(key, PlanPlayerDetails(key.upper(), rating=rating))


def _one_division_plan(
    *,
    keys: tuple[str, ...] = ("a", "b", "c", "d"),
    planned_rounds: int = 1,
    strategy: StrategyRef,
    options: StrategyOptions,
    ratings: tuple[int | None, ...] | None = None,
) -> TournamentPlan:
    rating_values = (
        tuple(1800 - index * 100 for index in range(len(keys))) if ratings is None else ratings
    )
    players = tuple(_player(key, rating) for key, rating in zip(keys, rating_values, strict=True))
    return TournamentPlan(
        name="Simulation Open",
        planned_rounds=planned_rounds,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=players,
        grouping=ExplicitGroupingConfig(divisions=(ExplicitDivisionConfig("open", "Open", keys),)),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector.every_round(),
                    strategy=strategy,
                    options=options,
                ),
            )
        ),
    )


def _multi_policy_plan() -> TournamentPlan:
    players = (
        _player("o1", 1900),
        _player("o2", 1750),
        _player("o3", 1600),
        _player("o4", 1450),
        _player("m1", 1800),
        _player("m2", 1650),
        _player("m3", 1500),
        _player("n1", 1550),
        _player("n2", 1500),
        _player("n3", 1450),
    )
    manual_round_1 = ManualOptions(
        boards=(ManualBoard(players=("m1", "m2"), first_player="m1"),),
        byes=("m3",),
    )
    manual_round_2 = ManualOptions(
        boards=(ManualBoard(players=("m3", "m1"), first_player="m3"),),
        byes=("m2",),
    )
    schedule = ScheduleConfig(
        entries=(
            ScheduleEntry(
                division_key="open",
                rounds=RoundSelector.every_round(),
                strategy=SEEDED_RANDOM_STRATEGY,
                options=SeededRandomOptions(seed=None),
            ),
            ScheduleEntry(
                division_key="intermediate",
                rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                strategy=MANUAL_STRATEGY,
                options=manual_round_1,
            ),
            ScheduleEntry(
                division_key="intermediate",
                rounds=RoundSelector(ranges=(RoundRange(2, 2),)),
                strategy=MANUAL_STRATEGY,
                options=manual_round_2,
            ),
            ScheduleEntry(
                division_key="novice",
                rounds=RoundSelector.every_round(),
                strategy=ROUND_ROBIN_STRATEGY,
                options=RoundRobinOptions(),
            ),
        )
    )
    return TournamentPlan(
        name="Simulation Lab Open",
        planned_rounds=2,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=players,
        grouping=ExplicitGroupingConfig(
            divisions=(
                ExplicitDivisionConfig("open", "Open", ("o1", "o2", "o3", "o4")),
                ExplicitDivisionConfig("intermediate", "Intermediate", ("m1", "m2", "m3")),
                ExplicitDivisionConfig("novice", "Novice", ("n1", "n2", "n3")),
            )
        ),
        schedule=schedule,
    )


def _multi_scenario() -> SimulationScenario:
    return SimulationScenario(
        master_seed=20260501,
        dummy_results=DummyResultOptions(rating_influence=0.35),
        scripted_results=(
            ScriptedResult(
                "intermediate",
                1,
                1,
                450,
                -20,
                players=("m2", "m1"),
            ),
            ScriptedResult("intermediate", 2, 1, 300, 300),
        ),
    )


def test_end_to_end_multi_policy_sqlite_run_and_determinism(tmp_path: Path) -> None:
    plan = _multi_policy_plan()
    scenario = _multi_scenario()
    path = tmp_path / "multi.db"

    first = run_simulation(plan, scenario, database_path=path)
    assert first.ok
    assert first.status is SimulationRunStatus.COMPLETED
    assert first.failures == ()
    assert first.invariant_violations == ()
    assert first.master_seed == scenario.master_seed
    assert first.plan == plan
    assert first.plan_digest == plan_digest(plan)
    assert first.tournament is not None
    tournament = first.tournament
    assert tournament.status is TournamentStatus.COMPLETED
    assert [division.name for division in tournament.divisions] == [
        "Open",
        "Intermediate",
        "Novice",
    ]
    for division in tournament.divisions:
        assert len(division.rounds) == 2
        assert [round_.number for round_ in division.rounds] == [1, 2]
        assert all(round_.status is RoundStatus.COMPLETED for round_ in division.rounds)
        assert all(round_.pairing_provenance is not None for round_ in division.rounds)

    prepared = tournament.prepared_plan
    assert prepared is not None
    ids = prepared.player_ids_by_key
    open_division, intermediate, novice = tournament.divisions

    assert len(open_division.rounds[0].boards) == 2
    assert open_division.rounds[0].standalone_outcomes == ()
    assert open_division.rounds[1].standalone_outcomes == ()

    manual_round_1 = intermediate.rounds[0]
    assert manual_round_1.boards[0].players == (ids["m1"], ids["m2"])
    assert manual_round_1.boards[0].first_player_id == ids["m1"]
    assert [outcome.player_id for outcome in manual_round_1.standalone_outcomes] == [ids["m3"]]
    assert manual_round_1.standalone_outcomes[0].kind.value == "bye"
    manual_round_2 = intermediate.rounds[1]
    assert manual_round_2.boards[0].players == (ids["m3"], ids["m1"])
    assert manual_round_2.boards[0].first_player_id == ids["m3"]
    assert [outcome.player_id for outcome in manual_round_2.standalone_outcomes] == [ids["m2"]]

    for round_ in novice.rounds:
        assert len(round_.boards) == 1
        assert len(round_.standalone_outcomes) == 1
        assert len(round_.participants or ()) == 3
        covered = set(round_.entry_player_ids)
        assert covered == {ids["n1"], ids["n2"], ids["n3"]}

    # Scripted results take precedence and honor optional players orientation.
    scripted_1 = intermediate.rounds[0].boards[0].outcome
    assert isinstance(scripted_1, GameOutcome)
    assert (scripted_1.score_1, scripted_1.score_2) == (-20, 450)
    scripted_2 = intermediate.rounds[1].boards[0].outcome
    assert isinstance(scripted_2, GameOutcome)
    assert (scripted_2.score_1, scripted_2.score_2) == (300, 300)
    scripted_results = [
        item for item in first.game_results if item.source is SimulationResultSource.SCRIPTED
    ]
    assert len(scripted_results) == 2
    assert all(item.seed is None for item in scripted_results)
    assert len(first.dummy_inputs) == 6
    assert len(first.game_results) == 8
    assert all(
        item.source is SimulationResultSource.DUMMY
        for item in first.game_results
        if item.source is not SimulationResultSource.SCRIPTED
    )
    assert all(item.rating_influence == 0.35 for item in first.dummy_inputs)
    assert rating_influence_basis_points(0.35) == 3500
    for dummy_input, game_result in zip(
        first.dummy_inputs,
        [item for item in first.game_results if item.source is SimulationResultSource.DUMMY],
        strict=True,
    ):
        assert dummy_input.derived_seed == derive_dummy_seed(
            scenario.master_seed,
            division_key=dummy_input.division_key,
            round_number=dummy_input.round_number,
            board_number=dummy_input.board_number,
            player_1_id=dummy_input.player_1_id,
            player_2_id=dummy_input.player_2_id,
        )
        assert game_result.seed == dummy_input.derived_seed

    # Derived pairing seeds are recorded and used for seeded-random open.
    assert len(first.pairing_seeds) == 2
    assert [record.round_number for record in first.pairing_seeds] == [1, 2]
    assert all(record.source is PairingSeedSource.DERIVED for record in first.pairing_seeds)
    assert all(
        record.seed == derive_pairing_seed(scenario.master_seed, "open", record.round_number)
        for record in first.pairing_seeds
    )

    # E6 proposals, deterministic IDs, automated attribution, and audit linkage.
    assert first.executed_proposals[0].operation == "prepare_tournament"
    assert first.executed_proposals[-1].operation == "complete_tournament"
    assert len({item.proposal_id for item in first.executed_proposals}) == len(
        first.executed_proposals
    )
    assert [item.proposal_id for item in first.executed_proposals] == [
        f"sim-proposal-{index:06d}" for index in range(1, len(first.executed_proposals) + 1)
    ]
    deliberate = {
        "mark_player_new_unrated",
        "start_tournament",
        "start_round",
        "complete_tournament",
    }
    for record in first.executed_proposals:
        if record.operation in deliberate:
            assert record.confirmation_policy is ConfirmationPolicy.CONFIRM
        else:
            assert record.confirmation_policy is ConfirmationPolicy.NONE
    assert len(first.audit_history) == len(first.executed_proposals) == tournament.state_version
    assert [entry.version for entry in first.audit_history] == list(
        range(1, tournament.state_version + 1)
    )
    for audit_entry, proposal_record in zip(
        first.audit_history, first.executed_proposals, strict=True
    ):
        assert audit_entry.actor == SIMULATION_ACTOR
        assert audit_entry.source is ChangeSource.AUTOMATED
        assert audit_entry.details_dict()["proposal_id"] == proposal_record.proposal_id
        assert audit_entry.version == proposal_record.state_version
    assert first.audit_history[0].operation == "tournament.prepare"
    assert first.audit_history[-1].operation == "tournament.complete"
    assert any(entry.operation == "round.pair" for entry in first.audit_history)
    assert any(entry.operation == "round.start" for entry in first.audit_history)
    assert any(entry.operation == "result.game.record" for entry in first.audit_history)

    # Standings and bye accounting.
    standings_by_name = {item.division_name: item for item in first.standings}
    assert set(standings_by_name) == {"Open", "Intermediate", "Novice"}
    assert sum(row.byes for row in standings_by_name["Intermediate"].rows) == 2
    assert sum(row.byes for row in standings_by_name["Novice"].rows) == 2
    assert all(
        row.games_played == row.wins + row.draws + row.losses
        for standings in first.standings
        for row in standings.rows
    )

    # Reopen the real SQLite file and verify persisted logical state/audit.
    with SqliteTournamentRepository.open(path) as reopened:
        service = TournamentService(
            reopened,
            clock=DeterministicClock(),
            id_generator=DeterministicIdGenerator(),
        )
        assert service.get_tournament() == first.tournament
        assert service.audit_history() == first.audit_history

    # Two identical fresh runs produce identical logical results in another context.
    second = run_simulation(
        plan,
        scenario,
        repository_factory=InMemoryTournamentRepository,
    )
    assert second.ok
    assert second.plan_digest == first.plan_digest
    assert second.scenario == first.scenario
    assert second.tournament_id == first.tournament_id
    assert second.tournament == first.tournament
    assert second.audit_history == first.audit_history
    assert second.executed_proposals == first.executed_proposals
    assert second.pairing_seeds == first.pairing_seeds
    assert second.dummy_inputs == first.dummy_inputs
    assert second.game_results == first.game_results
    assert second.standings == first.standings
    assert second.invariant_violations == ()
    assert second.failures == ()


def test_fixed_plan_seed_is_respected_and_master_seed_independent_for_pairing() -> None:
    plan = _one_division_plan(
        planned_rounds=2,
        strategy=SEEDED_RANDOM_STRATEGY,
        options=SeededRandomOptions(seed=17),
    )
    first = run_simulation(plan, SimulationScenario(master_seed=1))
    second = run_simulation(plan, SimulationScenario(master_seed=2))
    assert first.ok and second.ok
    assert first.tournament is not None and second.tournament is not None
    for result in (first, second):
        assert [record.seed for record in result.pairing_seeds] == [17, 17]
        assert all(record.source is PairingSeedSource.PLAN for record in result.pairing_seeds)
    first_rounds = first.tournament.divisions[0].rounds
    second_rounds = second.tournament.divisions[0].rounds
    for round_1, round_2 in zip(first_rounds, second_rounds, strict=True):
        assert [board.players for board in round_1.boards] == [
            board.players for board in round_2.boards
        ]
        assert [board.first_player_id for board in round_1.boards] == [
            board.first_player_id for board in round_2.boards
        ]
    # Dummy results still depend on the scenario master seed.
    assert [item.derived_seed for item in first.dummy_inputs] != [
        item.derived_seed for item in second.dummy_inputs
    ]
    assert first.game_results != second.game_results


def test_manual_plan_pairings_are_respected_across_master_seeds() -> None:
    plan = _one_division_plan(
        keys=("a", "b", "c"),
        planned_rounds=1,
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(
            boards=(ManualBoard(players=("a", "b"), first_player="b"),),
            byes=("c",),
        ),
    )
    first = run_simulation(plan, SimulationScenario(master_seed=1))
    second = run_simulation(plan, SimulationScenario(master_seed=99))
    assert first.ok and second.ok
    assert first.tournament is not None and second.tournament is not None
    for result in (first, second):
        tournament = result.tournament
        assert tournament is not None
        prepared = tournament.prepared_plan
        assert prepared is not None
        ids = prepared.player_ids_by_key
        round_ = tournament.divisions[0].rounds[0]
        assert round_.boards[0].players == (ids["a"], ids["b"])
        assert round_.boards[0].first_player_id == ids["b"]
        assert [item.player_id for item in round_.standalone_outcomes] == [ids["c"]]
        assert result.pairing_seeds == ()


def test_different_seed_changes_derived_pairing_seeds_and_dummy_results() -> None:
    plan = _one_division_plan(
        planned_rounds=2,
        strategy=SEEDED_RANDOM_STRATEGY,
        options=SeededRandomOptions(seed=None),
    )
    first = run_simulation(plan, SimulationScenario(master_seed=123))
    second = run_simulation(plan, SimulationScenario(master_seed=124))
    assert first.ok and second.ok
    assert first.pairing_seeds != second.pairing_seeds
    assert first.dummy_inputs != second.dummy_inputs
    assert [item.derived_seed for item in first.dummy_inputs] != [
        item.derived_seed for item in second.dummy_inputs
    ]
    assert first.game_results != second.game_results
    # Same seed reproduces identical results.
    repeat = run_simulation(plan, SimulationScenario(master_seed=123))
    assert repeat.tournament == first.tournament
    assert repeat.game_results == first.game_results


def test_unsupported_future_strategy_reports_structured_pairing_failure() -> None:
    plan = _one_division_plan(
        strategy=StrategyRef("koth", "2"),
        options=FutureStrategyOptions(values={"enabled": True}),
    )
    scenario = SimulationScenario(master_seed=55)
    result = run_simulation(plan, scenario)
    assert result.status is SimulationRunStatus.FAILED
    assert not result.ok
    failure = result.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.PAIRING
    assert failure.operation == "pair_round"
    assert failure.code == DiagnosticCode.UNSUPPORTED_STRATEGY.value
    assert failure.error_type == "dornkirk.application.errors.PairingError"
    assert failure.master_seed == 55
    assert failure.division_key == "open"
    assert failure.round_number == 1
    assert len(failure.diagnostics) == 1
    diagnostic = failure.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNSUPPORTED_STRATEGY
    assert diagnostic.context["strategy"] == "koth"
    assert diagnostic.context["version"] == "2"
    assert failure.context["strategy"] == "koth"
    assert result.invariant_violations == ()
    assert result.tournament is not None
    assert result.tournament.status is TournamentStatus.IN_PROGRESS
    assert len(result.tournament.divisions[0].rounds) == 1
    assert result.tournament.divisions[0].rounds[0].status is RoundStatus.DRAFT
    assert len(result.audit_history) == result.tournament.state_version == 7
    assert [item.operation for item in result.executed_proposals] == [
        "prepare_tournament",
        "mark_player_new_unrated",
        "mark_player_new_unrated",
        "mark_player_new_unrated",
        "mark_player_new_unrated",
        "start_tournament",
        "create_round",
    ]


def test_pairing_failure_preserves_diagnostics_and_stops_without_continuing() -> None:
    plan = _one_division_plan(
        planned_rounds=4,
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
    )
    scenario = SimulationScenario(master_seed=7)
    result = run_simulation(plan, scenario)
    assert result.status is SimulationRunStatus.FAILED
    failure = result.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.PAIRING
    assert failure.operation == "pair_round"
    assert failure.division_key == "open"
    assert failure.round_number == 4
    assert failure.master_seed == 7
    assert len(failure.diagnostics) == 1
    diagnostic = failure.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER
    assert diagnostic.context["round_number"] == 4
    assert diagnostic.context["max_supported_rounds"] == 3
    assert failure.code == DiagnosticCode.UNSUPPORTED_ROUND_NUMBER.value
    assert result.tournament is not None
    assert result.tournament.status is TournamentStatus.IN_PROGRESS
    rounds = result.tournament.divisions[0].rounds
    assert [round_.status for round_ in rounds] == [
        RoundStatus.COMPLETED,
        RoundStatus.COMPLETED,
        RoundStatus.COMPLETED,
        RoundStatus.DRAFT,
    ]
    assert len(result.game_results) == 6
    assert len(result.audit_history) == result.tournament.state_version
    assert all(
        entry.operation != "round.pair" or entry.version < result.tournament.state_version
        for entry in result.audit_history
    )
    assert result.audit_history[-1].operation == "round.create"


@pytest.mark.parametrize(
    ("scripted", "reason"),
    [
        (ScriptedResult("missing", 1, 1, 1, 2), "unknown_division"),
        (ScriptedResult("open", 2, 1, 1, 2), "round_out_of_range"),
        (
            ScriptedResult("open", 1, 1, 1, 2, players=("a", "missing")),
            "unknown_player",
        ),
    ],
)
def test_invalid_scripted_targets_fail_before_any_persistent_write(
    scripted: ScriptedResult,
    reason: str,
) -> None:
    plan = _one_division_plan(
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
    )
    scenario = SimulationScenario(master_seed=9, scripted_results=(scripted,))
    repository = InMemoryTournamentRepository()
    result = run_simulation(plan, scenario, repository=repository)
    assert result.status is SimulationRunStatus.FAILED
    failure = result.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.SCENARIO
    assert failure.operation == "validate_scenario"
    assert failure.code == "invalid_scripted_target"
    assert failure.master_seed == 9
    assert failure.division_key == scripted.division_key
    assert failure.round_number == scripted.round_number
    assert failure.board_number == scripted.board_number
    assert failure.context["reason"] == reason
    assert result.tournament is None
    assert result.audit_history == ()
    with pytest.raises(TournamentNotFoundError):
        repository.get()


def test_missing_scripted_board_is_a_domain_failure_without_partial_persistence() -> None:
    plan = _one_division_plan(
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
    )
    scenario = SimulationScenario(
        master_seed=11,
        scripted_results=(ScriptedResult("open", 1, 99, 500, 100),),
    )
    result = run_simulation(plan, scenario)
    assert result.status is SimulationRunStatus.FAILED
    failure = result.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.RESULT
    assert failure.operation == "record_game_result"
    assert failure.error_type == "dornkirk.domain.errors.BoardNotFoundError"
    assert failure.division_key == "open"
    assert failure.round_number == 1
    assert failure.board_number == 99
    assert failure.master_seed == 11
    assert failure.code is None
    assert failure.context["round_number"] == 1
    assert failure.context["board_number"] == 99
    assert result.game_results == ()
    assert result.dummy_inputs == ()
    assert result.tournament is not None
    tournament = result.tournament
    assert tournament.status is TournamentStatus.IN_PROGRESS
    round_ = tournament.divisions[0].rounds[0]
    assert round_.status is RoundStatus.IN_PROGRESS
    assert all(board.outcome is None for board in round_.boards)
    assert len(result.audit_history) == tournament.state_version
    assert result.audit_history[-1].operation == "round.start"
    assert all(entry.operation != "result.game.record" for entry in result.audit_history)
    # The failed operation did not persist malformed state.
    assert (
        check_tournament_invariants(
            tournament,
            plan=plan,
            division_keys={tournament.divisions[0].id: "open"},
            require_pairing_provenance=True,
        )
        == ()
    )


def test_scripted_player_pair_mismatch_reports_structured_failure() -> None:
    plan = _one_division_plan(
        keys=("a", "b", "c"),
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(
            boards=(ManualBoard(players=("a", "b"), first_player="a"),),
            byes=("c",),
        ),
    )
    scenario = SimulationScenario(
        master_seed=12,
        scripted_results=(ScriptedResult("open", 1, 1, 400, 300, players=("a", "c")),),
    )
    result = run_simulation(plan, scenario)
    assert result.status is SimulationRunStatus.FAILED
    failure = result.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.RESULT
    assert failure.operation == "record_game_result"
    assert failure.code == "scripted_target_mismatch"
    assert failure.error_type == "dornkirk.simulation.errors.ScriptedResultTargetError"
    assert failure.division_key == "open"
    assert failure.round_number == 1
    assert failure.board_number == 1
    assert failure.context["expected_players"] == ("a", "c")
    assert failure.context["actual_players"] == ("a", "b")
    assert result.game_results == ()
    assert result.tournament is not None
    assert result.tournament.divisions[0].rounds[0].boards[0].outcome is None
    assert len(result.audit_history) == result.tournament.state_version
    assert result.audit_history[-1].operation == "round.start"


def test_invalid_plan_is_reported_as_structured_prepare_failure() -> None:
    plan = _one_division_plan(
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
    )
    invalid_plan = TournamentPlan(
        name=plan.name,
        planned_rounds=plan.planned_rounds,
        ruleset=plan.ruleset,
        players=plan.players,
        grouping=plan.grouping,
        schedule=ScheduleConfig(entries=()),
    )
    repository = InMemoryTournamentRepository()
    result = run_simulation(invalid_plan, SimulationScenario(master_seed=3), repository=repository)
    assert result.status is SimulationRunStatus.FAILED
    failure = result.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.PREPARE
    assert failure.operation == "prepare_tournament"
    assert failure.error_type == "dornkirk.tournament_plan.errors.PlanValidationError"
    assert failure.context["path"] == "schedule"
    assert failure.master_seed == 3
    assert result.tournament is None
    assert result.audit_history == ()
    with pytest.raises(TournamentNotFoundError):
        repository.get()


def test_runner_reports_invariant_violations_with_seed_round_division(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _one_division_plan(
        planned_rounds=2,
        strategy=SEEDED_RANDOM_STRATEGY,
        options=SeededRandomOptions(seed=None),
    )
    scenario = SimulationScenario(master_seed=321)
    violation = InvariantViolation(
        code=InvariantCode.DRAFT_ROUND_HAS_BOARD_OUTCOME,
        message="Injected invariant violation for runner test.",
        division_key="open",
        round_number=1,
        board_number=1,
        context={"injected": True},
    )
    calls = 0

    def fake_check(
        tournament: object,
        *,
        plan: object = None,
        division_keys: object = None,
        require_completed: bool = False,
        require_pairing_provenance: bool = False,
    ) -> tuple[InvariantViolation, ...]:
        nonlocal calls
        calls += 1
        del tournament, plan, division_keys, require_completed, require_pairing_provenance
        return (violation,)

    monkeypatch.setattr(
        "dornkirk.simulation.runner.check_tournament_invariants",
        fake_check,
    )
    result = run_simulation(plan, scenario)
    assert calls == 1
    assert result.status is SimulationRunStatus.FAILED
    assert result.invariant_violations == (violation,)
    failure = result.failure
    assert failure is not None
    assert failure.phase is SimulationPhase.INVARIANTS
    assert failure.operation == "check_invariants"
    assert failure.code == InvariantCode.DRAFT_ROUND_HAS_BOARD_OUTCOME.value
    assert failure.error_type == "dornkirk.simulation.invariants.InvariantViolation"
    assert failure.master_seed == 321
    assert failure.seed == derive_pairing_seed(321, "open", 1)
    assert failure.division_key == "open"
    assert failure.round_number == 1
    assert failure.board_number == 1
    assert failure.context["injected"] is True
    assert failure.context["invariant_code"] == "draft_round_has_board_outcome"
    assert result.tournament is not None
    assert result.tournament.status is TournamentStatus.IN_PROGRESS
    assert len(result.tournament.divisions[0].rounds) == 1
    assert result.tournament.divisions[0].rounds[0].status is RoundStatus.COMPLETED
    assert len(result.audit_history) == result.tournament.state_version


def test_deliberate_operations_use_auto_confirm_handler_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _one_division_plan(
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
    )
    scenario = SimulationScenario(master_seed=4)
    seen: list[tuple[str, ConfirmationPolicy]] = []
    original_confirm: Callable[[AutoConfirmHandler, ProposalPreview], ConfirmationDecision] = (
        AutoConfirmHandler.confirm
    )

    def recording_confirm(
        self: AutoConfirmHandler,
        preview: ProposalPreview,
    ) -> ConfirmationDecision:
        seen.append((preview.operation, preview.confirmation_policy))
        return original_confirm(self, preview)

    monkeypatch.setattr(AutoConfirmHandler, "confirm", recording_confirm)
    result = run_simulation(plan, scenario)
    assert result.ok
    assert seen == [
        ("mark_player_new_unrated", ConfirmationPolicy.CONFIRM),
        ("mark_player_new_unrated", ConfirmationPolicy.CONFIRM),
        ("mark_player_new_unrated", ConfirmationPolicy.CONFIRM),
        ("mark_player_new_unrated", ConfirmationPolicy.CONFIRM),
        ("start_tournament", ConfirmationPolicy.CONFIRM),
        ("start_round", ConfirmationPolicy.CONFIRM),
        ("complete_tournament", ConfirmationPolicy.CONFIRM),
    ]


def test_repository_contexts_and_database_path_failures(tmp_path: Path) -> None:
    plan = _one_division_plan(
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
    )
    scenario = SimulationScenario(master_seed=8)
    repository = InMemoryTournamentRepository()
    explicit = run_simulation(plan, scenario, repository=repository)
    assert explicit.ok
    assert repository.get() == explicit.tournament
    assert repository.audit_history() == explicit.audit_history

    factory_calls = 0

    def factory() -> InMemoryTournamentRepository:
        nonlocal factory_calls
        factory_calls += 1
        return InMemoryTournamentRepository()

    via_factory = run_simulation(plan, scenario, repository_factory=factory)
    assert via_factory.ok
    assert factory_calls == 1
    assert via_factory.tournament == explicit.tournament
    assert via_factory.audit_history == explicit.audit_history

    with pytest.raises(ValueError, match="at most one"):
        SimulationRunner().run(
            plan,
            scenario,
            repository=InMemoryTournamentRepository(),
            repository_factory=InMemoryTournamentRepository,
        )

    existing = tmp_path / "exists.db"
    existing.write_text("not a database", encoding="utf-8")
    failed = run_simulation(plan, scenario, database_path=existing)
    assert failed.status is SimulationRunStatus.FAILED
    assert failed.tournament is None
    assert failed.failure is not None
    assert failed.failure.phase is SimulationPhase.REPOSITORY
    assert failed.failure.operation == "create_repository"
    assert failed.failure.error_type == "dornkirk.storage.errors.TournamentFileExistsError"
