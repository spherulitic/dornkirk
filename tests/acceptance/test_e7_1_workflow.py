import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from dornkirk.application import (
    Actor,
    AddDivisionInput,
    AddPlayerInput,
    AuditHistoryInput,
    AutoConfirmHandler,
    ChangeSource,
    CreateTournamentInput,
    OperationDispatcher,
    OperationRequest,
    ProposalClient,
    RequestContext,
    StaleStateError,
    TournamentNotFoundError,
    TournamentService,
    UnknownProposalError,
    UnknownProposalGroupError,
)
from dornkirk.domain import (
    DivisionId,
    PlayerId,
    RulesetRef,
    TournamentId,
)
from dornkirk.storage import SqliteTournamentRepository
from tests.support import confirmed_player

NOW = datetime(2026, 6, 1, 10, 30, tzinfo=UTC)
RULESET = RulesetRef("wespa", "0.1")
HUMAN = RequestContext(Actor("local-director", "Local Tournament Director"), ChangeSource.HUMAN)
ASSISTANT = RequestContext(Actor("assistant", "Dornkirk Assistant"), ChangeSource.ASSISTANT)
AUTOMATED = RequestContext(Actor("e7-runner", "Automated Runner"), ChangeSource.AUTOMATED)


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
        self.division_ids = 0
        self.player_ids = 0

    def new_tournament_id(self) -> TournamentId:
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


class FixedIds:
    def __init__(self, prefix: str) -> None:
        self._prefix = prefix
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return f"{self._prefix}-{self.calls}"


def _service(
    repository: SqliteTournamentRepository,
    clock: CountingClock,
) -> TournamentService:
    return TournamentService(
        repository,
        clock=clock,
        id_generator=SequentialIdGenerator(),
    )


