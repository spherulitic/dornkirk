from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import pytest

from dornkirk.application import (
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    Actor,
    AddDivisionInput,
    AddPlayerInput,
    AuditDetails,
    AutoConfirmHandler,
    ChangeSource,
    ConfirmationDecision,
    ConfirmationDeniedError,
    ConfirmationPolicy,
    ConfirmationRequiredError,
    ErrorCategory,
    GetTournamentInput,
    GroupConfirmationDeniedError,
    GroupConfirmationRequiredError,
    InMemoryTournamentRepository,
    InvalidOperationInputError,
    MutationPlan,
    OperationRequest,
    PairingError,
    PairRoundInput,
    ProposalClient,
    ProposalError,
    ProposalGroupError,
    ProposalGroupExecutionResult,
    ProposalGroupItemExecutionResult,
    ProposalGroupItemExecutionStatus,
    ProposalGroupPreview,
    ProposalPreview,
    RecordGameResultInput,
    RemovePlayerInput,
    RepositoryInvariantError,
    RequestContext,
    RoundRobinOptions,
    SeededRandomOptions,
    TournamentNotFoundError,
    TournamentService,
    UnknownGroupItemError,
    UnknownOperationError,
    UnknownProposalError,
    UnknownProposalGroupError,
    get_operation,
)
from dornkirk.domain import (
    Board,
    DivisionId,
    PlayerId,
    RulesetRef,
    Tournament,
    TournamentId,
)
from tests.support import confirmed_player

NOW = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)
RULESET = RulesetRef("wespa", "0.1")
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
ASSISTANT = RequestContext(Actor("assistant", "Dornkirk Assistant"), ChangeSource.ASSISTANT)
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


class RecordingGroupHandler:
    def __init__(self, decision: ConfirmationDecision = ConfirmationDecision.APPROVE) -> None:
        self.decision = decision
        self.previews: list[ProposalGroupPreview] = []

    def confirm(self, preview: ProposalGroupPreview) -> ConfirmationDecision:
        self.previews.append(preview)
        return self.decision


class FixedGroupIds:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return f"group-{self.calls}"


class FixedProposalIds:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return f"proposal-{self.calls}"


def _new_service() -> tuple[
    TournamentService, InMemoryTournamentRepository, CountingClock, SequentialIdGenerator
]:
    repository = InMemoryTournamentRepository()
    clock = CountingClock()
    generator = SequentialIdGenerator()
    service = TournamentService(repository, clock=clock, id_generator=generator)
    return service, repository, clock, generator


def _create(service: TournamentService) -> Tournament:
    return service.create_tournament(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=2,
        context=HUMAN,
    )


