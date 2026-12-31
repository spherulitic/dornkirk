from datetime import UTC, datetime
from typing import cast
from uuid import UUID

import pytest

from dornkirk.application import (
    Actor,
    AuditEntry,
    AutoConfirmHandler,
    ChangeSource,
    GetTournamentPlanInput,
    InMemoryTournamentRepository,
    InvalidOperationInputError,
    OperationDispatcher,
    PrepareTournamentInput,
    ProposalClient,
    RequestContext,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
    TournamentPlanDerivationError,
    TournamentPlanExportError,
    TournamentService,
)
from dornkirk.domain import (
    DivisionId,
    DivisionPairingSchedule,
    InvalidValueError,
    PlayerId,
    PreparedPlan,
    RoundPairingPolicy,
    RulesetRef,
    Tournament,
    TournamentId,
)
from dornkirk.tournament_plan import (
    MANUAL_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    FutureStrategyOptions,
    GroupingConfig,
    ManualBoard,
    ManualOptions,
    PlanPlayer,
    PlanValidationError,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    SeededRandomOptions,
    StrategyRef,
    TournamentPlan,
    emit_plan_toml,
    parse_plan_toml,
    plan_digest,
    serialize_plan_json,
)
from dornkirk.tournament_plan import PlayerDetails as PlanPlayerDetails
from dornkirk.tournament_plan import RulesetRef as PlanRulesetRef
from tests.support import confirmed_player


def _make_player(
    key: str,
    name: str | None = None,
    *,
    rating: int | None = None,
    wespa_id: str | None = None,
    country: str | None = None,
) -> PlanPlayer:
    return PlanPlayer(
        key=key,
        details=PlanPlayerDetails(
            name=name if name is not None else key.title(),
            wespa_id=wespa_id,
            rating=rating,
            country=country,
        ),
    )


def _base_players() -> tuple[PlanPlayer, ...]:
    return (
        _make_player("alice", "Alice", rating=1800, wespa_id="W1", country="USA"),
        _make_player("bob", "Bob", rating=1700, wespa_id="W2", country="GBR"),
        _make_player("cara", "Cara", rating=1600, wespa_id="W3", country="NZL"),
        _make_player("dan", "Dan", rating=1500, wespa_id="W4", country="AUS"),
        _make_player("eve", "Eve", rating=1400, wespa_id="W5", country="CAN"),
    )


def base_plan(
    *,
    players: tuple[PlanPlayer, ...] | None = None,
    planned_rounds: int = 2,
    grouping: GroupingConfig | None = None,
    schedule: ScheduleConfig | None = None,
) -> TournamentPlan:
    roster = players if players is not None else _base_players()
    grouping_config = (
        grouping
        if grouping is not None
        else ExplicitGroupingConfig(
            divisions=(
                ExplicitDivisionConfig("open", "Open", ("alice", "bob", "cara")),
                ExplicitDivisionConfig("intermediate", "Intermediate", ("dan", "eve")),
            )
        )
    )
    schedule_config = (
        schedule
        if schedule is not None
        else ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector(ranges=(RoundRange(1, planned_rounds),)),
                    strategy=StrategyRef("round_robin", "1"),
                    options=RoundRobinOptions(),
                ),
            )
        )
    )
    return TournamentPlan(
        name="Spring Open",
        planned_rounds=planned_rounds,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=roster,
        grouping=grouping_config,
        schedule=schedule_config,
    )


NOW = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
AUTOMATED = RequestContext(Actor("runner", "Automated Runner"), ChangeSource.AUTOMATED)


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
    service = TournamentService(repository, clock=clock, id_generator=generator)
    return service, repository, clock, generator


def _invalid_gap_plan() -> TournamentPlan:
    return base_plan(schedule=ScheduleConfig(entries=()))


def _invalid_grouping_plan() -> TournamentPlan:
    return base_plan(
        grouping=ExplicitGroupingConfig(
            divisions=(ExplicitDivisionConfig("open", "Open", ("alice",)),)
        )
    )