def test_e7_1_sequential_group_sqlite_copy_reopen_and_audit_round_trip(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "spring-e7-group.db"
    proposal_ids = FixedIds("proposal")
    group_ids = FixedIds("group")

    with SqliteTournamentRepository.create_file(database_path) as repository:
        clock = CountingClock()
        service = _service(repository, clock)
        client = ProposalClient(
            service,
            proposal_id_factory=proposal_ids,
            group_id_factory=group_ids,
        )
        with pytest.raises(TournamentNotFoundError):
            service.get_tournament()
        assert clock.calls == 0

        # Initial group: create tournament and immediately add a division against
        # the projected version-1 snapshot created by item 1.
        initial_group = client.create_group(
            [
                OperationRequest(
                    "create_tournament",
                    CreateTournamentInput(
                        name="Dornkirk Spring E7 Open",
                        ruleset=RULESET,
                        planned_rounds=1,
                    ),
                ),
                OperationRequest("add_division", AddDivisionInput("Open")),
            ],
            context=ASSISTANT,
        )
        assert initial_group.group_id == "group-1"
        assert initial_group.is_initial
        assert initial_group.base_state_version is None
        assert initial_group.target_state_version == 2
        assert [item.proposal_id for item in initial_group.items] == [
            "proposal-1",
            "proposal-2",
        ]
        assert initial_group.items[0].base_state_version is None
        assert initial_group.items[1].base_state_version == 1
        assert initial_group.items[1].base_tournament == initial_group.items[0].plan.target
        assert clock.calls == 0
        with pytest.raises(TournamentNotFoundError):
            service.get_tournament()
        with pytest.raises(TournamentNotFoundError):
            service.audit_history()

        initial_preview = client.preview_group(initial_group.group_id)
        assert initial_preview == initial_group.preview
        initial_result = client.execute_group(initial_group.group_id)
        assert initial_result.ok
        assert initial_result.state_version == 2
        assert clock.calls == 2
        division_id = service.get_tournament().divisions[0].id
        history = service.audit_history()
        assert [entry.version for entry in history] == [1, 2]
        assert [entry.operation for entry in history] == ["tournament.create", "division.add"]
        for item, item_result in zip(initial_group.items, initial_result.items, strict=True):
            assert item_result.status.value == "executed"
            assert item_result.state_version == item.plan.target_state_version
            assert item_result.audit_entry is not None
            details = item_result.audit_entry.details_dict()
            assert details["proposal_id"] == item.proposal_id
            assert details["group_id"] == initial_group.group_id
            assert details["group_item_index"] == item.index
            assert details["item_index"] == item.index
            assert item_result.audit_entry.actor == ASSISTANT.actor
            assert item_result.audit_entry.source is ChangeSource.ASSISTANT

        # Second group: independent player additions planned sequentially with
        # stable generated player IDs, actor/source attribution, and per-item audit.
        second_group = client.create_group(
            [
                OperationRequest(
                    "add_player",
                    AddPlayerInput(
                        division_id=division_id,
                        details=confirmed_player("Alice Example"),
                    ),
                ),
                OperationRequest(
                    "add_player",
                    AddPlayerInput(
                        division_id=division_id,
                        details=confirmed_player("Bob Example"),
                    ),
                ),
            ],
            context=AUTOMATED,
        )
        assert second_group.group_id == "group-2"
        assert second_group.confirmation_policy.value == "none"
        assert second_group.base_state_version == 2
        assert second_group.target_state_version == 4
        assert [item.proposal_id for item in second_group.items] == [
            "proposal-3",
            "proposal-4",
        ]
        assert [item.base_state_version for item in second_group.items] == [2, 3]
        assert second_group.items[1].base_tournament == second_group.items[0].plan.target
        preview_player_ids = [
            item.plan.target.divisions[0].players[-1].id for item in second_group.items
        ]
        assert len(set(preview_player_ids)) == 2

        second_result = client.execute_group(
            second_group.group_id,
            handler=AutoConfirmHandler(),
        )
        assert second_result.ok
        assert second_result.state_version == 4
        assert clock.calls == 4
        final_tournament = service.get_tournament()
        assert [player.id for player in final_tournament.divisions[0].players] == (
            preview_player_ids
        )
        history = service.audit_history()
        assert [entry.version for entry in history[-2:]] == [3, 4]
        assert [entry.operation for entry in history[-2:]] == ["player.add", "player.add"]
        assert [entry.actor for entry in history[-2:]] == [AUTOMATED.actor, AUTOMATED.actor]
        assert [entry.source for entry in history[-2:]] == [
            ChangeSource.AUTOMATED,
            ChangeSource.AUTOMATED,
        ]
        for item, item_result in zip(second_group.items, second_result.items, strict=True):
            entry = item_result.audit_entry
            assert entry is not None
            assert entry.details[: len(item.change_details)] == item.change_details
            details = entry.details_dict()
            assert details["proposal_id"] == item.proposal_id
            assert details["group_id"] == second_group.group_id
            assert details["group_item_index"] == item.index
            assert details["item_index"] == item.index

        # Existing single-proposal path remains unchanged: no group metadata.
        single = client.create_proposal(
            "add_division",
            AddDivisionInput("Intermediate"),
            context=HUMAN,
        )
        single_result = client.execute(single.proposal_id)
        assert single_result.state_version == 5
        single_entry = service.audit_history()[-1]
        assert single_entry.details == (
            *single.change_details,
            ("proposal_id", single.proposal_id),
        )
        assert "group_id" not in single_entry.details_dict()
        assert "group_item_index" not in single_entry.details_dict()

        # Direct service calls remain unchanged and carry no proposal/group metadata.
        direct = service.reconfigure_tournament(default_bye_spread=80, context=HUMAN)
        assert direct.state_version == 6
        direct_entry = service.audit_history()[-1]
        assert "proposal_id" not in direct_entry.details_dict()
        assert "group_id" not in direct_entry.details_dict()

        final_state = service.get_tournament()
        final_history = service.audit_history()
        clock_after = clock.calls

        # Repeated group execution after all items completed is idempotent.
        repeated = client.execute_group(second_group.group_id)
        assert repeated.already_executed is True
        assert all(item.already_executed for item in repeated.items)
        assert service.get_tournament() == final_state
        assert service.audit_history() == final_history
        assert clock.calls == clock_after

        # An old plan from this session still fails stale after the advanced state.
        with pytest.raises(StaleStateError):
            OperationDispatcher(service).apply(second_group.items[0].plan, HUMAN)
        assert service.get_tournament() == final_state
        assert service.audit_history() == final_history
        assert clock.calls == clock_after

    copy_path = tmp_path / "spring-e7-group-copy.db"
    shutil.copy2(database_path, copy_path)

    with SqliteTournamentRepository.open(copy_path) as reopened_repository:
        reopened_clock = CountingClock()
        reopened_service = _service(reopened_repository, reopened_clock)
        assert reopened_service.get_tournament() == final_state
        assert reopened_service.audit_history() == final_history

        reopened_client = ProposalClient(reopened_service)
        assert reopened_client.list_groups() == ()
        assert reopened_client.list_proposals() == ()
        with pytest.raises(UnknownProposalGroupError) as unknown_group:
            reopened_client.get_group("group-1")
        assert unknown_group.value.group_id == "group-1"
        with pytest.raises(UnknownProposalError) as unknown_proposal:
            reopened_client.get_proposal("proposal-1")
        assert unknown_proposal.value.proposal_id == "proposal-1"

        # Group identity and item indexes round-trip through audit details JSON.
        persisted_group_entries = [
            entry
            for entry in reopened_service.audit_history()
            if "group_id" in entry.details_dict()
        ]
        assert len(persisted_group_entries) == 4
        assert [entry.details_dict()["group_id"] for entry in persisted_group_entries] == [
            "group-1",
            "group-1",
            "group-2",
            "group-2",
        ]
        assert [entry.details_dict()["group_item_index"] for entry in persisted_group_entries] == [
            0,
            1,
            0,
            1,
        ]
        assert [entry.details_dict()["item_index"] for entry in persisted_group_entries] == [
            0,
            1,
            0,
            1,
        ]
        assert reopened_clock.calls == 0
        assert (
            reopened_client.query(
                "get_tournament",
                __import__(
                    "dornkirk.application", fromlist=["GetTournamentInput"]
                ).GetTournamentInput(),
            )
            == final_state
        )
        assert reopened_client.query("audit_history", AuditHistoryInput()) == final_history
