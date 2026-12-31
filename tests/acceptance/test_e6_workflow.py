from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from dornkirk.application import (
    SEEDED_RANDOM_STRATEGY,
    Actor,
    AddDivisionInput,
    AddPlayerInput,
    AmbiguousReferenceError,
    AuditHistoryInput,
    AutoConfirmHandler,
    ChangeSource,
    ConfirmationDeniedError,
    ConfirmationPolicy,
    ConfirmationRequiredError,
    CreateRoundInput,
    CreateTournamentInput,
    DenyConfirmationHandler,
    DiagnosticCode,
    GetDivisionRoundsInput,
    GetDivisionStandingsInput,
    GetRoundInput,
    GetTournamentInput,
    InvalidOperationInputError,
    OperationDispatcher,
    PairingError,
    PairRoundInput,
    Proposal,
    ProposalClient,
    ProposalExecutionResult,
    ProposalPreview,
    RecordGameResultInput,
    ReferenceNotFoundError,
    RequestContext,
    SeededRandomOptions,
    SetDraftRoundInput,
    StaleProposalError,
    StaleStateError,
    StartRoundInput,
    StartTournamentInput,
    TournamentNotFoundError,
    TournamentService,
    UnknownOperationError,
    UnknownProposalError,
    resolve_division,
    resolve_player,
)
from dornkirk.domain import (
    Board,
    DivisionId,
    DuplicateError,
    PlayerId,
    RulesetRef,
    Tournament,
    TournamentId,
)
from dornkirk.storage import SqliteTournamentRepository
from tests.support import confirmed_player

NOW = datetime(2026, 5, 2, 9, 15, tzinfo=UTC)
WESPA_0_1 = RulesetRef("wespa", "0.1")
HUMAN = RequestContext(Actor("local-director", "Local Tournament Director"), ChangeSource.HUMAN)
ASSISTANT = RequestContext(Actor("assistant", "Dornkirk Assistant"), ChangeSource.ASSISTANT)
AUTOMATED = RequestContext(Actor("e4-runner", "Automated Runner"), ChangeSource.AUTOMATED)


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

    def new_tournament_id(self) -> TournamentId:
        self._tournament_value += 1
        return TournamentId(UUID(int=self._tournament_value))

    def new_division_id(self) -> DivisionId:
        self._division_value += 1
        return DivisionId(UUID(int=self._division_value))

    def new_player_id(self) -> PlayerId:
        self._player_value += 1
        return PlayerId(UUID(int=self._player_value))


class ProposalIdFactory:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return f"e6-proposal-{self.calls}"


def _service(
    repository: SqliteTournamentRepository,
    clock: CountingClock,
) -> TournamentService:
    return TournamentService(
        repository,
        clock=clock,
        id_generator=SequentialIdGenerator(),
    )


def _unchanged(
    service: TournamentService,
    tournament: Tournament,
    history: tuple[object, ...],
    clock: CountingClock,
    clock_calls: int,
) -> None:
    assert service.get_tournament() == tournament
    assert service.audit_history() == history
    assert clock.calls == clock_calls