def _manual_plan() -> TournamentPlan:
    board = ManualBoard(players=("alice", "bob"), first_player="alice")
    plan = base_plan()
    return TournamentPlan(
        name=plan.name,
        planned_rounds=1,
        ruleset=plan.ruleset,
        players=plan.players,
        grouping=ExplicitGroupingConfig(
            divisions=(
                ExplicitDivisionConfig("open", "Open", ("alice", "bob")),
                ExplicitDivisionConfig("intermediate", "Intermediate", ("cara", "dan", "eve")),
            )
        ),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key="open",
                    rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                    strategy=MANUAL_STRATEGY,
                    options=ManualOptions(boards=(board,)),
                ),
                ScheduleEntry(
                    division_key="intermediate",
                    rounds=RoundSelector.every_round(),
                    strategy=SEEDED_RANDOM_STRATEGY,
                    options=SeededRandomOptions(seed=17),
                ),
            )
        ),
    )


def test_prepare_creates_setup_tournament_at_version_one_with_plan_state() -> None:
    service, _, clock, generator = _new_service()
    plan = base_plan()

    tournament = service.prepare_tournament(plan, context=HUMAN)

    assert tournament.state_version == 1
    assert tournament.status.value == "setup"
    assert tournament.name == plan.name
    assert tournament.ruleset == RulesetRef("wespa", "0.1")
    assert tournament.planned_rounds == 2
    assert tournament.default_bye_spread == 100
    assert tournament.default_forfeit_spread == -100
    assert [division.name for division in tournament.divisions] == ["Open", "Intermediate"]
    assert [player.details.name for player in tournament.divisions[0].players] == [
        "Alice",
        "Bob",
        "Cara",
    ]
    assert [player.display_number for player in tournament.divisions[0].players] == [1, 2, 3]
    assert [player.details.name for player in tournament.divisions[1].players] == ["Dan", "Eve"]
    assert [str(player.id) for player in tournament.divisions[0].players] == [
        str(PlayerId(UUID(int=3001))),
        str(PlayerId(UUID(int=3002))),
        str(PlayerId(UUID(int=3003))),
    ]
    assert generator.tournament_ids == 1
    assert generator.division_ids == 2
    assert generator.player_ids == 5
    assert clock.calls == 1

    prepared = tournament.prepared_plan
    assert isinstance(prepared, PreparedPlan)
    assert prepared.plan_version == 1
    assert prepared.canonical_json == serialize_plan_json(plan)
    assert prepared.digest == plan_digest(plan)
    assert prepared.player_ids_by_key == {
        "alice": PlayerId(UUID(int=3001)),
        "bob": PlayerId(UUID(int=3002)),
        "cara": PlayerId(UUID(int=3003)),
        "dan": PlayerId(UUID(int=3004)),
        "eve": PlayerId(UUID(int=3005)),
    }
    assert prepared.division_ids_by_key == {
        "open": DivisionId(UUID(int=2001)),
        "intermediate": DivisionId(UUID(int=2002)),
    }

    assert len(tournament.pairing_schedule) == 2
    assert all(len(schedule.rounds) == 2 for schedule in tournament.pairing_schedule)
    for schedule in tournament.pairing_schedule:
        for policy in schedule.rounds:
            assert policy.strategy_identifier == "round_robin"
            assert policy.strategy_version == "1"
            assert policy.options_json == "{}"

    history = service.audit_history()
    assert len(history) == 1
    entry = history[0]
    assert entry.version == 1
    assert entry.operation == "tournament.prepare"
    assert entry.timestamp == NOW
    assert entry.actor == HUMAN.actor
    assert entry.source is ChangeSource.HUMAN
    details = entry.details_dict()
    assert details["plan_version"] == 1
    assert details["plan_digest"] == prepared.digest
    assert details["division_count"] == 2
    assert details["player_count"] == 5


