"""Application-level Quartile three-round block workflow and continuity."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from dornkirk.application import (
    KING_OF_THE_HILL_STRATEGY,
    QUARTILE_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    SWISS_STRATEGY,
    Actor,
    AuditEntry,
    ChangeSource,
    DiagnosticCode,
    InMemoryTournamentRepository,
    KingOfTheHillOptions,
    PairingError,
    PairRoundInput,
    ProposalClient,
    QuartileOptions,
    RequestContext,
    SeededRandomOptions,
    SwissOptions,
    TournamentService,
)
from dornkirk.application.pairing import build_pairing_request
from dornkirk.domain import (
    DivisionId,
    Player,
    PlayerId,
    Round,
    RulesetRef,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
)
from dornkirk.pairing import (
    PairingResult,
    pair,
    serialize_trace,
)
from dornkirk.pairing import QuartileOptions as PureQuartileOptions
from dornkirk.storage import SqliteTournamentRepository
from tests.support import confirmed_player

NOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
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


def _started_tournament(
    service: TournamentService,
    count: int,
    *,
    planned_rounds: int = 5,
    default_bye_spread: int = 100,
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    tournament = service.create_tournament(
        name="Quartile Blocks",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
        default_bye_spread=default_bye_spread,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for number in range(1, count + 1):
        tournament = service.add_player(
            division_id,
            confirmed_player(f"Player {number}", rating=2000 - number * 10),
            context=HUMAN,
        )
    tournament = service.start_tournament(context=HUMAN)
    return tournament, division_id, tuple(player.id for player in tournament.divisions[0].players)


def _round(tournament: Tournament, number: int) -> Round:
    return tournament.divisions[0].rounds[number - 1]


def _snapshot_payload(round_: Round) -> dict[str, Any]:
    assert round_.pairing_provenance is not None
    payload = json.loads(round_.pairing_provenance.input_snapshot)
    assert isinstance(payload, dict)
    return cast("dict[str, Any]", payload)


def _display_by_id(tournament: Tournament) -> dict[str, int]:
    return {str(player.id): player.display_number for player in tournament.divisions[0].players}


def _complete_round(service: TournamentService, division_id: DivisionId, number: int) -> Tournament:
    service.start_round(division_id, number, context=HUMAN)
    round_ = service.get_round(division_id, number)
    for board in round_.boards:
        service.record_game_result(division_id, number, board.number, 410, 350, context=HUMAN)
    return service.get_tournament()


def _boards_key(tournament: Tournament, round_: Round) -> list[tuple[int, str, str, str]]:
    display = _display_by_id(tournament)
    return [
        (
            board.number,
            str(display[str(board.players[0])]),
            str(display[str(board.players[1])]),
            str(display[str(board.first_player_id)]),
        )
        for board in round_.boards
    ]


def _pure_boards_key(
    result: PairingResult, display: dict[str, int]
) -> list[tuple[int, str, str, str]]:
    return [
        (
            board.number,
            str(display[board.players[0]]),
            str(display[board.players[1]]),
            str(display[board.first_player_id]),
        )
        for board in result.boards
    ]


def _byes_key(tournament: Tournament, round_: Round) -> list[str]:
    display = _display_by_id(tournament)
    return sorted(
        str(display[str(outcome.player_id)])
        for outcome in round_.standalone_outcomes
        if outcome.kind is StandaloneOutcomeKind.BYE
    )


def _assert_unchanged(
    service: TournamentService,
    snapshot: Tournament,
    history: tuple[AuditEntry, ...],
) -> None:
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history


def _assert_refused(
    service: TournamentService,
    action: Callable[[], Tournament],
    expected_code: DiagnosticCode,
    expected_reason: str | None = None,
) -> PairingError:
    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(PairingError) as error:
        action()
    assert error.value.diagnostics
    assert any(item.code is expected_code for item in error.value.diagnostics)
    if expected_reason is not None:
        assert any(
            item.context.get("reason") == expected_reason for item in error.value.diagnostics
        )
    _assert_unchanged(service, snapshot, history)
    return error.value


def _trace_events(audit_details: Mapping[str, object]) -> list[dict[str, Any]]:
    trace = cast(str, audit_details["trace"])
    loaded = json.loads(trace)
    assert isinstance(loaded, list)
    return cast("list[dict[str, Any]]", loaded)


def _trace_groups(
    tournament: Tournament, audit_details: Mapping[str, object]
) -> list[tuple[str, ...]]:
    display = _display_by_id(tournament)
    groups: list[tuple[str, ...]] = []
    for event in _trace_events(audit_details):
        if event.get("kind") != "quartile_group_formed":
            continue
        context = cast("dict[str, Any]", event["context"])
        players = cast("list[str]", context["players"])
        groups.append(tuple(str(display[player_id]) for player_id in players))
    return groups


def _reseed_service(
    tournament: Tournament,
) -> tuple[TournamentService, InMemoryTournamentRepository]:
    repository = InMemoryTournamentRepository()
    seeded = replace(tournament, state_version=1)
    repository.create(
        seeded,
        AuditEntry(
            version=1,
            timestamp=NOW,
            operation="test.seed",
            actor=HUMAN.actor,
            source=HUMAN.source,
        ),
    )
    service = TournamentService(
        repository,
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )
    return service, repository


def _replace_round(tournament: Tournament, number: int, replacement: Round) -> Tournament:
    division = tournament.divisions[0]
    rounds = tuple(replacement if round_.number == number else round_ for round_ in division.rounds)
    updated_division = replace(division, rounds=rounds)
    return replace(tournament, divisions=(updated_division,))


def _replace_round_snapshot(
    tournament: Tournament,
    number: int,
    mutate: Callable[[dict[str, Any]], tuple[dict[str, Any], int | None]],
) -> Tournament:
    original = tournament.divisions[0].rounds[number - 1]
    provenance = original.pairing_provenance
    assert provenance is not None
    payload = cast("dict[str, Any]", json.loads(provenance.input_snapshot))
    updated_payload, updated_seed = mutate(payload)
    snapshot = json.dumps(
        updated_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    new_provenance = replace(
        provenance,
        input_snapshot=snapshot,
        seed=provenance.seed if updated_seed is None else updated_seed,
    )
    new_round = replace(original, pairing_provenance=new_provenance)
    return _replace_round(tournament, number, new_round)


EXPECTED_GROUPS: dict[int, tuple[tuple[str, ...], ...]] = {
    10: (("1", "6", "7", "10"), ("2", "3", "4", "5", "8", "9")),
    11: (("1", "6", "7", "11"), ("2", "5", "8", "10"), ("3", "4", "9")),
    12: (("1", "6", "7", "12"), ("2", "5", "8", "11"), ("3", "4", "9", "10")),
    13: (("1", "6", "7", "13"), ("2", "5", "8", "12"), ("3", "4", "9", "10", "11")),
    14: (("1", "8", "9", "14"), ("2", "7", "10", "13"), ("3", "4", "5", "6", "11", "12")),
}


@pytest.mark.parametrize("count", [10, 11, 12, 13, 14])
def test_quartile_three_round_block_workflow_uses_fixed_groups_and_start_snapshot(
    count: int,
) -> None:
    service, _ = _new_service()
    _, division_id, _ = _started_tournament(service, count, planned_rounds=3)
    seed = 2026
    block_payload: dict[str, Any] | None = None
    bye_display_numbers: list[str] = []

    for round_number in (1, 2, 3):
        service.create_round(division_id, context=HUMAN)
        options = QuartileOptions() if round_number == 1 else QuartileOptions(block_start_round=1)
        paired = service.pair_round(
            division_id,
            round_number,
            strategy=QUARTILE_STRATEGY,
            options=options,
            seed=seed,
            context=HUMAN,
        )
        round_ = _round(paired, round_number)
        payload = _snapshot_payload(round_)
        if block_payload is None:
            block_payload = payload
        else:
            assert payload["as_of_round"] == 0
            assert payload["players"] == block_payload["players"]
            assert payload["seed"] == seed
            assert payload["ruleset"] == block_payload["ruleset"]
            assert payload["division_id"] == block_payload["division_id"]
        assert payload["as_of_round"] == 0
        assert payload["strategy"] == {"identifier": "quartile", "version": "1"}
        assert payload["seed"] == seed
        if round_number == 1:
            assert payload["options"] == {"kind": "quartile", "block_start_round": None}
        else:
            assert payload["options"] == {"kind": "quartile", "block_start_round": 1}
        for player_entry in cast("list[dict[str, Any]]", payload["players"]):
            history = cast("dict[str, Any]", player_entry["history"])
            assert history["points_half_units"] == 0
            assert history["spread"] == 0
            assert history["games"] == 0
            assert history["previous_opponents"] == []
            assert history["first_player_count"] == 0
            assert history["second_player_count"] == 0

        details = service.audit_history()[-1].details_dict()
        assert details["strategy_identifier"] == "quartile"
        assert details["as_of_round"] == 0
        assert details["seed"] == seed
        assert details["block_start_round"] == 1
        assert details["round_offset"] == round_number

        # Compare the service draw to an independent pure replay from the same
        # block-start snapshot, seed, and block start.
        current = service.get_tournament()
        division = current.divisions[0]
        base_request = build_pairing_request(
            current,
            division,
            _round(current, round_number),
            strategy=QUARTILE_STRATEGY,
            options=PureQuartileOptions(block_start_round=1),
            seed=seed,
            as_of_round=0,
        )
        expected_request = replace(
            base_request,
            round_number=round_number,
            options=PureQuartileOptions(block_start_round=1),
        )
        expected_outcome = pair(expected_request)
        assert isinstance(expected_outcome, PairingResult)
        display = _display_by_id(current)
        assert _boards_key(current, round_) == _pure_boards_key(expected_outcome, display)
        assert _byes_key(current, round_) == sorted(
            str(display[player_id]) for player_id in expected_outcome.byes
        )
        assert details["trace"] == serialize_trace(expected_outcome.trace)
        assert _trace_groups(current, details) == list(EXPECTED_GROUPS[count])
        block_event = next(
            event for event in _trace_events(details) if event["kind"] == "quartile_block_selected"
        )
        assert block_event["context"]["block_start_round"] == 1
        assert block_event["context"]["round_offset"] == round_number
        assert block_event["context"]["as_of_round"] == 0
        assert block_event["context"]["seed"] == seed
        bye_display_numbers.extend(_byes_key(current, round_))

        if round_number < 3:
            # Enter results in the completed round before pairing the next round;
            # the continuation must still use the block-start snapshot.
            completed = _complete_round(service, division_id, round_number)
            assert _round(completed, round_number).status.value == "completed"

    if count % 2 == 0:
        assert bye_display_numbers == []
    else:
        assert len(bye_display_numbers) == 3
        assert len(set(bye_display_numbers)) == 3


def test_quartile_continuation_replacement_determinism_and_copy_reopen(tmp_path: Path) -> None:
    source_path = tmp_path / "quartile-blocks.db"
    copy_path = tmp_path / "quartile-blocks-copy.db"
    with SqliteTournamentRepository.create_file(source_path) as repository:
        service = TournamentService(
            repository,
            clock=FixedClock(),
            id_generator=SequentialIdGenerator(),
        )
        _, division_id, _ = _started_tournament(service, 12, planned_rounds=3)
        service.create_round(division_id, context=HUMAN)
        service.pair_round(
            division_id,
            1,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(),
            seed=77,
            context=HUMAN,
        )
        _complete_round(service, division_id, 1)
        service.create_round(division_id, context=HUMAN)
        first = service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=77,
            context=HUMAN,
        )
        first_round = _round(first, 2)
        first_trace = service.audit_history()[-1].details_dict()["trace"]
        assert first_round.pairing_provenance is not None

        replaced = service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=77,
            context=HUMAN,
        )
        replaced_round = _round(replaced, 2)
        assert replaced_round.boards == first_round.boards
        assert replaced_round.standalone_outcomes == first_round.standalone_outcomes
        assert replaced_round.pairing_provenance == first_round.pairing_provenance
        assert service.audit_history()[-1].details_dict()["trace"] == first_trace
        assert replaced.state_version == first.state_version + 1

        _complete_round(service, division_id, 2)
        service.create_round(division_id, context=HUMAN)
        paired_three = service.pair_round(
            division_id,
            3,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=77,
            context=HUMAN,
        )
        assert _round(paired_three, 3).pairing_provenance is not None
        final_state = service.get_tournament()
        final_history = service.audit_history()
        expected_snapshots = [
            _snapshot_payload(_round(final_state, number)) for number in (1, 2, 3)
        ]
        assert expected_snapshots[0]["players"] == expected_snapshots[1]["players"]
        assert expected_snapshots[1]["players"] == expected_snapshots[2]["players"]
        assert [payload["as_of_round"] for payload in expected_snapshots] == [0, 0, 0]
        expected_traces = [
            next(
                entry.details_dict()["trace"]
                for entry in reversed(final_history)
                if entry.operation == "round.pair"
                and entry.details_dict()["round_number"] == number
            )
            for number in (1, 2, 3)
        ]

    shutil.copy2(source_path, copy_path)
    with SqliteTournamentRepository.open(copy_path) as reopened:
        reopened_service = TournamentService(reopened)
        assert reopened_service.get_tournament() == final_state
        assert reopened_service.audit_history() == final_history
        for number in (1, 2, 3):
            round_ = reopened_service.get_round(division_id, number)
            assert round_.pairing_provenance is not None
            assert _snapshot_payload(round_) == expected_snapshots[number - 1]
        reopened_traces = [
            next(
                entry.details_dict()["trace"]
                for entry in reversed(reopened_service.audit_history())
                if entry.operation == "round.pair"
                and entry.details_dict()["round_number"] == number
            )
            for number in (1, 2, 3)
        ]
        assert reopened_traces == expected_traces


def test_quartile_continuation_refusals_leave_state_version_and_audit_unchanged() -> None:
    service, _ = _new_service()
    _, division_id, players = _started_tournament(service, 10, planned_rounds=5)
    full_seed = 42
    service.create_round(division_id, context=HUMAN)
    service.pair_round(
        division_id,
        1,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(),
        seed=full_seed,
        context=HUMAN,
    )
    service.create_round(division_id, context=HUMAN)

    # Fresh restart, wrong block start, outside block, strategy switch, seed mismatch.
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(),
            seed=full_seed,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "unfinished_block_restart",
    )
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=2),
            seed=full_seed,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "unfinished_block_restart",
    )
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=3),
            seed=full_seed,
            context=HUMAN,
        ),
        DiagnosticCode.UNSUPPORTED_ROUND_NUMBER,
    )
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=1),
            seed=full_seed,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "active_block_strategy_switch",
    )
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=KING_OF_THE_HILL_STRATEGY,
            options=KingOfTheHillOptions(),
            seed=full_seed,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "active_block_strategy_switch",
    )
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=full_seed + 1,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "seed_mismatch",
    )
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=None,
            context=HUMAN,
        ),
        DiagnosticCode.SEED_REQUIRED,
    )
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=True,
            context=HUMAN,
        ),
        DiagnosticCode.INVALID_SEED,
    )
    _complete_round(service, division_id, 1)
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=full_seed,
            as_of_round=1,
            context=HUMAN,
        ),
        DiagnosticCode.INVALID_AS_OF_ROUND,
        "block_start_as_of_mismatch",
    )
    # Explicit block-start as_of is accepted and recorded.
    accepted = service.pair_round(
        division_id,
        2,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(block_start_round=1),
        seed=full_seed,
        as_of_round=0,
        context=HUMAN,
    )
    assert _snapshot_payload(_round(accepted, 2))["as_of_round"] == 0
    assert service.audit_history()[-1].details_dict()["as_of_round"] == 0

    service.create_round(division_id, context=HUMAN)
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            3,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=2),
            seed=full_seed,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "block_start_mismatch",
    )
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            3,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(),
            seed=full_seed,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "active_block_strategy_switch",
    )
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            3,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=full_seed + 1,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "seed_mismatch",
    )
    paired_three = service.pair_round(
        division_id,
        3,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(block_start_round=1),
        seed=full_seed,
        context=HUMAN,
    )
    assert _round(paired_three, 3).pairing_provenance is not None
    _complete_round(service, division_id, 3)
    service.create_round(division_id, context=HUMAN)
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            4,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=full_seed,
            context=HUMAN,
        ),
        DiagnosticCode.UNSUPPORTED_ROUND_NUMBER,
    )
    assert players


def test_quartile_continuation_refuses_non_quartile_or_cleared_prior_provenance() -> None:
    service, _ = _new_service()
    _, division_id, _ = _started_tournament(service, 10, planned_rounds=3)
    service.create_round(division_id, context=HUMAN)
    service.pair_round(
        division_id,
        1,
        strategy=KING_OF_THE_HILL_STRATEGY,
        options=KingOfTheHillOptions(),
        seed=5,
        context=HUMAN,
    )
    service.create_round(division_id, context=HUMAN)
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=5,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "non_quartile_prior_round",
    )

    cleared_service, _ = _new_service()
    _, cleared_division, _ = _started_tournament(cleared_service, 10, planned_rounds=3)
    cleared_service.create_round(cleared_division, context=HUMAN)
    cleared_service.pair_round(
        cleared_division,
        1,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(),
        seed=42,
        context=HUMAN,
    )
    cleared_service.create_round(cleared_division, context=HUMAN)
    # Direct draft edit clears round 1's pairing provenance.
    cleared_service.set_draft_board_first_player(
        cleared_division,
        1,
        1,
        None,
        context=HUMAN,
    )
    _assert_refused(
        cleared_service,
        lambda: cleared_service.pair_round(
            cleared_division,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=42,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "missing_provenance",
    )

    intermediate_service, _ = _new_service()
    _, intermediate_division, _ = _started_tournament(intermediate_service, 10, planned_rounds=3)
    intermediate_service.create_round(intermediate_division, context=HUMAN)
    intermediate_service.pair_round(
        intermediate_division,
        1,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(),
        seed=42,
        context=HUMAN,
    )
    intermediate_service.create_round(intermediate_division, context=HUMAN)
    intermediate_service.pair_round(
        intermediate_division,
        2,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(block_start_round=1),
        seed=42,
        context=HUMAN,
    )
    intermediate_service.create_round(intermediate_division, context=HUMAN)
    intermediate_service.set_draft_board_first_player(
        intermediate_division,
        2,
        1,
        None,
        context=HUMAN,
    )
    _assert_refused(
        intermediate_service,
        lambda: intermediate_service.pair_round(
            intermediate_division,
            3,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=42,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "missing_provenance",
    )
    # Even a fresh block or strategy switch cannot restart over that unfinished block.
    _assert_refused(
        intermediate_service,
        lambda: intermediate_service.pair_round(
            intermediate_division,
            3,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(),
            seed=42,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "unfinished_block_restart",
    )


def test_quartile_continuation_refuses_roster_and_history_snapshot_drift() -> None:
    service, _ = _new_service()
    _, division_id, players = _started_tournament(service, 10, planned_rounds=3)
    service.create_round(division_id, context=HUMAN)
    service.pair_round(
        division_id,
        1,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(),
        seed=42,
        context=HUMAN,
    )
    service.create_round(division_id, context=HUMAN)
    service.withdraw_player(players[-1], context=HUMAN)
    _assert_refused(
        service,
        lambda: service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=42,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "player_snapshot_mismatch",
    )

    # A player already withdrawn at block start becoming active again also changes
    # the snapshot and must refuse rather than regrouping.
    reinstated_service, _ = _new_service()
    _, reinstated_division, reinstated_players = _started_tournament(
        reinstated_service,
        10,
        planned_rounds=3,
    )
    reinstated_service.withdraw_player(reinstated_players[-1], context=HUMAN)
    reinstated_service.create_round(reinstated_division, context=HUMAN)
    reinstated_service.pair_round(
        reinstated_division,
        1,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(),
        seed=42,
        context=HUMAN,
    )
    reinstated_service.create_round(reinstated_division, context=HUMAN)
    reinstated_service.reinstate_player(reinstated_players[-1], context=HUMAN)
    _assert_refused(
        reinstated_service,
        lambda: reinstated_service.pair_round(
            reinstated_division,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=42,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "player_snapshot_mismatch",
    )

    # Changing an earlier result that feeds the block-start as-of snapshot refuses.
    history_service, _ = _new_service()
    _, history_division, history_players = _started_tournament(
        history_service,
        8,
        planned_rounds=3,
    )
    history_service.create_round(history_division, context=HUMAN)
    history_service.pair_round(
        history_division,
        1,
        strategy=SEEDED_RANDOM_STRATEGY,
        options=SeededRandomOptions(),
        seed=3,
        context=HUMAN,
    )
    _complete_round(history_service, history_division, 1)
    history_service.create_round(history_division, context=HUMAN)
    history_service.pair_round(
        history_division,
        2,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(),
        seed=42,
        context=HUMAN,
    )
    assert _snapshot_payload(_round(history_service.get_tournament(), 2))["as_of_round"] == 1
    history_service.create_round(history_division, context=HUMAN)
    history_service.correct_game_result(
        history_division,
        1,
        1,
        200,
        500,
        context=HUMAN,
    )
    _assert_refused(
        history_service,
        lambda: history_service.pair_round(
            history_division,
            3,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=2),
            seed=42,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "player_snapshot_mismatch",
    )
    assert history_players


def test_quartile_continuation_refuses_added_removed_players_and_rating_drift() -> None:
    service, _ = _new_service()
    _, division_id, players = _started_tournament(service, 11, planned_rounds=3)
    service.withdraw_player(players[-1], context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    service.pair_round(
        division_id,
        1,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(),
        seed=42,
        context=HUMAN,
    )
    service.create_round(division_id, context=HUMAN)
    base_tournament = service.get_tournament()
    division = base_tournament.divisions[0]

    extra_player = Player(
        id=PlayerId(UUID(int=99999)),
        display_number=12,
        details=confirmed_player("Late Addition", rating=100),
    )
    added_tournament = _replace_round(
        replace(
            base_tournament,
            divisions=(replace(division, players=(*division.players, extra_player)),),
        ),
        1,
        division.rounds[0],
    )
    added_service, _ = _reseed_service(added_tournament)
    _assert_refused(
        added_service,
        lambda: added_service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=42,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "roster_membership_mismatch",
    )

    removed_tournament = replace(
        base_tournament,
        divisions=(
            replace(
                division,
                players=tuple(player for player in division.players if player.id != players[-1]),
            ),
        ),
    )
    removed_service, _ = _reseed_service(removed_tournament)
    _assert_refused(
        removed_service,
        lambda: removed_service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=42,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "roster_membership_mismatch",
    )

    changed_players = tuple(
        replace(
            player,
            details=replace(
                player.details, rating=100 if player.id == players[0] else player.details.rating
            ),
        )
        for player in division.players
    )
    rating_tournament = replace(
        base_tournament,
        divisions=(replace(division, players=changed_players),),
    )
    rating_service, _ = _reseed_service(rating_tournament)
    _assert_refused(
        rating_service,
        lambda: rating_service.pair_round(
            division_id,
            2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=42,
            context=HUMAN,
        ),
        DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
        "player_snapshot_mismatch",
    )


def test_quartile_continuation_refuses_mismatched_intermediate_block_metadata() -> None:
    service, _ = _new_service()
    _, division_id, _ = _started_tournament(service, 10, planned_rounds=3)
    service.create_round(division_id, context=HUMAN)
    service.pair_round(
        division_id,
        1,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(),
        seed=42,
        context=HUMAN,
    )
    service.create_round(division_id, context=HUMAN)
    service.pair_round(
        division_id,
        2,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(block_start_round=1),
        seed=42,
        context=HUMAN,
    )
    service.create_round(division_id, context=HUMAN)
    base = service.get_tournament()

    def _attempt(tournament: Tournament, reason: str) -> None:
        tampered_service, _ = _reseed_service(tournament)
        _assert_refused(
            tampered_service,
            lambda: tampered_service.pair_round(
                division_id,
                3,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(block_start_round=1),
                seed=42,
                context=HUMAN,
            ),
            DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
            reason,
        )

    def seed_mutation(payload: dict[str, Any]) -> tuple[dict[str, Any], int | None]:
        payload["seed"] = 43
        return payload, 43

    _attempt(_replace_round_snapshot(base, 2, seed_mutation), "seed_mismatch")

    def as_of_mutation(payload: dict[str, Any]) -> tuple[dict[str, Any], int | None]:
        payload["as_of_round"] = 1
        return payload, None

    _attempt(_replace_round_snapshot(base, 2, as_of_mutation), "as_of_mismatch")

    def block_option_mutation(payload: dict[str, Any]) -> tuple[dict[str, Any], int | None]:
        options = cast("dict[str, Any]", payload["options"])
        options["block_start_round"] = 2
        return payload, None

    _attempt(
        _replace_round_snapshot(base, 2, block_option_mutation),
        "conflicting_active_blocks",
    )

    def players_mutation(payload: dict[str, Any]) -> tuple[dict[str, Any], int | None]:
        players_payload = cast("list[dict[str, Any]]", payload["players"])
        players_payload[0]["eligible"] = False
        return payload, None

    _attempt(_replace_round_snapshot(base, 2, players_mutation), "prior_round_snapshot_mismatch")

    def strategy_mutation(payload: dict[str, Any]) -> tuple[dict[str, Any], int | None]:
        payload["strategy"] = {"identifier": "swiss", "version": "1"}
        return payload, None

    _attempt(_replace_round_snapshot(base, 2, strategy_mutation), "invalid_prior_provenance")


def test_quartile_block_after_three_rounds_allows_fresh_block_and_strategy_switch() -> None:
    fresh_service, _ = _new_service()
    _, fresh_division, _ = _started_tournament(fresh_service, 12, planned_rounds=6)
    for number in (1, 2, 3):
        fresh_service.create_round(fresh_division, context=HUMAN)
        fresh_service.pair_round(
            fresh_division,
            number,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions() if number == 1 else QuartileOptions(block_start_round=1),
            seed=42,
            context=HUMAN,
        )
        _complete_round(fresh_service, fresh_division, number)
    fresh_service.create_round(fresh_division, context=HUMAN)
    fresh = fresh_service.pair_round(
        fresh_division,
        4,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(block_start_round=4),
        seed=99,
        as_of_round=2,
        context=HUMAN,
    )
    fresh_details = fresh_service.audit_history()[-1].details_dict()
    assert fresh_details["block_start_round"] == 4
    assert fresh_details["round_offset"] == 1
    assert fresh_details["as_of_round"] == 2
    fresh_payload = _snapshot_payload(_round(fresh, 4))
    assert fresh_payload["as_of_round"] == 2
    assert fresh_payload["options"] == {
        "kind": "quartile",
        "block_start_round": 4,
    }

    switch_service, _ = _new_service()
    _, switch_division, _ = _started_tournament(switch_service, 12, planned_rounds=5)
    for number in (1, 2, 3):
        switch_service.create_round(switch_division, context=HUMAN)
        switch_service.pair_round(
            switch_division,
            number,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions() if number == 1 else QuartileOptions(block_start_round=1),
            seed=42,
            context=HUMAN,
        )
        _complete_round(switch_service, switch_division, number)
    switch_service.create_round(switch_division, context=HUMAN)
    swiss = switch_service.pair_round(
        switch_division,
        4,
        strategy=SWISS_STRATEGY,
        options=SwissOptions(allowed_repeats=1),
        seed=7,
        context=HUMAN,
    )
    swiss_provenance = _round(swiss, 4).pairing_provenance
    assert swiss_provenance is not None
    assert swiss_provenance.strategy_identifier == "swiss"
    assert "block_start_round" not in switch_service.audit_history()[-1].details_dict()
    _complete_round(switch_service, switch_division, 4)
    switch_service.create_round(switch_division, context=HUMAN)
    koth = switch_service.pair_round(
        switch_division,
        5,
        strategy=KING_OF_THE_HILL_STRATEGY,
        options=KingOfTheHillOptions(),
        seed=11,
        context=HUMAN,
    )
    koth_provenance = _round(koth, 5).pairing_provenance
    assert koth_provenance is not None
    assert koth_provenance.strategy_identifier == "king_of_the_hill"


def test_quartile_continuation_can_be_proposed_and_confirmed_through_proposal_client() -> None:
    service, _ = _new_service()
    _, division_id, _ = _started_tournament(service, 10, planned_rounds=3)
    service.create_round(division_id, context=HUMAN)
    service.pair_round(
        division_id,
        1,
        strategy=QUARTILE_STRATEGY,
        options=QuartileOptions(),
        seed=42,
        context=HUMAN,
    )
    _complete_round(service, division_id, 1)
    service.create_round(division_id, context=HUMAN)
    client = ProposalClient(service)
    proposal = client.create_proposal(
        "pair_round",
        PairRoundInput(
            division_id=division_id,
            round_number=2,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=1),
            seed=42,
        ),
        context=HUMAN,
    )
    preview_details = dict(proposal.preview.change_details)
    assert preview_details["block_start_round"] == 1
    assert preview_details["round_offset"] == 2
    assert preview_details["as_of_round"] == 0
    assert service.get_round(division_id, 2).pairing_provenance is None
    outcome = client.confirm(proposal.proposal_id)
    assert outcome.state_version == service.get_tournament().state_version
    assert outcome.audit_entry is not None
    assert outcome.audit_entry.details_dict()["block_start_round"] == 1
    assert outcome.audit_entry.details_dict()["round_offset"] == 2
    paired_round = service.get_round(division_id, 2)
    assert paired_round.pairing_provenance is not None
    assert paired_round.boards
