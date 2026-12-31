from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import pytest

from dornkirk.application import (
    SEEDED_RANDOM_STRATEGY,
    Actor,
    AddDivisionInput,
    AddPlayerInput,
    AuditHistoryInput,
    AutoConfirmHandler,
    ChangeSource,
    ConfirmationDecision,
    ConfirmationDeniedError,
    ConfirmationPolicy,
    ConfirmationRequiredError,
    CreateTournamentInput,
    DenyConfirmationHandler,
    GetDivisionRoundsInput,
    GetDivisionStandingsInput,
    GetRoundInput,
    GetTournamentInput,
    InMemoryTournamentRepository,
    InvalidOperationInputError,
    PairingError,
    PairRoundInput,
    Proposal,
    ProposalClient,
    ProposalError,
    ProposalPreview,
    RemovePlayerInput,
    RequestContext,
    SeededRandomOptions,
    StaleProposalError,
    StaleStateError,
    StartTournamentInput,
    TournamentNotFoundError,
    TournamentService,
    UnknownOperationError,
    UnknownProposalError,
    get_operation,
    resolve_player,
)
from dornkirk.domain import (
    DivisionId,
    DuplicateError,
    PlayerId,
    RoundNotFoundError,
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


class RecordingHandler:
    def __init__(self, decision: ConfirmationDecision = ConfirmationDecision.APPROVE) -> None:
        self.decision = decision
        self.previews: list[ProposalPreview] = []

    def confirm(self, preview: ProposalPreview) -> ConfirmationDecision:
        self.previews.append(preview)
        return self.decision


class ScriptedHandler:
    def __init__(self, decisions: tuple[ConfirmationDecision, ...]) -> None:
        self._decisions = list(decisions)
        self.previews: list[ProposalPreview] = []

    def confirm(self, preview: ProposalPreview) -> ConfirmationDecision:
        self.previews.append(preview)
        return self._decisions.pop(0)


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


def _populated(service: TournamentService) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    _create(service)
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for name in ("Alice", "Bob", "Cara", "Dan"):
        tournament = service.add_player(division_id, confirmed_player(name), context=HUMAN)
    player_ids = tuple(player.id for player in tournament.divisions[0].players)
    return tournament, division_id, player_ids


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


def test_create_proposal_and_preview_are_typed_and_side_effect_free() -> None:
    service, _, clock, generator = _new_service()
    ids = FixedProposalIds()
    client = ProposalClient(service, proposal_id_factory=ids)
    arguments = CreateTournamentInput(
        name="Spring Open",
        ruleset=RULESET,
        planned_rounds=2,
    )

    proposal = client.create_proposal("create_tournament", arguments, context=HUMAN)

    assert isinstance(proposal, Proposal)
    assert ids.calls == 1
    assert proposal.proposal_id == "proposal-1"
    assert proposal.operation == "create_tournament"
    assert proposal.arguments == arguments
    assert proposal.context == HUMAN
    assert proposal.actor == HUMAN.actor
    assert proposal.source is ChangeSource.HUMAN
    assert proposal.confirmation_policy is ConfirmationPolicy.NONE
    assert proposal.base_state_version is None
    assert proposal.base_tournament_id is None
    assert proposal.target_state_version == 1
    assert proposal.base_tournament is None
    assert proposal.change_details == proposal.plan.details
    assert generator.tournament_ids == 1

    preview = client.preview(proposal.proposal_id)
    assert preview == proposal.preview
    assert preview.proposal_id == "proposal-1"
    assert preview.operation == "create_tournament"
    assert preview.description == get_operation("create_tournament").description
    assert preview.arguments == arguments
    assert preview.actor == HUMAN.actor
    assert preview.source is ChangeSource.HUMAN
    assert preview.context == HUMAN
    assert preview.confirmation_policy is ConfirmationPolicy.NONE
    assert preview.base_state_version is None
    assert preview.base_tournament_id is None
    assert preview.is_initial
    assert preview.target_state_version == 1
    assert preview.change_details == proposal.plan.details
    assert dict(preview.change_details)["name"] == "Spring Open"

    assert client.get_proposal("proposal-1") is proposal
    assert client.preview_proposal("proposal-1") == preview
    assert client.list_proposals() == (proposal,)
    assert _current_or_none(service) is None
    assert _history_or_empty(service) == ()
    assert clock.calls == 0


def test_non_initial_preview_captures_base_versions_and_answers_repeat_without_side_effects() -> (
    None
):
    service, _, clock, generator = _new_service()
    base = _create(service)
    clock_before = clock.calls
    client = ProposalClient(service)
    arguments = AddDivisionInput(name="Open")

    proposal = client.create_proposal("add_division", arguments, context=ASSISTANT)

    assert proposal.base_state_version == base.state_version == 1
    assert proposal.base_tournament_id == base.id
    assert proposal.base_tournament == base
    assert proposal.target_state_version == 2
    assert generator.division_ids == 1
    preview = proposal.preview
    assert not preview.is_initial
    assert preview.base_state_version == 1
    assert preview.base_tournament_id == base.id
    assert preview.actor == ASSISTANT.actor
    assert preview.source is ChangeSource.ASSISTANT
    assert preview.confirmation_policy is ConfirmationPolicy.NONE
    assert dict(preview.change_details)["name"] == "Open"
    assert dict(preview.change_details)["division_id"] == str(proposal.plan.target.divisions[0].id)

    assert service.get_tournament() == base
    assert len(service.audit_history()) == 1
    assert clock.calls == clock_before
    assert generator.division_ids == 1
    assert client.preview(proposal.proposal_id) == preview


def test_routine_policy_executes_without_invoking_supplied_handler_and_reuses_preview_ids() -> None:
    service, _, clock, generator = _new_service()
    base, _, _ = _populated(service)
    client = ProposalClient(service)
    proposal = client.create_proposal(
        "add_division", AddDivisionInput(name="Intermediate"), context=HUMAN
    )
    recording = RecordingHandler(ConfirmationDecision.DENY)
    clock_before = clock.calls
    division_ids_before = generator.division_ids
    history_before = service.audit_history()

    result = client.execute(proposal.proposal_id, handler=recording)

    assert result.proposal_id == proposal.proposal_id
    assert result.operation == "add_division"
    assert not result.already_executed
    assert result.tournament == proposal.plan.target
    assert (
        result.state_version
        == result.version
        == result.tournament.state_version
        == base.state_version + 1
    )
    assert recording.previews == []
    assert generator.division_ids == division_ids_before
    assert clock.calls == clock_before + 1
    assert service.get_tournament() == result.tournament
    history = service.audit_history()
    assert len(history) == len(history_before) + 1
    entry = history[-1]
    assert result.audit_entry == entry
    assert entry.version == result.state_version
    assert entry.operation == "division.add"
    assert entry.actor == HUMAN.actor
    assert entry.source is ChangeSource.HUMAN
    assert entry.details == (*proposal.change_details, ("proposal_id", proposal.proposal_id))
    assert result.tournament.divisions[-1].id == proposal.plan.target.divisions[-1].id


def test_deliberate_policy_requires_handler_and_denial_leaves_proposal_executable() -> None:
    service, _, clock, _ = _new_service()
    _, _, player_ids = _populated(service)
    client = ProposalClient(service, proposal_id_factory=FixedProposalIds())
    proposal = client.create_proposal(
        "remove_player",
        RemovePlayerInput(player_id=player_ids[0]),
        context=HUMAN,
    )
    assert proposal.confirmation_policy is ConfirmationPolicy.CONFIRM
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    with pytest.raises(ConfirmationRequiredError) as missing:
        client.execute(proposal.proposal_id)
    assert isinstance(missing.value, ProposalError)
    assert missing.value.proposal_id == proposal.proposal_id
    assert missing.value.operation == "remove_player"
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before

    denied = DenyConfirmationHandler()
    with pytest.raises(ConfirmationDeniedError) as denial:
        client.execute(proposal.proposal_id, handler=denied)
    assert isinstance(denial.value, ProposalError)
    assert denial.value.proposal_id == proposal.proposal_id
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before

    handler = ScriptedHandler((ConfirmationDecision.DENY, ConfirmationDecision.APPROVE))
    with pytest.raises(ConfirmationDeniedError):
        client.confirm(proposal.proposal_id, handler=handler)
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before
    assert handler.previews == [proposal.preview]

    result = client.confirm(proposal.proposal_id, handler=handler)
    assert not result.already_executed
    assert result.tournament == proposal.plan.target
    assert result.state_version == snapshot.state_version + 1
    assert handler.previews == [proposal.preview, proposal.preview]
    assert clock.calls == clock_before + 1
    entry = service.audit_history()[-1]
    assert entry.operation == "player.remove"
    assert entry.actor == HUMAN.actor
    assert entry.source is ChangeSource.HUMAN
    assert entry.details[-1] == ("proposal_id", proposal.proposal_id)
    assert entry.details[:-1] == proposal.change_details


def test_auto_confirm_handler_supports_automated_runner_context() -> None:
    service, _, clock, _ = _new_service()
    _populated(service)
    client = ProposalClient(service)
    proposal = client.create_proposal("start_tournament", StartTournamentInput(), context=AUTOMATED)
    clock_before = clock.calls

    result = client.execute(proposal.proposal_id, handler=AutoConfirmHandler())

    assert not result.already_executed
    assert clock.calls == clock_before + 1
    entry = service.audit_history()[-1]
    assert entry.actor == AUTOMATED.actor
    assert entry.source is ChangeSource.AUTOMATED
    assert dict(entry.details)["proposal_id"] == proposal.proposal_id
    assert result.tournament.status.value == "in_progress"


def test_executing_completed_proposal_is_idempotent_and_skips_handler() -> None:
    service, _, clock, _ = _new_service()
    _, _division_id, player_ids = _populated(service)
    client = ProposalClient(service)
    proposal = client.create_proposal(
        "remove_player",
        RemovePlayerInput(player_id=player_ids[0]),
        context=HUMAN,
    )
    handler = RecordingHandler()
    first = client.execute(proposal.proposal_id, handler=handler)
    history = service.audit_history()
    clock_after_first = clock.calls
    assert len(handler.previews) == 1
    assert history[-1].details[-1] == ("proposal_id", proposal.proposal_id)

    second_handler = RecordingHandler(ConfirmationDecision.DENY)
    second = client.execute(proposal.proposal_id, handler=second_handler)
    assert second.already_executed
    assert second.tournament == first.tournament
    assert second.state_version == first.state_version
    assert second.audit_entry == first.audit_entry
    assert second_handler.previews == []
    assert service.audit_history() == history
    assert clock.calls == clock_after_first

    # Repeated confirmation without a handler also returns already-executed.
    third = client.confirm(proposal.proposal_id)
    assert third.already_executed
    assert third.state_version == first.state_version
    assert service.audit_history() == history
    assert clock.calls == clock_after_first

    # Even after later changes, the original recorded outcome/version is returned.
    service.add_division("Intermediate", context=HUMAN)
    advanced = service.get_tournament()
    advanced_history = service.audit_history()
    clock_after_direct = clock.calls
    fourth = client.execute(proposal.proposal_id)
    assert fourth.already_executed
    assert fourth.tournament == first.tournament
    assert fourth.state_version == first.state_version
    assert service.get_tournament() == advanced
    assert service.audit_history() == advanced_history
    assert clock.calls == clock_after_direct


def test_stale_proposal_is_rejected_without_writes_handler_call_or_clock_read() -> None:
    service, _, clock, _ = _new_service()
    _, _, player_ids = _populated(service)
    client = ProposalClient(service)
    proposal = client.create_proposal(
        "remove_player",
        RemovePlayerInput(player_id=player_ids[0]),
        context=HUMAN,
    )
    service.reconfigure_tournament(default_bye_spread=75, context=HUMAN)
    current = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls
    handler = RecordingHandler()

    with pytest.raises(StaleProposalError) as stale:
        client.execute(proposal.proposal_id, handler=handler)

    error = stale.value
    assert isinstance(error, ProposalError)
    assert not isinstance(error, StaleStateError)
    assert error.proposal_id == proposal.proposal_id
    assert error.operation == "remove_player"
    assert error.base_state_version == proposal.base_state_version
    assert error.current_state_version == current.state_version
    assert error.base_tournament_id == proposal.base_tournament_id
    assert error.current_tournament_id == current.id
    assert proposal.proposal_id in str(error)
    assert handler.previews == []
    assert service.get_tournament() == current
    assert service.audit_history() == history
    assert clock.calls == clock_before


def test_stale_initial_create_proposal_is_rejected_and_not_applied() -> None:
    service, _, clock, _ = _new_service()
    client = ProposalClient(service)
    proposal = client.create_proposal(
        "create_tournament",
        CreateTournamentInput(name="Planned Open", ruleset=RULESET, planned_rounds=2),
        context=HUMAN,
    )
    _create(service)
    current = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    with pytest.raises(StaleProposalError) as stale:
        client.execute(proposal.proposal_id)

    assert stale.value.base_state_version is None
    assert stale.value.current_state_version == 1
    assert stale.value.base_tournament_id is None
    assert stale.value.current_tournament_id == current.id
    assert service.get_tournament() == current
    assert service.audit_history() == history
    assert clock.calls == clock_before


def test_unknown_query_and_invalid_proposals_preserve_distinct_typed_errors() -> None:
    service, _, clock, _ = _new_service()
    _, division_id, _ = _populated(service)
    ids = FixedProposalIds()
    client = ProposalClient(service, proposal_id_factory=ids)
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    with pytest.raises(UnknownOperationError):
        client.create_proposal("not_an_operation", GetTournamentInput(), context=HUMAN)
    assert ids.calls == 0

    with pytest.raises(InvalidOperationInputError):
        client.create_proposal("get_tournament", GetTournamentInput(), context=HUMAN)

    with pytest.raises(InvalidOperationInputError) as malformed:
        client.create_proposal("add_division", AddDivisionInput(name=123), context=HUMAN)  # type: ignore[arg-type]
    assert malformed.value.operation == "add_division"
    assert malformed.value.field == "name"

    with pytest.raises(DuplicateError):
        client.create_proposal(
            "add_player",
            AddPlayerInput(
                division_id=division_id,
                details=confirmed_player("Number One Again"),
                display_number=1,
            ),
            context=HUMAN,
        )
    assert ids.calls == 0
    assert client.list_proposals() == ()
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before

    with pytest.raises(UnknownProposalError) as unknown:
        client.preview("missing-proposal")
    assert unknown.value.proposal_id == "missing-proposal"
    with pytest.raises(UnknownProposalError):
        client.execute("missing-proposal")


def test_proposal_planning_preserves_pairing_error_diagnostics() -> None:
    service, _, clock, _ = _new_service()
    _, division_id, _ = _populated(service)
    service.start_tournament(context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    client = ProposalClient(service)
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    with pytest.raises(PairingError) as error:
        client.create_proposal(
            "pair_round",
            PairRoundInput(
                division_id=division_id,
                round_number=1,
                strategy=SEEDED_RANDOM_STRATEGY,
                options=SeededRandomOptions(),
                seed=None,
            ),
            context=HUMAN,
        )

    assert error.value.diagnostics[0].code.value == "seed_required"
    assert error.value.diagnostics[0].context == {
        "strategy": "seeded_random",
        "version": "1",
    }
    assert client.list_proposals() == ()
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before


def test_query_dispatch_through_client_has_no_persistent_side_effects() -> None:
    service, _, clock, _ = _new_service()
    _, division_id, _ = _populated(service)
    client = ProposalClient(service)
    snapshot = service.get_tournament()
    history = service.audit_history()
    clock_before = clock.calls

    assert client.query("get_tournament", GetTournamentInput()) == snapshot
    assert client.query("audit_history", AuditHistoryInput()) == history
    assert client.query(
        "get_division_rounds", GetDivisionRoundsInput(division_id=division_id)
    ) == service.get_division_rounds(division_id)
    assert client.query(
        "get_division_standings", GetDivisionStandingsInput(division_id=division_id)
    ) == service.get_division_standings(division_id)
    with pytest.raises(RoundNotFoundError):
        client.query(
            "get_round",
            GetRoundInput(division_id=division_id, round_number=1),
        )

    assert service.get_tournament() == snapshot
    assert service.audit_history() == history
    assert clock.calls == clock_before
    assert client.list_proposals() == ()


def test_reference_errors_remain_distinct_from_proposal_errors() -> None:
    from dornkirk.application import AmbiguousReferenceError, ReferenceNotFoundError

    service, _, _, _ = _new_service()
    _create(service)
    service.add_division("Open", context=HUMAN)
    tournament = service.add_division("Intermediate", context=HUMAN)
    open_id = tournament.divisions[0].id
    intermediate_id = tournament.divisions[1].id
    service.add_player(open_id, confirmed_player("Alex"), context=HUMAN)
    tournament = service.add_player(intermediate_id, confirmed_player("Alex"), context=HUMAN)

    with pytest.raises(AmbiguousReferenceError):
        resolve_player(tournament, name="Alex")
    with pytest.raises(ReferenceNotFoundError):
        resolve_player(tournament, name="Nobody")


def test_proposal_audit_details_avoid_collision_with_planned_proposal_id_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _, _, _ = _new_service()
    _create(service)
    original_plan_for = service._plan_for

    def plan_with_reserved_detail(operation: str, arguments: object) -> object:
        plan = original_plan_for(operation, arguments)
        return replace(plan, details=(*plan.details, ("proposal_id", "planned-detail")))

    monkeypatch.setattr(service, "_plan_for", plan_with_reserved_detail)
    client = ProposalClient(service, proposal_id_factory=FixedProposalIds())
    proposal = client.create_proposal("add_division", AddDivisionInput(name="Open"), context=HUMAN)
    assert dict(proposal.change_details)["proposal_id"] == "planned-detail"

    result = client.execute(proposal.proposal_id)

    entry = service.audit_history()[-1]
    details = entry.details_dict()
    assert details["proposal_id"] == "planned-detail"
    assert details["proposal_id_2"] == proposal.proposal_id
    assert entry.details[: len(proposal.change_details)] == proposal.change_details
    assert result.audit_entry == entry


def test_run_convenience_executes_routine_operation_in_one_call() -> None:
    service, _, _, _ = _new_service()
    _create(service)
    client = ProposalClient(service)

    result = client.run("add_division", AddDivisionInput(name="Open"), context=HUMAN)

    assert not result.already_executed
    assert result.operation == "add_division"
    assert service.get_tournament() == result.tournament
    assert service.audit_history()[-1].details_dict()["proposal_id"] == result.proposal_id


def test_proposal_client_default_factory_generates_uuid_strings() -> None:
    service, _, _, _ = _new_service()
    client = ProposalClient(service)
    first = client.create_proposal(
        "create_tournament",
        CreateTournamentInput(name="First", ruleset=RULESET, planned_rounds=1),
        context=HUMAN,
    )
    second = client.create_proposal(
        "create_tournament",
        CreateTournamentInput(name="Second", ruleset=RULESET, planned_rounds=1),
        context=HUMAN,
    )
    assert UUID(first.proposal_id).version == 4
    assert UUID(second.proposal_id).version == 4
    assert first.proposal_id != second.proposal_id