def test_prepare_manual_and_seeded_options_are_canonical_and_exportable() -> None:
    service, _, _, _ = _new_service()
    plan = _manual_plan()

    tournament = service.prepare_tournament(plan, context=HUMAN)
    open_id = tournament.divisions[0].id
    intermediate_id = tournament.divisions[1].id
    schedules = {entry.division_id: entry for entry in tournament.pairing_schedule}
    open_policy = schedules[open_id].policy_for(1)
    intermediate_policy = schedules[intermediate_id].policy_for(1)
    assert open_policy is not None
    assert intermediate_policy is not None
    assert open_policy.strategy_identifier == "manual"
    assert open_policy.options_json == (
        '{"boards":[{"first_player":"alice","players":["alice","bob"]}],"byes":[]}'
    )
    assert intermediate_policy.strategy_identifier == "seeded_random"
    assert intermediate_policy.options_json == '{"seed":17}'

    view = service.get_tournament_plan()
    assert view.schedule_complete
    assert view.missing_schedule == ()
    exported = view.export_toml()
    assert exported == emit_plan_toml(parse_plan_toml(exported))
    parsed = parse_plan_toml(exported)
    assert parsed.name == plan.name
    assert {entry.strategy.identifier for entry in parsed.schedule.entries} == {
        "manual",
        "seeded_random",
    }


def test_prepare_preview_apply_and_proposal_auto_confirm_parity() -> None:
    plan = base_plan()
    preview_service, preview_repo, preview_clock, preview_generator = _new_service()
    dispatcher = OperationDispatcher(preview_service)
    preview = dispatcher.preview("prepare_tournament", _prepare_input(plan))

    assert preview.is_initial
    assert preview.base_state_version is None
    assert preview.base_tournament_id is None
    assert preview.target.state_version == 1
    assert preview.audit_operation == "tournament.prepare"
    assert preview_clock.calls == 0
    assert preview_generator.tournament_ids == 1
    assert preview_generator.division_ids == 2
    assert preview_generator.player_ids == 5
    with pytest.raises(TournamentNotFoundError):
        preview_repo.get()

    applied = dispatcher.apply(preview, HUMAN)
    assert applied == preview.target
    assert preview_generator.tournament_ids == 1
    assert preview_generator.division_ids == 2
    assert preview_generator.player_ids == 5
    assert preview_clock.calls == 1
    assert preview_repo.get() == preview.target

    proposal_service, _, proposal_clock, _ = _new_service()
    client = ProposalClient(proposal_service, proposal_id_factory=lambda: "proposal-prepare")
    proposal = client.create_proposal(
        "prepare_tournament",
        _prepare_input(plan),
        context=AUTOMATED,
    )
    assert proposal.preview.is_initial
    assert proposal.confirmation_policy.value == "none"
    assert proposal_clock.calls == 0
    result = client.execute(proposal.proposal_id, handler=AutoConfirmHandler())
    assert not result.already_executed
    assert result.tournament == applied
    assert result.state_version == 1
    assert proposal_clock.calls == 1
    audit = proposal_service.audit_history()
    assert len(audit) == 1
    assert audit[0].operation == "tournament.prepare"
    assert audit[0].source is ChangeSource.AUTOMATED
    assert audit[0].details_dict()["proposal_id"] == "proposal-prepare"
    assert result.audit_entry == audit[0]

    repeat = client.confirm(proposal.proposal_id, handler=AutoConfirmHandler())
    assert repeat.already_executed
    assert proposal_clock.calls == 1


def _prepare_input(plan: TournamentPlan) -> PrepareTournamentInput:
    return PrepareTournamentInput(plan=plan)


@pytest.mark.parametrize(
    "plan_factory",
    [_invalid_gap_plan, _invalid_grouping_plan],
)
def test_invalid_plan_fails_without_writes_ids_or_clock(
    plan_factory: object,
) -> None:
    assert callable(plan_factory)
    plan = plan_factory()
    service, repository, clock, generator = _new_service()
    dispatcher = OperationDispatcher(service)

    with pytest.raises(PlanValidationError):
        service.prepare_tournament(plan, context=HUMAN)
    with pytest.raises(PlanValidationError):
        dispatcher.preview("prepare_tournament", _prepare_input(plan))
    with pytest.raises(TournamentNotFoundError):
        repository.get()
    with pytest.raises(TournamentNotFoundError):
        service.audit_history()
    assert clock.calls == 0
    assert generator.tournament_ids == 0
    assert generator.division_ids == 0
    assert generator.player_ids == 0