def test_e6_headless_proposal_workflow_persists_attribution_and_idempotency(tmp_path: Path) -> None:
    database_path = tmp_path / "spring-e6.db"

    with SqliteTournamentRepository.create_file(database_path) as repository:
        clock = CountingClock()
        service = _service(repository, clock)
        ids = ProposalIdFactory()
        client = ProposalClient(service, proposal_id_factory=ids)
        assert clock.calls == 0

        # Routine proposal: create the tournament without any confirmation handler.
        create_proposal = client.create_proposal(
            "create_tournament",
            CreateTournamentInput(
                name="Dornkirk Spring E6 Open",
                ruleset=WESPA_0_1,
                planned_rounds=1,
            ),
            context=HUMAN,
        )
        create_preview = client.preview(create_proposal.proposal_id)
        assert isinstance(create_preview, ProposalPreview)
        assert create_preview.proposal_id == create_proposal.proposal_id
        assert create_preview.confirmation_policy is ConfirmationPolicy.NONE
        assert create_preview.is_initial
        assert create_preview.base_state_version is None
        assert create_preview.target_state_version == 1
        assert create_preview.actor == HUMAN.actor
        assert create_preview.source is ChangeSource.HUMAN
        with pytest.raises(TournamentNotFoundError):
            service.get_tournament()
        assert clock.calls == 0

        create_result = client.execute(create_proposal.proposal_id)
        assert not create_result.already_executed
        assert create_result.state_version == 1
        assert clock.calls == 1
        create_entry = service.audit_history()[-1]
        assert create_entry.operation == "tournament.create"
        assert create_entry.actor == HUMAN.actor
        assert create_entry.source is ChangeSource.HUMAN
        assert create_entry.details[:-1] == create_preview.change_details
        assert create_entry.details_dict()["proposal_id"] == create_proposal.proposal_id

        def routine(
            operation: str,
            arguments: object,
            *,
            context: RequestContext = HUMAN,
        ) -> tuple[Proposal, ProposalPreview, ProposalExecutionResult]:
            proposal = client.create_proposal(operation, arguments, context=context)
            preview = proposal.preview
            result = client.execute(proposal.proposal_id)
            assert not result.already_executed
            entry = service.audit_history()[-1]
            assert entry.actor == context.actor
            assert entry.source is context.source
            assert entry.details[:-1] == preview.change_details
            assert entry.details_dict()["proposal_id"] == proposal.proposal_id
            return proposal, preview, result

        open_proposal, open_preview, open_result = routine("add_division", AddDivisionInput("Open"))
        assert open_preview.base_state_version == create_result.state_version
        assert open_result.state_version == create_result.state_version + 1
        intermediate_proposal, _, intermediate_result = routine(
            "add_division", AddDivisionInput("Intermediate")
        )
        assert intermediate_result.state_version == open_result.state_version + 1

        tournament = service.get_tournament()
        open_division = resolve_division(tournament, "Open")
        intermediate_division = resolve_division(tournament, "Intermediate")
        open_id = open_division.id
        intermediate_id = intermediate_division.id

        assistant_proposal, _, _ = routine(
            "add_player",
            AddPlayerInput(division_id=intermediate_id, details=confirmed_player("Alex")),
            context=ASSISTANT,
        )
        for name in ("Alex", "Bob", "Cara", "Dan"):
            routine(
                "add_player",
                AddPlayerInput(division_id=open_id, details=confirmed_player(name)),
            )

        # A direct service call remains unchanged and records no proposal identity.
        direct_result = service.reconfigure_tournament(default_bye_spread=75, context=HUMAN)
        direct_entry = service.audit_history()[-1]
        assert direct_entry.version == direct_result.state_version
        assert direct_entry.operation == "tournament.reconfigure"
        assert "proposal_id" not in direct_entry.details_dict()

        # Error taxonomy: invalid input, ambiguous/not-found references, domain failure,
        # unknown operation, and unknown proposal are concrete and distinct.
        snapshot = service.get_tournament()
        history = service.audit_history()
        clock_before = clock.calls
        with pytest.raises(InvalidOperationInputError) as invalid_input:
            client.create_proposal(
                "add_division",
                AddDivisionInput(name=123),  # type: ignore[arg-type]
                context=HUMAN,
            )
        assert invalid_input.value.operation == "add_division"
        assert invalid_input.value.field == "name"
        with pytest.raises(UnknownOperationError):
            client.create_proposal("not_an_operation", GetTournamentInput(), context=HUMAN)
        with pytest.raises(DuplicateError):
            client.create_proposal(
                "add_player",
                AddPlayerInput(
                    division_id=open_id,
                    details=confirmed_player("Duplicate Number"),
                    display_number=1,
                ),
                context=HUMAN,
            )
        with pytest.raises(AmbiguousReferenceError) as ambiguous:
            resolve_player(snapshot, name="Alex")
        assert ambiguous.value.kind.value == "player"
        assert len(ambiguous.value.candidates) == 2
        with pytest.raises(ReferenceNotFoundError) as missing_reference:
            resolve_player(snapshot, name="Nobody")
        assert missing_reference.value.kind.value == "player"
        with pytest.raises(ReferenceNotFoundError):
            resolve_division(snapshot, "Novice")
        with pytest.raises(UnknownProposalError) as unknown_proposal:
            client.preview("missing-proposal")
        assert unknown_proposal.value.proposal_id == "missing-proposal"
        _unchanged(service, snapshot, history, clock, clock_before)

        # Deliberate confirmation: missing handler and denial write nothing; later
        # approval executes once with exactly one mutation and audit entry.
        start_proposal = client.create_proposal(
            "start_tournament", StartTournamentInput(), context=HUMAN
        )
        start_preview = client.preview(start_proposal.proposal_id)
        assert start_preview.confirmation_policy is ConfirmationPolicy.CONFIRM
        assert start_preview.base_state_version == snapshot.state_version
        assert start_preview.target_state_version == snapshot.state_version + 1
        assert clock.calls == clock_before

        with pytest.raises(ConfirmationRequiredError):
            client.execute(start_proposal.proposal_id)
        _unchanged(service, snapshot, history, clock, clock_before)
        with pytest.raises(ConfirmationDeniedError):
            client.execute(start_proposal.proposal_id, handler=DenyConfirmationHandler())
        _unchanged(service, snapshot, history, clock, clock_before)

        start_result = client.execute(start_proposal.proposal_id, handler=AutoConfirmHandler())
        assert not start_result.already_executed
        assert start_result.state_version == snapshot.state_version + 1
        assert start_result.tournament.status.value == "in_progress"
        assert clock.calls == clock_before + 1
        start_entry = service.audit_history()[-1]
        assert start_entry.operation == "tournament.start"
        assert start_entry.actor == HUMAN.actor
        assert start_entry.source is ChangeSource.HUMAN
        assert start_entry.details[:-1] == start_preview.change_details
        assert start_entry.details_dict()["proposal_id"] == start_proposal.proposal_id

        # Automated runner-style flow: routine round creation, pairing diagnostics on a
        # failed proposal, draft setup, and an auto-confirmed deliberate start_round.
        round_proposal, _, round_result = routine(
            "create_round",
            CreateRoundInput(division_id=open_id),
            context=AUTOMATED,
        )
        assert round_proposal.operation == "create_round"
        assert round_result.state_version == start_result.state_version + 1
        assert service.audit_history()[-1].source is ChangeSource.AUTOMATED

        snapshot = service.get_tournament()
        history = service.audit_history()
        clock_before = clock.calls
        with pytest.raises(PairingError) as pairing_error:
            client.create_proposal(
                "pair_round",
                PairRoundInput(
                    division_id=open_id,
                    round_number=1,
                    strategy=SEEDED_RANDOM_STRATEGY,
                    options=SeededRandomOptions(),
                    seed=None,
                ),
                context=AUTOMATED,
            )
        assert pairing_error.value.diagnostics[0].code is DiagnosticCode.SEED_REQUIRED
        _unchanged(service, snapshot, history, clock, clock_before)

        tournament = service.get_tournament()
        alex = resolve_player(tournament, name="Alex", division_id=open_id)
        bob = resolve_player(tournament, name="Bob", division_id=open_id)
        cara = resolve_player(tournament, name="Cara", division_id=open_id)
        dan = resolve_player(tournament, name="Dan", division_id=open_id)
        _, _, draft_result = routine(
            "set_draft_round",
            SetDraftRoundInput(
                division_id=open_id,
                round_number=1,
                boards=(
                    Board(1, (alex.id, bob.id)),
                    Board(2, (cara.id, dan.id)),
                ),
            ),
            context=AUTOMATED,
        )

        start_round_proposal = client.create_proposal(
            "start_round",
            StartRoundInput(division_id=open_id, round_number=1),
            context=AUTOMATED,
        )
        start_round_preview = client.preview(start_round_proposal.proposal_id)
        assert start_round_preview.confirmation_policy is ConfirmationPolicy.CONFIRM
        start_round_result = client.execute(
            start_round_proposal.proposal_id, handler=AutoConfirmHandler()
        )
        assert start_round_result.state_version == draft_result.state_version + 1
        assert service.audit_history()[-1].source is ChangeSource.AUTOMATED
        assert service.audit_history()[-1].actor == AUTOMATED.actor
        assert (
            service.audit_history()[-1].details_dict()["proposal_id"]
            == start_round_proposal.proposal_id
        )

        # Queries through the client have no persistent side effects.
        snapshot = service.get_tournament()
        history = service.audit_history()
        clock_before = clock.calls
        assert client.query("get_tournament", GetTournamentInput()) == snapshot
        assert client.query("audit_history", AuditHistoryInput()) == history
        assert client.query(
            "get_division_rounds",
            GetDivisionRoundsInput(division_id=open_id),
        ) == service.get_division_rounds(open_id)
        assert client.query(
            "get_round",
            GetRoundInput(division_id=open_id, round_number=1),
        ) == service.get_round(open_id, 1)
        assert client.query(
            "get_division_standings",
            GetDivisionStandingsInput(division_id=open_id),
        ) == service.get_division_standings(open_id)
        _unchanged(service, snapshot, history, clock, clock_before)

        # Preview -> state change -> stale rejection with no writes or clock read.
        stale_proposal = client.create_proposal(
            "record_game_result",
            RecordGameResultInput(
                division_id=open_id,
                round_number=1,
                board_number=1,
                score_1=410,
                score_2=350,
            ),
            context=HUMAN,
        )
        stale_preview = client.preview(stale_proposal.proposal_id)
        assert stale_preview.base_state_version == snapshot.state_version
        _, _, board_two_result = routine(
            "record_game_result",
            RecordGameResultInput(
                division_id=open_id,
                round_number=1,
                board_number=2,
                score_1=390,
                score_2=360,
            ),
        )
        current = service.get_tournament()
        history = service.audit_history()
        clock_before = clock.calls
        with pytest.raises(StaleProposalError) as stale:
            client.execute(stale_proposal.proposal_id, handler=AutoConfirmHandler())
        assert stale.value.proposal_id == stale_proposal.proposal_id
        assert stale.value.base_state_version == stale_preview.base_state_version
        assert stale.value.current_state_version == current.state_version
        assert stale.value.current_tournament_id == current.id
        assert stale.value.base_tournament_id == current.id
        _unchanged(service, current, history, clock, clock_before)
        assert board_two_result.state_version == current.state_version

        # Repeating a completed confirmation returns the original outcome and version
        # without a second mutation, audit entry, or clock read.
        _, _, final_board_result = routine(
            "record_game_result",
            RecordGameResultInput(
                division_id=open_id,
                round_number=1,
                board_number=1,
                score_1=410,
                score_2=350,
            ),
        )
        assert final_board_result.state_version == current.state_version + 1
        current = service.get_tournament()
        history = service.audit_history()
        clock_before = clock.calls
        repeated = client.confirm(start_proposal.proposal_id, handler=DenyConfirmationHandler())
        assert repeated.already_executed is True
        assert repeated.tournament == start_result.tournament
        assert repeated.state_version == start_result.state_version
        assert repeated.audit_entry == start_result.audit_entry
        _unchanged(service, current, history, clock, clock_before)
        repeated_round = client.execute(start_round_proposal.proposal_id)
        assert repeated_round.already_executed
        assert repeated_round.state_version == start_round_result.state_version
        _unchanged(service, current, history, clock, clock_before)

        # Persisted audit attribution and proposal identity before closing.
        final_tournament = service.get_tournament()
        final_history = service.audit_history()
        assert len(final_history) == final_tournament.state_version
        entries_by_proposal = {
            entry.details_dict()["proposal_id"]: entry
            for entry in final_history
            if "proposal_id" in entry.details_dict()
        }
        assert entries_by_proposal[create_proposal.proposal_id].actor == HUMAN.actor
        assert entries_by_proposal[create_proposal.proposal_id].source is ChangeSource.HUMAN
        assert (
            entries_by_proposal[open_proposal.proposal_id].details[:-1]
            == open_preview.change_details
        )
        assert entries_by_proposal[assistant_proposal.proposal_id].actor == ASSISTANT.actor
        assert entries_by_proposal[assistant_proposal.proposal_id].source is ChangeSource.ASSISTANT
        assert (
            entries_by_proposal[start_round_proposal.proposal_id].details[:-1]
            == start_round_preview.change_details
        )
        assert (
            entries_by_proposal[start_round_proposal.proposal_id].source is ChangeSource.AUTOMATED
        )
        assert {entry.source for entry in final_history} == {
            ChangeSource.HUMAN,
            ChangeSource.ASSISTANT,
            ChangeSource.AUTOMATED,
        }
        assert intermediate_proposal.proposal_id in entries_by_proposal
        assert "proposal_id" not in direct_entry.details_dict()

    reopened_clock = CountingClock()
    with SqliteTournamentRepository.open(database_path) as reopened_repository:
        reopened_service = _service(reopened_repository, reopened_clock)
        assert reopened_service.get_tournament() == final_tournament
        assert reopened_service.audit_history() == final_history
        reopened_entries = {
            entry.details_dict()["proposal_id"]: entry
            for entry in reopened_service.audit_history()
            if "proposal_id" in entry.details_dict()
        }
        assert reopened_entries[start_round_proposal.proposal_id].actor == AUTOMATED.actor
        assert reopened_entries[start_round_proposal.proposal_id].source is ChangeSource.AUTOMATED
        assert reopened_entries[assistant_proposal.proposal_id].source is ChangeSource.ASSISTANT

        # Proposals are session-scoped after restart; old plans still fail stale.
        reopened_client = ProposalClient(reopened_service)
        with pytest.raises(UnknownProposalError):
            reopened_client.preview(start_proposal.proposal_id)
        reopened_clock_before = reopened_clock.calls
        with pytest.raises(StaleStateError):
            OperationDispatcher(reopened_service).apply(stale_proposal.plan, HUMAN)
        assert reopened_clock.calls == reopened_clock_before
        assert reopened_service.get_tournament() == final_tournament
        assert reopened_service.audit_history() == final_history