def _populated(
    service: TournamentService,
    *,
    players: tuple[str, ...] = ("Alice", "Bob", "Cara", "Dan"),
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    _create(service)
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for name in players:
        tournament = service.add_player(division_id, confirmed_player(name), context=HUMAN)
    player_ids = tuple(player.id for player in tournament.divisions[0].players)
    return tournament, division_id, player_ids


def _started_round(
    service: TournamentService,
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    _, division_id, ids = _populated(service)
    service.start_tournament(context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    p1, p2, p3, p4 = ids
    service.set_draft_round(
        division_id,
        1,
        (Board(1, (p1, p2)), Board(2, (p3, p4))),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    return service.get_tournament(), division_id, ids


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


def test_sequential_group_plans_against_projected_state_side_effect_free() -> None:
    service, _, clock, generator = _new_service()
    base, _, _ = _populated(service)
    proposal_ids = FixedProposalIds()
    group_ids = FixedGroupIds()
    client = ProposalClient(
        service,
        proposal_id_factory=proposal_ids,
        group_id_factory=group_ids,
    )
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls
    division_before = generator.division_ids

    group = client.create_group(
        [
            OperationRequest("add_division", AddDivisionInput("Premier")),
            OperationRequest("add_division", AddDivisionInput("Intermediate")),
        ],
        context=ASSISTANT,
    )

    assert group.group_id == "group-1"
    assert group.actor == ASSISTANT.actor
    assert group.source is ChangeSource.ASSISTANT
    assert group.confirmation_policy is ConfirmationPolicy.NONE
    assert group.base_state_version == base.state_version
    assert group.base_tournament_id == base.id
    assert group.base_tournament == base
    assert group.target_state_version == base.state_version + 2
    assert len(group.items) == 2
    assert group.failures == ()
    assert group.requests == (
        OperationRequest("add_division", AddDivisionInput("Premier")),
        OperationRequest("add_division", AddDivisionInput("Intermediate")),
    )
    assert group.candidates == group.requests
    assert group.accepted_items == group.items
    assert group.rejected == ()

    first, second = group.items
    assert first.proposal_id == "proposal-1"
    assert first.item_id == first.proposal_id
    assert second.proposal_id == "proposal-2"
    assert first.index == 0
    assert second.index == 1
    assert isinstance(first, ProposalPreview)
    assert isinstance(first.preview, ProposalPreview)
    assert first.operation == "add_division"
    assert first.description == get_operation("add_division").description
    assert first.context == ASSISTANT
    assert first.base_state_version == base.state_version
    assert first.target_state_version == base.state_version + 1
    assert first.base_tournament == base
    assert first.target.state_version == base.state_version + 1
    assert first.target.divisions[-1].name == "Premier"
    assert first.change_details == first.plan.details
    assert first.preview.proposal_id == first.proposal_id
    assert first.preview.base_state_version == first.base_state_version
    assert first.preview.target_state_version == first.target_state_version
    assert first.preview.change_details == first.change_details

    # Item 2 is planned against item 1's projected target, not the repository.
    assert second.base_state_version == first.target_state_version
    assert second.base_tournament == first.target
    assert second.target_state_version == first.target_state_version + 1
    assert [division.name for division in second.target.divisions] == [
        "Open",
        "Premier",
        "Intermediate",
    ]
    assert second.base_tournament is not None
    assert [division.name for division in second.base_tournament.divisions] == [
        "Open",
        "Premier",
    ]
    assert first.plan.target.divisions[-1].id != second.plan.target.divisions[-1].id
    assert generator.division_ids == division_before + 2
    assert proposal_ids.calls == 2
    assert group_ids.calls == 1
    assert group.target_tournament == second.plan.target

    preview = client.preview_group(group.group_id)
    assert preview == group.preview
    assert isinstance(preview, ProposalGroupPreview)
    assert preview.group_id == "group-1"
    assert preview.actor == ASSISTANT.actor
    assert preview.source is ChangeSource.ASSISTANT
    assert preview.is_initial is False
    assert preview.base_state_version == base.state_version
    assert preview.target_state_version == base.state_version + 2
    assert preview.items == group.items
    assert preview.accepted_items == group.items
    assert preview.failures == ()
    assert preview.rejected == ()
    assert preview.item_previews == (first.preview, second.preview)
    assert preview.target_tournament == group.target_tournament
    assert client.get_group(group.group_id) is group
    assert client.get_proposal_group(group.group_id) is group
    assert client.list_groups() == (group,)
    assert client.list_proposal_groups() == (group,)
    assert client.preview_proposal_group(group.group_id) == preview
    assert client.get_group_item(group.group_id, first.proposal_id) is first
    assert client.get_group_item(first.proposal_id) is first
    assert client.get_group_item(group.group_id, second.proposal_id) is second
    assert client.preview_group_item(group.group_id, first.proposal_id) == first.preview

    # Group creation has no persistent/clock/audit side effects.
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before
    assert _current_or_none(service) == snapshot
    assert _history_or_empty(service) == history


def test_group_execution_commits_each_item_atomically_with_identity_metadata() -> None:
    service, _, clock, generator = _new_service()
    base, _, _ = _populated(service)
    client = ProposalClient(
        service,
        proposal_id_factory=FixedProposalIds(),
        group_id_factory=FixedGroupIds(),
    )
    group = client.create_group(
        [
            OperationRequest("add_division", AddDivisionInput("Premier")),
            OperationRequest("add_division", AddDivisionInput("Intermediate")),
        ],
        context=ASSISTANT,
    )
    generation_before = (generator.division_ids, generator.player_ids, generator.tournament_ids)
    history_before = service.audit_history()
    clock_before = clock.calls

    result = client.execute_group(group.group_id)

    assert isinstance(result, ProposalGroupExecutionResult)
    assert result.group_id == group.group_id
    assert result.actor == ASSISTANT.actor
    assert result.source is ChangeSource.ASSISTANT
    assert result.confirmation_policy is ConfirmationPolicy.NONE
    assert result.planning_failures == ()
    assert result.failures == ()
    assert result.already_executed is False
    assert result.ok is True
    assert len(result.items) == 2
    assert result.item_results == result.items
    assert result.tournament == group.target_tournament
    assert result.state_version == result.version == base.state_version + 2
    assert clock.calls == clock_before + 2
    assert (generator.division_ids, generator.player_ids, generator.tournament_ids) == (
        generation_before
    )
    assert service.get_tournament() == group.target_tournament
    history = service.audit_history()
    assert len(history) == len(history_before) + 2
    assert history[:-2] == history_before

    for position, (item, item_result) in enumerate(zip(group.items, result.items, strict=True)):
        expected_version = base.state_version + position + 1
        entry = history[len(history_before) + position]
        assert isinstance(item_result, ProposalGroupItemExecutionResult)
        assert item_result.index == item.index
        assert item_result.proposal_id == item.proposal_id
        assert item_result.operation == item.operation
        assert item_result.status is ProposalGroupItemExecutionStatus.EXECUTED
        assert item_result.already_executed is False
        assert item_result.ok is True
        assert item_result.tournament == item.plan.target
        assert item_result.state_version == item_result.version == expected_version
        assert item_result.audit_entry == entry
        assert item_result.failure is None
        assert item_result.group_id == group.group_id
        assert entry.version == expected_version
        assert entry.operation == "division.add"
        assert entry.actor == ASSISTANT.actor
        assert entry.source is ChangeSource.ASSISTANT
        details = entry.details_dict()
        assert entry.details[: len(item.change_details)] == item.change_details
        assert details["proposal_id"] == item.proposal_id
        assert details["group_id"] == group.group_id
        assert details["group_item_index"] == item.index
        assert details["item_index"] == item.index
        assert item_result.tournament is not None
        assert item_result.tournament.divisions[-1].id == item.plan.target.divisions[-1].id

    # Repeating the group is at-most-once: no new writes, audit, clock reads, or handler.
    history_after = service.audit_history()
    clock_after = clock.calls
    handler = RecordingGroupHandler(ConfirmationDecision.DENY)
    repeated = client.execute_group(group.group_id, handler=handler)

    assert repeated.already_executed is True
    assert repeated.tournament == group.target_tournament
    assert repeated.state_version == result.state_version
    assert repeated.planning_failures == ()
    assert handler.previews == []
    assert len(repeated.items) == 2
    for first_result, repeated_result in zip(result.items, repeated.items, strict=True):
        assert repeated_result.status is ProposalGroupItemExecutionStatus.ALREADY_EXECUTED
        assert repeated_result.already_executed is True
        assert repeated_result.ok is True
        assert repeated_result.tournament == first_result.tournament
        assert repeated_result.state_version == first_result.state_version
        assert repeated_result.audit_entry == first_result.audit_entry
        assert repeated_result.proposal_id == first_result.proposal_id
    assert service.get_tournament() == group.target_tournament
    assert service.audit_history() == history_after
    assert clock.calls == clock_after


def test_generated_ids_are_allocated_once_and_reused_on_group_execute() -> None:
    service, _, _, generator = _new_service()
    _create(service)
    tournament = service.add_division("Existing", context=HUMAN)
    existing_division = tournament.divisions[0].id
    client = ProposalClient(service, proposal_id_factory=FixedProposalIds())
    base = service.get_tournament()
    division_ids_before = generator.division_ids
    player_ids_before = generator.player_ids

    group = client.create_group(
        [
            OperationRequest("add_division", AddDivisionInput("Open")),
            OperationRequest(
                "add_player",
                AddPlayerInput(division_id=existing_division, details=confirmed_player("Alice")),
            ),
            OperationRequest(
                "add_player",
                AddPlayerInput(division_id=existing_division, details=confirmed_player("Bob")),
            ),
        ],
        context=HUMAN,
    )

    assert len(group.items) == 3
    assert group.failures == ()
    assert generator.division_ids == division_ids_before + 1
    assert generator.player_ids == player_ids_before + 2
    new_division_id = group.items[0].plan.target.divisions[-1].id
    player_ids = [item.plan.target.divisions[0].players[-1].id for item in group.items[1:]]
    assert len(set(player_ids)) == 2
    assert group.items[0].base_state_version == base.state_version
    assert group.items[1].base_state_version == base.state_version + 1
    assert group.items[2].base_state_version == base.state_version + 2
    assert group.items[2].target_state_version == base.state_version + 3
    assert group.target_state_version == base.state_version + 3

    count_before_execute = (
        generator.division_ids,
        generator.player_ids,
        generator.tournament_ids,
    )
    result = client.execute_group(group.group_id)

    assert result.ok
    assert (generator.division_ids, generator.player_ids, generator.tournament_ids) == (
        count_before_execute
    )
    final = service.get_tournament()
    assert final == group.target_tournament
    assert final.divisions[-1].id == new_division_id
    assert [player.id for player in final.divisions[0].players] == player_ids
    assert [entry.version for entry in service.audit_history()[-3:]] == [
        base.state_version + 1,
        base.state_version + 2,
        base.state_version + 3,
    ]


def test_mixed_valid_and_rejected_candidates_keep_structured_failures_and_projected_state() -> None:
    service, _, clock, _ = _new_service()
    base, division_id, _ = _started_round(service)
    client = ProposalClient(
        service,
        proposal_id_factory=FixedProposalIds(),
        group_id_factory=FixedGroupIds(),
    )
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    group = client.create_group(
        [
            # Invalid typed input: captured as a structured failure.
            OperationRequest("add_division", AddDivisionInput(name=123)),  # type: ignore[arg-type]
            # Unknown operation name.
            OperationRequest("not_an_operation", GetTournamentInput()),
            # Query operation is not a valid mutation candidate.
            OperationRequest("get_tournament", GetTournamentInput()),
            # Accepted result on board 1.
            OperationRequest(
                "record_game_result",
                RecordGameResultInput(division_id, 1, 1, 400, 350),
            ),
            # Conflicting duplicate board result fails planning against projected state.
            OperationRequest(
                "record_game_result",
                RecordGameResultInput(division_id, 1, 1, 410, 360),
            ),
            # Unrelated valid result on board 2 still plans against board-1-resolved target.
            OperationRequest(
                "record_game_result",
                RecordGameResultInput(division_id, 1, 2, 380, 370),
            ),
        ],
        context=HUMAN,
    )

    assert [failure.index for failure in group.failures] == [0, 1, 2, 4]
    assert [item.index for item in group.items] == [3, 5]
    assert [item.proposal_id for item in group.items] == ["proposal-1", "proposal-2"]
    assert group.confirmation_policy is ConfirmationPolicy.NONE
    assert group.base_state_version == base.state_version
    assert group.target_state_version == base.state_version + 2
    assert group.target_state_version == group.items[-1].target_state_version
    assert group.items[0].base_state_version == base.state_version
    assert group.items[1].base_state_version == base.state_version + 1
    assert group.items[1].base_tournament == group.items[0].plan.target
    assert group.items[1].base_tournament is not None
    assert group.items[1].base_tournament.divisions[0].rounds[0].boards[0].outcome is not None
    assert group.items[1].base_tournament.divisions[0].rounds[0].boards[1].outcome is None

    invalid_input, unknown, query, duplicate = group.failures
    assert invalid_input.operation == "add_division"
    assert invalid_input.error_name == "InvalidOperationInputError"
    assert invalid_input.error_type.endswith("InvalidOperationInputError")
    assert invalid_input.error_category is ErrorCategory.INVALID_INPUT
    assert invalid_input.field == "name"
    assert invalid_input.context["field"] == "name"
    assert invalid_input.context["operation"] == "add_division"
    assert isinstance(invalid_input.error, InvalidOperationInputError)

    assert unknown.operation == "not_an_operation"
    assert unknown.error_name == "UnknownOperationError"
    assert unknown.error_category is ErrorCategory.UNKNOWN_OPERATION
    assert unknown.context["operation"] == "not_an_operation"
    assert isinstance(unknown.error, UnknownOperationError)

    assert query.operation == "get_tournament"
    assert query.error_category is ErrorCategory.INVALID_INPUT
    assert query.error_name == "InvalidOperationInputError"
    assert "query" in query.message

    assert duplicate.operation == "record_game_result"
    assert duplicate.error_category is ErrorCategory.DOMAIN_RULE
    assert duplicate.error_name == "InvalidValueError"
    assert duplicate.field == "board_number"
    assert duplicate.context["field"] == "board_number"
    assert duplicate.context["message"] == (
        "board 1 already has an outcome; use an explicit correction"
    )
    assert duplicate.context["operation"] == "record_game_result"

    preview = client.preview_group(group.group_id)
    assert preview.failures == group.failures
    assert preview.items == group.items
    assert len(preview.items) == 2
    assert preview.target_state_version == base.state_version + 2

    # Planning (including rejected candidates) changed nothing and read no clock.
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before

    result = client.execute_group(group.group_id)

    assert result.ok is False
    assert result.planning_failures == group.failures
    assert len(result.failures) == 4
    assert [item.status for item in result.items] == [
        ProposalGroupItemExecutionStatus.EXECUTED,
        ProposalGroupItemExecutionStatus.EXECUTED,
    ]
    assert result.state_version == base.state_version + 2
    assert clock.calls == clock_before + 2
    final_round = service.get_tournament().divisions[0].rounds[0]
    assert final_round.boards[0].outcome is not None
    assert final_round.boards[1].outcome is not None
    assert [entry.operation for entry in service.audit_history()[-2:]] == [
        "result.game.record",
        "result.game.record",
    ]
    assert [entry.details_dict()["group_item_index"] for entry in service.audit_history()[-2:]] == [
        3,
        5,
    ]


def test_group_preserves_pairing_error_diagnostics_without_blocking_valid_candidate() -> None:
    service, _, clock, _ = _new_service()
    _, division_id, _ = _populated(service)
    service.start_tournament(context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    client = ProposalClient(service, proposal_id_factory=FixedProposalIds())
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    group = client.create_group(
        [
            OperationRequest(
                "pair_round",
                PairRoundInput(
                    division_id=division_id,
                    round_number=1,
                    strategy=SEEDED_RANDOM_STRATEGY,
                    options=SeededRandomOptions(),
                    seed=None,
                ),
            ),
            OperationRequest(
                "pair_round",
                PairRoundInput(
                    division_id=division_id,
                    round_number=1,
                    strategy=ROUND_ROBIN_STRATEGY,
                    options=RoundRobinOptions(),
                    seed=None,
                ),
            ),
        ],
        context=HUMAN,
    )

    assert len(group.items) == 1
    assert len(group.failures) == 1
    failure = group.failures[0]
    assert failure.index == 0
    assert failure.operation == "pair_round"
    assert failure.error_name == "PairingError"
    assert failure.error_category is ErrorCategory.PAIRING
    assert isinstance(failure.error, PairingError)
    assert len(failure.diagnostics) == 1
    assert failure.diagnostics[0].code.value == "seed_required"
    assert failure.diagnostics[0].context == {
        "strategy": "seeded_random",
        "version": "1",
    }
    assert failure.context["diagnostic_count"] == 1
    assert isinstance(failure.error, PairingError)
    assert group.items[0].index == 1
    assert group.items[0].base_state_version == snapshot.state_version
    assert group.items[0].plan.target.divisions[0].rounds[0].pairing_provenance is not None
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before

    result = client.execute_group(group.group_id)

    assert result.planning_failures == (failure,)
    assert [item.status for item in result.items] == [ProposalGroupItemExecutionStatus.EXECUTED]
    assert result.state_version == snapshot.state_version + 1
    assert service.get_tournament() == group.items[0].plan.target
    assert clock.calls == clock_before + 1


def test_group_confirmation_policy_none_and_confirm_handlers() -> None:
    service, _, clock, _ = _new_service()
    _populated(service)
    client = ProposalClient(
        service,
        proposal_id_factory=FixedProposalIds(),
        group_id_factory=FixedGroupIds(),
    )

    # NONE group ignores even a denying handler.
    none_group = client.create_group(
        [
            OperationRequest("add_division", AddDivisionInput("Premier")),
            OperationRequest("add_division", AddDivisionInput("Intermediate")),
        ],
        context=HUMAN,
    )
    assert none_group.confirmation_policy is ConfirmationPolicy.NONE
    deny_handler = RecordingGroupHandler(ConfirmationDecision.DENY)
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls
    none_result = client.execute_group(none_group.group_id, handler=deny_handler)
    assert none_result.ok
    assert deny_handler.previews == []
    assert service.get_tournament() == none_group.target_tournament
    assert len(service.audit_history()) == len(history) + 2
    assert clock.calls == clock_before + 2

    # Aggregate policy is CONFIRM if any accepted item requires confirmation.
    confirm_service, _, confirm_clock, _ = _new_service()
    confirm_tournament, confirm_division, confirm_player_ids = _populated(confirm_service)
    confirm_client = ProposalClient(
        confirm_service,
        proposal_id_factory=FixedProposalIds(),
        group_id_factory=FixedGroupIds(),
    )
    confirm_group = confirm_client.create_group(
        [
            OperationRequest(
                "add_player",
                AddPlayerInput(
                    division_id=confirm_division,
                    details=confirmed_player("Erin"),
                ),
            ),
            OperationRequest("remove_player", RemovePlayerInput(confirm_player_ids[0])),
        ],
        context=HUMAN,
    )
    assert confirm_group.confirmation_policy is ConfirmationPolicy.CONFIRM
    snapshot = confirm_service.get_tournament()
    history = confirm_service.audit_history()
    clock_before = confirm_clock.calls

    with pytest.raises(GroupConfirmationRequiredError) as missing:
        confirm_client.execute_group(confirm_group.group_id)
    assert isinstance(missing.value, ConfirmationRequiredError)
    assert isinstance(missing.value, ProposalError)
    assert missing.value.group_id == confirm_group.group_id
    assert missing.value.proposal_id == confirm_group.group_id
    assert missing.value.operation == "proposal_group"
    assert missing.value.operations == ("add_player", "remove_player")
    assert confirm_service.get_tournament() == snapshot
    assert confirm_service.audit_history() == history
    assert confirm_clock.calls == clock_before

    denial = RecordingGroupHandler(ConfirmationDecision.DENY)
    with pytest.raises(GroupConfirmationDeniedError) as denied:
        confirm_client.execute_group(confirm_group.group_id, handler=denial)
    assert isinstance(denied.value, ConfirmationDeniedError)
    assert isinstance(denied.value, ProposalError)
    assert denied.value.group_id == confirm_group.group_id
    assert denial.previews == [confirm_group.preview]
    assert confirm_service.get_tournament() == snapshot
    assert confirm_service.audit_history() == history
    assert confirm_clock.calls == clock_before

    approval = RecordingGroupHandler(ConfirmationDecision.APPROVE)
    result = confirm_client.execute_group(confirm_group.group_id, handler=approval)
    assert result.ok
    assert result.confirmation_policy is ConfirmationPolicy.CONFIRM
    assert approval.previews == [confirm_group.preview]
    assert confirm_service.get_tournament() == confirm_group.target_tournament
    assert len(confirm_service.audit_history()) == len(history) + 2
    assert confirm_clock.calls == clock_before + 2
    assert confirm_tournament.state_version == snapshot.state_version

    # Repeated confirmation returns already-executed without another handler call.
    repeated_handler = RecordingGroupHandler(ConfirmationDecision.DENY)
    repeated = confirm_client.confirm_group(confirm_group.group_id, handler=repeated_handler)
    assert repeated.already_executed is True
    assert repeated_handler.previews == []
    assert all(item.already_executed for item in repeated.items)
    assert confirm_service.get_tournament() == confirm_group.target_tournament
    assert len(confirm_service.audit_history()) == len(history) + 2
    assert confirm_clock.calls == clock_before + 2

    # CONFIRM-approved single-item group and AutoConfirmHandler both work.
    single_service, _, single_clock, _ = _new_service()
    _, _, single_player_ids = _populated(single_service)
    single_client = ProposalClient(single_service)
    single_group = single_client.create_group(
        [OperationRequest("remove_player", RemovePlayerInput(single_player_ids[0]))],
        context=AUTOMATED,
    )
    assert single_group.confirmation_policy is ConfirmationPolicy.CONFIRM
    assert len(single_group.items) == 1
    single_result = single_client.run_group(
        [OperationRequest("remove_player", RemovePlayerInput(single_player_ids[1]))],
        context=AUTOMATED,
        handler=AutoConfirmHandler(),
    )
    assert single_result.ok
    assert single_result.actor == AUTOMATED.actor
    assert single_result.source is ChangeSource.AUTOMATED
    assert len(single_service.get_tournament().divisions[0].players) == 3
    assert single_clock.calls > 0


def test_group_policy_ignores_rejected_confirm_candidates_and_empty_group_behavior() -> None:
    service, _, clock, _ = _new_service()
    _populated(service)
    client = ProposalClient(
        service,
        proposal_id_factory=FixedProposalIds(),
        group_id_factory=FixedGroupIds(),
    )
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    # A rejected CONFIRM candidate does not affect the aggregate policy.
    mixed = client.create_group(
        [
            OperationRequest("remove_player", {"not": "an input"}),
            OperationRequest("add_division", AddDivisionInput("Premier")),
        ],
        context=HUMAN,
    )
    assert mixed.confirmation_policy is ConfirmationPolicy.NONE
    assert len(mixed.failures) == 1
    assert len(mixed.items) == 1
    assert mixed.failures[0].operation == "remove_player"
    assert mixed.failures[0].error_category is ErrorCategory.INVALID_INPUT

    # Empty accepted group: NONE policy, planning failures preserved, no writes/clock.
    empty = client.create_group(
        [
            OperationRequest("unknown_operation", object()),
            OperationRequest("add_division", AddDivisionInput(name=123)),  # type: ignore[arg-type]
        ],
        context=HUMAN,
    )
    assert empty.items == ()
    assert len(empty.failures) == 2
    assert empty.confirmation_policy is ConfirmationPolicy.NONE
    assert empty.target_state_version == snapshot.state_version
    assert empty.preview.items == ()
    assert empty.preview.failures == empty.failures
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before

    handler = RecordingGroupHandler(ConfirmationDecision.DENY)
    empty_result = client.execute_group(empty.group_id, handler=handler)
    assert isinstance(empty_result, ProposalGroupExecutionResult)
    assert empty_result.items == ()
    assert empty_result.planning_failures == empty.failures
    assert empty_result.failures == empty.failures
    assert empty_result.already_executed is False
    assert empty_result.tournament == snapshot
    assert empty_result.state_version == snapshot.state_version
    assert empty_result.ok is False
    assert handler.previews == []
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before

    repeated_empty = client.execute_group(empty.group_id, handler=handler)
    assert repeated_empty.already_executed is True
    assert repeated_empty.items == ()
    assert handler.previews == []
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before

    # Empty-repository empty group has no target version and still does not create.
    empty_repo = ProposalClient(_new_service()[0])
    initial_empty = empty_repo.create_group(
        [OperationRequest("add_division", AddDivisionInput("Open"))],
        context=HUMAN,
    )
    assert initial_empty.base_state_version is None
    assert initial_empty.target_state_version is None
    assert initial_empty.is_initial is True
    assert len(initial_empty.failures) == 1
    assert initial_empty.failures[0].error_category is ErrorCategory.NOT_FOUND


def test_group_stale_items_are_rejected_without_writes_clock_or_replanning() -> None:
    service, _, clock, _ = _new_service()
    _, division_id, _ = _populated(service)
    client = ProposalClient(service, proposal_id_factory=FixedProposalIds())
    group = client.create_group(
        [
            OperationRequest("add_division", AddDivisionInput("Premier")),
            OperationRequest(
                "add_player",
                AddPlayerInput(division_id=division_id, details=confirmed_player("Erin")),
            ),
        ],
        context=HUMAN,
    )
    assert len(group.items) == 2

    # External state change after planning makes both items stale.
    service.reconfigure_tournament(default_bye_spread=75, context=HUMAN)
    current = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    result = client.execute_group(group.group_id)

    assert result.ok is False
    assert result.already_executed is False
    assert result.tournament == current
    assert result.state_version == current.state_version
    assert result.execution_failures == result.failures
    assert [item.status for item in result.items] == [
        ProposalGroupItemExecutionStatus.STALE,
        ProposalGroupItemExecutionStatus.STALE,
    ]
    for item_result in result.items:
        assert item_result.already_executed is False
        assert item_result.tournament is None
        assert item_result.state_version is None
        assert item_result.audit_entry is None
        assert item_result.stale is True
        assert item_result.failure is not None
        assert item_result.failure.error_name == "StaleProposalError"
        assert item_result.failure.error_category is ErrorCategory.STATE_CONFLICT
        assert isinstance(item_result.failure.error, ProposalError)
        assert item_result.failure.context["base_state_version"] == (
            group.items[item_result.index].base_state_version
        )
        assert item_result.failure.context["current_state_version"] == current.state_version
    assert service.get_tournament() == current
    assert service.audit_history() == history
    assert clock.calls == clock_before

    repeated = client.execute_group(group.group_id)
    assert [item.status for item in repeated.items] == [
        ProposalGroupItemExecutionStatus.STALE,
        ProposalGroupItemExecutionStatus.STALE,
    ]
    assert repeated.already_executed is False
    assert service.get_tournament() == current
    assert service.audit_history() == history
    assert clock.calls == clock_before


def test_partial_group_execution_and_fresh_remaining_item_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _, clock, _ = _new_service()
    base, division_id, _ = _populated(service)
    client = ProposalClient(service, proposal_id_factory=FixedProposalIds())
    group = client.create_group(
        [
            OperationRequest("add_division", AddDivisionInput("Premier")),
            OperationRequest(
                "add_player",
                AddPlayerInput(division_id=division_id, details=confirmed_player("Erin")),
            ),
        ],
        context=HUMAN,
    )
    original_apply = client._dispatcher.apply
    calls = 0

    def apply_with_one_failure(
        plan: MutationPlan,
        context: RequestContext,
        *,
        extra_details: AuditDetails = (),
    ) -> Tournament:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RepositoryInvariantError("simulated item commit failure")
        return original_apply(plan, context, extra_details=extra_details)

    monkeypatch.setattr(client._dispatcher, "apply", apply_with_one_failure)
    clock_before = clock.calls
    history_before = service.audit_history()

    first = client.execute_group(group.group_id)

    assert first.ok is False
    assert first.items[0].status is ProposalGroupItemExecutionStatus.EXECUTED
    assert first.items[0].state_version == base.state_version + 1
    assert first.items[1].status is ProposalGroupItemExecutionStatus.FAILED
    assert first.items[1].failure is not None
    assert first.items[1].failure.error_name == "RepositoryInvariantError"
    assert first.items[1].failure.error_category is ErrorCategory.REPOSITORY_INVARIANT
    assert first.tournament == group.items[0].plan.target
    assert service.get_tournament() == group.items[0].plan.target
    assert len(service.audit_history()) == len(history_before) + 1
    assert clock.calls == clock_before + 1

    # Retrying does not reapply item 1; remaining fresh item 2 executes against its
    # exact captured base (which still matches the repository).
    second = client.execute_group(group.group_id)

    assert second.ok is True
    assert second.items[0].status is ProposalGroupItemExecutionStatus.ALREADY_EXECUTED
    assert second.items[0].already_executed is True
    assert second.items[0].state_version == base.state_version + 1
    assert second.items[1].status is ProposalGroupItemExecutionStatus.EXECUTED
    assert second.items[1].already_executed is False
    assert second.items[1].state_version == base.state_version + 2
    assert second.tournament == group.target_tournament
    assert service.get_tournament() == group.target_tournament
    assert len(service.audit_history()) == len(history_before) + 2
    assert clock.calls == clock_before + 2
    assert [entry.details_dict()["group_id"] for entry in service.audit_history()[-2:]] == [
        group.group_id,
        group.group_id,
    ]


def test_partial_group_stale_after_external_change_mid_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _, clock, _ = _new_service()
    base, _, _ = _populated(service)
    client = ProposalClient(service, proposal_id_factory=FixedProposalIds())
    group = client.create_group(
        [
            OperationRequest("add_division", AddDivisionInput("Premier")),
            OperationRequest("add_division", AddDivisionInput("Intermediate")),
        ],
        context=HUMAN,
    )
    original_apply = client._dispatcher.apply
    calls = 0

    def apply_then_external_change(
        plan: MutationPlan,
        context: RequestContext,
        *,
        extra_details: AuditDetails = (),
    ) -> Tournament:
        nonlocal calls
        result = original_apply(plan, context, extra_details=extra_details)
        calls += 1
        if calls == 1:
            service.reconfigure_tournament(default_bye_spread=60, context=HUMAN)
        return result

    monkeypatch.setattr(client._dispatcher, "apply", apply_then_external_change)
    history_before = service.audit_history()
    external_clock_before = clock.calls

    result = client.execute_group(group.group_id)

    assert result.items[0].status is ProposalGroupItemExecutionStatus.EXECUTED
    assert result.items[1].status is ProposalGroupItemExecutionStatus.STALE
    assert result.items[1].failure is not None
    assert result.items[1].failure.error_name == "StaleProposalError"
    assert service.get_tournament().state_version == base.state_version + 2
    assert service.get_tournament().default_bye_spread == 60
    assert len(service.audit_history()) == len(history_before) + 2
    assert [entry.operation for entry in service.audit_history()[-2:]] == [
        "division.add",
        "tournament.reconfigure",
    ]
    assert clock.calls == external_clock_before + 2
    assert service.get_tournament().divisions[-1].name == "Premier"
    assert all(division.name != "Intermediate" for division in service.get_tournament().divisions)

    # Repeating after external mutation reports item 1 already-executed and item 2 stale.
    clock_after = clock.calls
    history_after = service.audit_history()
    repeated = client.execute_group(group.group_id)
    assert repeated.items[0].status is ProposalGroupItemExecutionStatus.ALREADY_EXECUTED
    assert repeated.items[1].status is ProposalGroupItemExecutionStatus.STALE
    assert service.get_tournament().default_bye_spread == 60
    assert service.audit_history() == history_after
    assert clock.calls == clock_after


def test_group_audit_metadata_is_collision_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    service, _, _, _ = _new_service()
    _create(service)
    original_plan_against = service._plan_against

    def plan_with_reserved_details(
        operation: str,
        arguments: object,
        *,
        base: Tournament | None,
    ) -> object:
        plan = original_plan_against(operation, arguments, base=base)
        return replace(
            plan,
            details=(
                *plan.details,
                ("proposal_id", "planned-proposal"),
                ("group_id", "planned-group"),
                ("group_item_index", "planned-group-item"),
                ("item_index", "planned-item"),
            ),
        )

    monkeypatch.setattr(service, "_plan_against", plan_with_reserved_details)
    client = ProposalClient(
        service,
        proposal_id_factory=FixedProposalIds(),
        group_id_factory=FixedGroupIds(),
    )
    group = client.create_group(
        [OperationRequest("add_division", AddDivisionInput("Open"))],
        context=HUMAN,
    )
    item = group.items[0]
    assert dict(item.change_details)["proposal_id"] == "planned-proposal"
    assert dict(item.change_details)["group_id"] == "planned-group"
    assert dict(item.change_details)["group_item_index"] == "planned-group-item"
    assert dict(item.change_details)["item_index"] == "planned-item"

    result = client.execute_group(group.group_id)

    entry = service.audit_history()[-1]
    details = entry.details_dict()
    assert entry.details[: len(item.change_details)] == item.change_details
    assert details["proposal_id"] == "planned-proposal"
    assert details["proposal_id_2"] == item.proposal_id
    assert details["group_id"] == "planned-group"
    assert details["group_id_2"] == group.group_id
    assert details["group_item_index"] == "planned-group-item"
    assert details["group_item_index_2"] == item.index
    assert details["item_index"] == "planned-item"
    assert details["item_index_2"] == item.index
    assert result.items[0].audit_entry == entry


def test_unknown_group_and_item_ids_raise_distinct_typed_errors() -> None:
    service, _, _, _ = _new_service()
    client = ProposalClient(
        service,
        proposal_id_factory=FixedProposalIds(),
        group_id_factory=FixedGroupIds(),
    )
    group = client.create_group(
        [OperationRequest("add_division", AddDivisionInput("Open"))],
        context=HUMAN,
    )

    with pytest.raises(UnknownProposalGroupError) as unknown_group:
        client.get_group("missing-group")
    assert isinstance(unknown_group.value, ProposalGroupError)
    assert isinstance(unknown_group.value, ProposalError)
    assert isinstance(unknown_group.value, UnknownProposalError)
    assert unknown_group.value.group_id == "missing-group"
    assert unknown_group.value.proposal_id == "missing-group"

    with pytest.raises(UnknownProposalGroupError):
        client.preview_group("missing-group")
    with pytest.raises(UnknownProposalGroupError):
        client.execute_group("missing-group")
    with pytest.raises(UnknownProposalGroupError):
        client.get_group_item("missing-group", "proposal-1")

    with pytest.raises(UnknownGroupItemError) as unknown_item:
        client.get_group_item(group.group_id, "missing-item")
    assert isinstance(unknown_item.value, ProposalGroupError)
    assert isinstance(unknown_item.value, ProposalError)
    assert isinstance(unknown_item.value, UnknownProposalError)
    assert unknown_item.value.group_id == group.group_id
    assert unknown_item.value.item_id == "missing-item"
    assert unknown_item.value.proposal_id == "missing-item"
    with pytest.raises(UnknownGroupItemError):
        client.preview_group_item(group.group_id, "missing-item")
    with pytest.raises(UnknownGroupItemError):
        client.get_group_item("missing-item")


def test_run_group_convenience_and_single_proposal_semantics_remain_unchanged() -> None:
    service, _, clock, _ = _new_service()
    _create(service)
    client = ProposalClient(
        service,
        proposal_id_factory=FixedProposalIds(),
        group_id_factory=FixedGroupIds(),
    )
    history_before = service.audit_history()
    clock_before = clock.calls

    result = client.run_group(
        [
            OperationRequest("add_division", AddDivisionInput("Open")),
            OperationRequest("add_division", AddDivisionInput("Intermediate")),
        ],
        context=HUMAN,
    )

    assert result.ok
    assert result.group_id == "group-1"
    assert result.state_version == 3
    assert service.get_tournament() == result.tournament
    assert len(service.audit_history()) == len(history_before) + 2
    assert clock.calls == clock_before + 2
    for entry in service.audit_history()[-2:]:
        details = entry.details_dict()
        assert "group_id" in details
        assert "group_item_index" in details
        assert "proposal_id" in details
    assert len(client.list_proposals()) == 0
    assert len(client.list_groups()) == 1

    # Single-proposal create/preview/execute/audit semantics are unchanged.
    proposal = client.create_proposal(
        "add_division",
        AddDivisionInput("Novice"),
        context=HUMAN,
    )
    assert proposal.proposal_id == "proposal-3"
    assert client.list_proposals() == (proposal,)
    preview = client.preview(proposal.proposal_id)
    assert preview == proposal.preview
    single_clock_before = clock.calls
    proposal_result = client.execute(proposal.proposal_id)
    assert proposal_result.state_version == 4
    assert clock.calls == single_clock_before + 1
    entry = service.audit_history()[-1]
    assert entry.details == (*proposal.change_details, ("proposal_id", proposal.proposal_id))
    assert "group_id" not in entry.details_dict()
    assert "group_item_index" not in entry.details_dict()
    assert "item_index" not in entry.details_dict()
    repeated = client.confirm(proposal.proposal_id)
    assert repeated.already_executed is True
    assert repeated.state_version == proposal_result.state_version
    assert clock.calls == single_clock_before + 1


def test_confirm_group_after_state_change_requires_handler_then_reports_stale_items() -> None:
    service, _, clock, _ = _new_service()
    _, division_id, player_ids = _populated(service)
    client = ProposalClient(service, proposal_id_factory=FixedProposalIds())
    group = client.create_group(
        [
            OperationRequest("add_player", AddPlayerInput(division_id, confirmed_player("Erin"))),
            OperationRequest("remove_player", RemovePlayerInput(player_ids[0])),
        ],
        context=HUMAN,
    )
    assert group.confirmation_policy is ConfirmationPolicy.CONFIRM
    service.reconfigure_tournament(default_bye_spread=90, context=HUMAN)
    current = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    with pytest.raises(GroupConfirmationRequiredError):
        client.execute_group(group.group_id)
    assert service.get_tournament() == current
    assert service.audit_history() == history
    assert clock.calls == clock_before

    handler = RecordingGroupHandler(ConfirmationDecision.APPROVE)
    result = client.execute_group(group.group_id, handler=handler)
    assert handler.previews == [group.preview]
    assert [item.status for item in result.items] == [
        ProposalGroupItemExecutionStatus.STALE,
        ProposalGroupItemExecutionStatus.STALE,
    ]
    assert result.tournament == current
    assert service.get_tournament() == current
    assert service.audit_history() == history
    assert clock.calls == clock_before


def test_group_id_falls_back_to_proposal_id_factory_when_not_separately_supplied() -> None:
    service, _, _, _ = _new_service()
    _create(service)
    client = ProposalClient(service, proposal_id_factory=FixedProposalIds())

    first = client.create_group(
        [OperationRequest("add_division", AddDivisionInput("Open"))],
        context=HUMAN,
    )
    second = client.create_group(
        [OperationRequest("add_division", AddDivisionInput("Intermediate"))],
        context=HUMAN,
    )

    assert first.group_id == "proposal-1"
    assert first.items[0].proposal_id == "proposal-2"
    assert second.group_id == "proposal-3"
    assert second.items[0].proposal_id == "proposal-4"