def test_prepare_rejects_existing_tournament_and_stale_initial_plan_without_writes() -> None:
    plan = base_plan()
    service, _repository, clock, generator = _new_service()
    created = service.prepare_tournament(plan, context=HUMAN)
    history = service.audit_history()
    clock_before = clock.calls

    with pytest.raises(TournamentAlreadyExistsError):
        service.prepare_tournament(plan, context=HUMAN)
    assert service.get_tournament() == created
    assert service.audit_history() == history
    assert clock.calls == clock_before
    assert (generator.tournament_ids, generator.division_ids, generator.player_ids) == (1, 2, 5)

    second_service, _, second_clock, _ = _new_service()
    dispatcher = OperationDispatcher(second_service)
    stale_plan = dispatcher.preview("prepare_tournament", _prepare_input(plan))
    second_service.prepare_tournament(plan, context=HUMAN)
    latest = second_service.get_tournament()
    latest_history = second_service.audit_history()
    clock_before = second_clock.calls
    with pytest.raises(TournamentAlreadyExistsError):
        dispatcher.apply(stale_plan, HUMAN)
    assert second_service.get_tournament() == latest
    assert second_service.audit_history() == latest_history
    assert second_clock.calls == clock_before


def test_prepare_future_strategy_plan_preserves_extensible_options() -> None:
    plan = base_plan(
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key=None,
                    rounds=RoundSelector.every_round(),
                    strategy=StrategyRef("koth", "2"),
                    options=FutureStrategyOptions(
                        values={
                            "enabled": True,
                            "rounds": {"pairing": (1, 2), "label": "x"},
                        }
                    ),
                ),
            )
        )
    )
    service, _, clock, _ = _new_service()
    preview_service, _, preview_clock, _ = _new_service()
    dispatcher = OperationDispatcher(preview_service)
    preview = dispatcher.preview("prepare_tournament", PrepareTournamentInput(plan=plan))
    assert preview_clock.calls == 0
    assert preview.target.pairing_schedule[0].rounds[0].options_json == (
        '{"enabled":true,"rounds":{"label":"x","pairing":[1,2]}}'
    )
    applied = dispatcher.apply(preview, HUMAN)
    assert applied == preview.target

    prepared = service.prepare_tournament(plan, context=HUMAN)
    assert prepared == applied
    assert clock.calls == 1
    view = service.get_tournament_plan()
    exported = view.export_toml()
    parsed = parse_plan_toml(exported)
    assert parsed.schedule.entries[0].strategy == StrategyRef("koth", "2")
    assert parsed.schedule.entries[0].options == FutureStrategyOptions(
        values={"enabled": True, "rounds": {"pairing": (1, 2), "label": "x"}}
    )


def test_get_tournament_plan_query_through_proposal_client() -> None:
    service, _, _, _ = _new_service()
    service.prepare_tournament(base_plan(), context=HUMAN)
    client = ProposalClient(service)
    view = client.query("get_tournament_plan", GetTournamentPlanInput())
    assert view == service.get_tournament_plan()
    assert view.prepared_plan is not None


def test_get_tournament_plan_for_manual_tournament_is_explicit_and_not_exportable() -> None:
    service, _, clock, _ = _new_service()
    service.create_tournament(
        name="Manual Open",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=2,
        context=HUMAN,
    )
    service.add_division("Open", context=HUMAN)
    division_id = service.get_tournament().divisions[0].id
    service.add_player(division_id, confirmed_player("Alice"), context=HUMAN)
    service.add_player(division_id, confirmed_player("Bob"), context=HUMAN)
    history = service.audit_history()
    clock_before = clock.calls

    view = service.get_tournament_plan()
    assert view.prepared_plan is None
    assert view.effective_plan is not None
    assert view.effective_plan.name == "Manual Open"
    assert [player.key for player in view.divisions[0].players] == [
        f"player-{player.player_id}" for player in view.divisions[0].players
    ]
    assert view.divisions[0].key == f"division-{division_id}"
    assert [(entry.division_key, entry.round_number) for entry in view.missing_schedule] == [
        (f"division-{division_id}", 1),
        (f"division-{division_id}", 2),
    ]
    assert view.has_schedule_gaps
    assert not view.schedule_complete
    with pytest.raises(TournamentPlanExportError) as exc_info:
        view.export_toml()
    assert exc_info.value.reasons
    assert "missing" in str(exc_info.value)
    assert service.audit_history() == history
    assert clock.calls == clock_before

    dispatcher = OperationDispatcher(service)
    assert dispatcher.query("get_tournament_plan", GetTournamentPlanInput()) == view


def test_manual_tournament_with_no_divisions_has_no_effective_plan_or_export() -> None:
    service, _, _, _ = _new_service()
    service.create_tournament(
        name="Empty Manual Open",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=1,
        context=HUMAN,
    )
    view = service.get_tournament_plan()
    assert view.prepared_plan is None
    assert view.effective_plan is None
    assert view.divisions == ()
    assert view.missing_schedule == ()
    with pytest.raises(TournamentPlanExportError, match="no divisions"):
        view.export_toml()


def test_effective_plan_reflects_setup_adjustments_and_preserves_provenance() -> None:
    service, _, _, _ = _new_service()
    plan = base_plan()
    prepared = service.prepare_tournament(plan, context=HUMAN)
    prepared_record = prepared.prepared_plan
    assert prepared_record is not None

    open_division = prepared.divisions[0]
    intermediate_division = prepared.divisions[1]
    alice_id = open_division.players[0].id
    bob_id = open_division.players[1].id
    dan_id = intermediate_division.players[0].id

    service.reconfigure_tournament(name="Autumn Open", context=HUMAN)
    service.rename_division(open_division.id, "Premier", context=HUMAN)
    service.reorder_divisions((intermediate_division.id, open_division.id), context=HUMAN)
    service.update_player(
        alice_id, confirmed_player("Alice Smith", "W1", 1850, "USA"), context=HUMAN
    )
    service.move_player(bob_id, intermediate_division.id, context=HUMAN)
    service.add_player(
        open_division.id,
        confirmed_player("Erin"),
        context=HUMAN,
    )
    tournament = service.get_tournament()
    erin_id = next(
        player.id
        for division in tournament.divisions
        for player in division.players
        if player.details.name == "Erin"
    )
    service.remove_player(dan_id, context=HUMAN)

    view = service.get_tournament_plan()
    assert view.prepared_plan == prepared_record
    assert view.prepared_plan.canonical_json == serialize_plan_json(plan)
    assert view.prepared_plan.player_ids_by_key["dan"] == dan_id
    assert view.schedule_complete
    assert view.missing_schedule == ()

    assert [division.name for division in view.divisions] == ["Intermediate", "Premier"]
    assert view.divisions[0].key == "intermediate"
    assert view.divisions[1].key == "open"
    assert [player.key for player in view.divisions[0].players] == ["eve", "bob"]
    assert [player.key for player in view.divisions[1].players] == [
        "alice",
        "player-" + str(erin_id),
        "cara",
    ]
    updated_details = view.divisions[1].players[0].details
    assert (
        updated_details.name,
        updated_details.wespa_id,
        updated_details.rating,
        updated_details.country,
    ) == (
        "Alice Smith",
        "W1",
        1850,
        "USA",
    )

    export = service.get_tournament_plan().export_toml()
    parsed = parse_plan_toml(export)
    assert parsed.name == "Autumn Open"
    assert isinstance(parsed.grouping, ExplicitGroupingConfig)
    assert [division.name for division in parsed.grouping.divisions] == [
        "Intermediate",
        "Premier",
    ]
    assert parsed.grouping.divisions[1].players == (
        "alice",
        "player-" + str(erin_id),
        "cara",
    )
    assert parsed.grouping.divisions[0].players == ("eve", "bob")
    assert all(player.details.name != "Dan" for player in parsed.players)
    assert parsed.players[0].key == "alice"

    # Original provenance is still the prepared snapshot, not the adjusted plan.
    assert view.prepared_plan.digest == plan_digest(plan)
    assert view.prepared_plan.canonical_json != serialize_plan_json(parsed)


def test_added_division_or_added_planned_round_surfaces_missing_schedule() -> None:
    service, _, _, _ = _new_service()
    service.prepare_tournament(base_plan(), context=HUMAN)

    added = service.add_division("Novice", context=HUMAN)
    novice = added.divisions[-1]
    service.add_player(novice.id, confirmed_player("Extra"), context=HUMAN)
    view = service.get_tournament_plan()
    assert [entry.division_name for entry in view.missing_schedule] == ["Novice", "Novice"]
    assert [entry.round_number for entry in view.missing_schedule] == [1, 2]
    assert view.divisions[-1].key == f"division-{novice.id}"
    assert view.divisions[-1].players[0].key == "player-" + str(
        view.divisions[-1].players[0].player_id
    )
    with pytest.raises(TournamentPlanExportError, match="missing"):
        view.export_toml()

    service.remove_player(view.divisions[-1].players[0].player_id, context=HUMAN)
    service.remove_division(novice.id, context=HUMAN)
    assert service.get_tournament_plan().missing_schedule == ()

    service.reconfigure_tournament(planned_rounds=3, context=HUMAN)
    view = service.get_tournament_plan()
    assert [(entry.division_name, entry.round_number) for entry in view.missing_schedule] == [
        ("Open", 3),
        ("Intermediate", 3),
    ]
    with pytest.raises(TournamentPlanExportError, match="missing"):
        view.export_toml()


def test_effective_plan_for_division_removed_and_empty_division_representation() -> None:
    service, _, _, _ = _new_service()
    service.prepare_tournament(base_plan(), context=HUMAN)
    intermediate = service.get_tournament().divisions[1]
    for player in intermediate.players:
        service.remove_player(player.id, context=HUMAN)
    service.remove_division(intermediate.id, context=HUMAN)
    view = service.get_tournament_plan()
    assert [division.name for division in view.divisions] == ["Open"]
    assert view.schedule_complete

    service.add_division("Empty", context=HUMAN)
    view = service.get_tournament_plan()
    assert view.effective_plan is None
    assert [entry.division_name for entry in view.missing_schedule] == ["Empty", "Empty"]
    with pytest.raises(TournamentPlanExportError, match="at least one player"):
        view.export_toml()


def test_derivation_rejects_stored_schedule_options_with_wrong_shape() -> None:
    service, repository, _, _ = _new_service()
    tournament = service.prepare_tournament(base_plan(), context=HUMAN)
    division = tournament.divisions[0]
    malformed_schedule = DivisionPairingSchedule(
        division.id,
        (
            RoundPairingPolicy(1, "manual", "1", '{"boards":"not-an-array"}'),
            RoundPairingPolicy(2, "round_robin", "1", "{}"),
        ),
    )
    corrupted = Tournament(
        id=tournament.id,
        name=tournament.name,
        ruleset=tournament.ruleset,
        planned_rounds=tournament.planned_rounds,
        state_version=2,
        divisions=tournament.divisions,
        prepared_plan=tournament.prepared_plan,
        pairing_schedule=(
            malformed_schedule,
            *[entry for entry in tournament.pairing_schedule if entry.division_id != division.id],
        ),
    )
    repository.save(
        corrupted,
        expected_version=1,
        audit_entry=AuditEntry(
            version=2,
            timestamp=NOW,
            operation="test.corrupt",
            actor=HUMAN.actor,
            source=HUMAN.source,
        ),
    )
    with pytest.raises(TournamentPlanDerivationError, match="manual boards"):
        service.get_tournament_plan()


def test_domain_prepared_plan_mapping_invariants_through_domain_constructors() -> None:
    plan = PreparedPlan.create(
        plan_version=1,
        canonical_json='{"plan_version":1}',
        player_ids_by_key={"alice": PlayerId(UUID(int=1))},
    )
    assert plan.digest == plan_digest_for('{"plan_version":1}')
    with pytest.raises(InvalidValueError):
        RoundPairingPolicy(0, "round_robin", "1", "{}")


def plan_digest_for(raw: str) -> str:
    import hashlib

    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def test_invalid_plan_input_contract_via_dispatcher_and_proposal() -> None:
    service, _, clock, _ = _new_service()
    dispatcher = OperationDispatcher(service)

    malformed = PrepareTournamentInput(plan=cast("TournamentPlan", {"not": "a plan"}))
    with pytest.raises(InvalidOperationInputError):
        dispatcher.preview("prepare_tournament", malformed)
    assert clock.calls == 0

    client = ProposalClient(service)
    with pytest.raises(InvalidOperationInputError):
        client.create_proposal("prepare_tournament", malformed, context=HUMAN)
    assert clock.calls == 0
