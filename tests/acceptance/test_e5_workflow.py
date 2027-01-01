"""E5 acceptance: real-SQLite pairing workflow, blocks, plans, CLI, and docs gates."""

from __future__ import annotations

import ast
import hashlib
import json
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

import dornkirk.pairing as pairing_api
from dornkirk.application import (
    KING_OF_THE_HILL_STRATEGY,
    MANUAL_STRATEGY,
    QUARTILE_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    SWISS_STRATEGY,
    Actor,
    AuditEntry,
    ChangeSource,
    DiagnosticCode,
    KingOfTheHillOptions,
    ManualBoard,
    ManualOptions,
    PairingError,
    QuartileOptions,
    QueenOfTheHillOptions,
    RequestContext,
    SwissOptions,
    TournamentService,
)
from dornkirk.domain import (
    Division,
    DivisionId,
    PlayerId,
    Round,
    RoundStatus,
    RulesetRef,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentStatus,
)
from dornkirk.rules import calculate_standings
from dornkirk.simulation import derive_pairing_seed, load_scenario_toml
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import (
    load_plan_toml,
    parse_plan_toml,
    plan_digest,
)
from tests.support import confirmed_player

REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
HUMAN = RequestContext(Actor("acceptance-director", "Acceptance Director"), ChangeSource.HUMAN)
WESPA_0_1 = RulesetRef("wespa", "0.1")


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


def _service(repository: SqliteTournamentRepository) -> TournamentService:
    return TournamentService(
        repository,
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )


def _division(tournament: Tournament, name: str) -> Division:
    for division in tournament.divisions:
        if division.name == name:
            return division
    raise AssertionError(f"division {name!r} was not found")


def _round(tournament: Tournament, division_id: DivisionId, number: int) -> Round:
    division = next(division for division in tournament.divisions if division.id == division_id)
    return next(round_ for round_ in division.rounds if round_.number == number)


def _display_by_id(tournament: Tournament, division_id: DivisionId) -> dict[PlayerId, int]:
    division = next(division for division in tournament.divisions if division.id == division_id)
    return {player.id: player.display_number for player in division.players}


def _snapshot_payload(round_: Round) -> dict[str, Any]:
    assert round_.pairing_provenance is not None
    loaded = json.loads(round_.pairing_provenance.input_snapshot)
    assert isinstance(loaded, dict)
    return cast("dict[str, Any]", loaded)


def _audit_trace(entry: AuditEntry) -> list[dict[str, Any]]:
    raw = cast(str, entry.details_dict()["trace"])
    loaded = json.loads(raw)
    assert isinstance(loaded, list)
    return cast("list[dict[str, Any]]", loaded)


def _trace_groups_display(
    trace: list[dict[str, Any]],
    display: Mapping[PlayerId, int],
) -> list[tuple[str, ...]]:
    display_by_id = {str(player_id): str(number) for player_id, number in display.items()}
    groups: list[tuple[str, ...]] = []
    for event in trace:
        if event.get("kind") != "quartile_group_formed":
            continue
        context = cast("dict[str, Any]", event["context"])
        players = cast("list[str]", context["players"])
        groups.append(tuple(display_by_id[player_id] for player_id in players))
    return groups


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
    code: DiagnosticCode,
    *,
    reason: str | None = None,
) -> PairingError:
    snapshot = service.get_tournament()
    history = service.audit_history()
    with pytest.raises(PairingError) as error:
        action()
    assert any(item.code is code for item in error.value.diagnostics)
    if reason is not None:
        assert any(item.context.get("reason") == reason for item in error.value.diagnostics)
    _assert_unchanged(service, snapshot, history)
    return error.value


def _assert_orientation_rule(
    round_: Round,
    snapshot: Mapping[str, Any],
    trace: list[dict[str, Any]],
) -> None:
    players = {
        player["player_id"]: player["history"]
        for player in cast("list[dict[str, Any]]", snapshot["players"])
    }
    orientation_events = {
        cast(int, event["context"]["board_number"]): event["context"]
        for event in trace
        if event.get("kind") == "orientation_selected"
    }
    assert len(orientation_events) == len(round_.boards)
    for board in round_.boards:
        assert board.first_player_id in board.players
        event = orientation_events[board.number]
        assert event["first_player_id"] == str(board.first_player_id)
        player_1, player_2 = (str(board.players[0]), str(board.players[1]))
        first_1 = cast(int, players[player_1]["first_player_count"])
        first_2 = cast(int, players[player_2]["first_player_count"])
        second_1 = cast(int, players[player_1]["second_player_count"])
        second_2 = cast(int, players[player_2]["second_player_count"])
        if first_1 < first_2:
            assert board.first_player_id == board.players[0]
            assert event["reason"] == "fewer_firsts"
        elif first_2 < first_1:
            assert board.first_player_id == board.players[1]
            assert event["reason"] == "fewer_firsts"
        elif second_1 > second_2:
            assert board.first_player_id == board.players[0]
            assert event["reason"] == "more_seconds"
        elif second_2 > second_1:
            assert board.first_player_id == board.players[1]
            assert event["reason"] == "more_seconds"
        else:
            assert event["reason"] == "seeded_random"


def test_e5_koth_qoth_bye_first_replay_provenance_and_copy_reopen(tmp_path: Path) -> None:
    source_path = tmp_path / "e5-hill.db"
    copy_path = tmp_path / "e5-hill-copy.db"

    with SqliteTournamentRepository.create_file(source_path) as repository:
        service = _service(repository)
        tournament = service.create_tournament(
            name="E5 Hill Acceptance",
            ruleset=WESPA_0_1,
            planned_rounds=8,
            default_bye_spread=75,
            context=HUMAN,
        )
        tournament = service.add_division("Hill", context=HUMAN)
        division_id = _division(tournament, "Hill").id
        for number in range(1, 10):
            tournament = service.add_player(
                division_id,
                confirmed_player(f"Player {number}", rating=2100 - number * 50),
                context=HUMAN,
            )
        tournament = service.start_tournament(context=HUMAN)
        players = [player.id for player in _division(tournament, "Hill").players]

        # Six manual rounds give players 4-9 one bye each while players 1-3 win every game.
        for round_number in range(1, 7):
            bye_index = 2 + round_number
            service.create_round(division_id, context=HUMAN)
            non_bye = [player for index, player in enumerate(players) if index != bye_index]
            top, lower = non_bye[:3], non_bye[3:]
            service.pair_round(
                division_id,
                round_number,
                strategy=MANUAL_STRATEGY,
                options=ManualOptions(
                    boards=(
                        ManualBoard((top[0], lower[0]), top[0]),
                        ManualBoard((top[1], lower[1]), top[1]),
                        ManualBoard((top[2], lower[2]), top[2]),
                        ManualBoard((lower[3], lower[4]), lower[3]),
                    ),
                    byes=(players[bye_index],),
                ),
                context=HUMAN,
            )
            service.start_round(division_id, round_number, context=HUMAN)
            for board_number, margin in enumerate(
                (900 + round_number, 600 + round_number, 300 + round_number, 100 + round_number),
                start=1,
            ):
                service.record_game_result(
                    division_id,
                    round_number,
                    board_number,
                    400 + margin,
                    400,
                    context=HUMAN,
                )

        standings_before = service.get_division_standings(division_id)
        assert [row.rank for row in standings_before.rows] == list(range(1, 10))
        assert [row.display_number for row in standings_before.rows[:3]] == [1, 2, 3]
        byes_by_display = {row.display_number: row.byes for row in standings_before.rows}
        assert [byes_by_display[number] for number in range(1, 4)] == [0, 0, 0]
        assert [byes_by_display[number] for number in range(4, 10)] == [1] * 6
        ranked_before = [row.display_number for row in standings_before.rows]

        # Round 7 KOTH: bye first (player 3), then adjacent ranked pairs 1v2, 4v5, 6v7, 8v9.
        service.create_round(division_id, context=HUMAN)
        paired_koth = service.pair_round(
            division_id,
            7,
            strategy=KING_OF_THE_HILL_STRATEGY,
            options=KingOfTheHillOptions(),
            seed=2026,
            context=HUMAN,
        )
        koth_round = _round(paired_koth, division_id, 7)
        koth_payload = _snapshot_payload(koth_round)
        assert koth_payload["as_of_round"] == 6
        assert koth_payload["options"] == {"kind": "king_of_the_hill"}
        assert koth_round.standalone_outcomes[0].player_id == players[2]
        assert koth_round.standalone_outcomes[0].kind is StandaloneOutcomeKind.BYE
        assert koth_round.standalone_outcomes[0].spread == 75
        expected_koth_display = [
            (ranked_before[0], ranked_before[1]),
            (ranked_before[3], ranked_before[4]),
            (ranked_before[5], ranked_before[6]),
            (ranked_before[7], ranked_before[8]),
        ]
        by_display = {number: players[number - 1] for number in range(1, 10)}
        assert [board.players for board in koth_round.boards] == [
            (by_display[first], by_display[second]) for first, second in expected_koth_display
        ]
        koth_entry = service.audit_history()[-1]
        koth_details = koth_entry.details_dict()
        assert koth_entry.operation == "round.pair"
        assert koth_details["strategy_identifier"] == "king_of_the_hill"
        assert koth_details["as_of_round"] == 6
        assert koth_details["seed"] == 2026
        assert koth_round.pairing_provenance is not None
        assert (
            koth_details["input_snapshot_sha256"]
            == hashlib.sha256(
                koth_round.pairing_provenance.input_snapshot.encode("utf-8")
            ).hexdigest()
        )
        koth_trace = _audit_trace(koth_entry)
        _assert_orientation_rule(koth_round, koth_payload, koth_trace)
        bye_event = next(event for event in koth_trace if event["kind"] == "bye_assigned")
        assert bye_event["context"]["player_id"] == str(players[2])
        assert bye_event["context"]["minimum_byes"] == 0
        assert bye_event["context"]["candidates"] == [
            str(players[0]),
            str(players[1]),
            str(players[2]),
        ]
        history_by_id = {
            player["player_id"]: player["history"]
            for player in cast("list[dict[str, Any]]", koth_payload["players"])
        }
        repeat_boards = [
            board
            for board in koth_round.boards
            if cast("list[str]", history_by_id[str(board.players[0])]["previous_opponents"]).count(
                str(board.players[1])
            )
            > 0
        ]
        assert repeat_boards
        assert not any(event["kind"] == "repeat_used" for event in koth_trace)

        service.start_round(division_id, 7, context=HUMAN)
        for board in koth_round.boards:
            service.record_game_result(division_id, 7, board.number, 450, 350, context=HUMAN)

        # Round 8 QOTH: bye-first again, then 1v3, 2v4, 5v7, 6v8 over ranked players.
        service.create_round(division_id, context=HUMAN)
        paired_qoth = service.pair_round(
            division_id,
            8,
            strategy=QUEEN_OF_THE_HILL_STRATEGY,
            options=QueenOfTheHillOptions(),
            seed=2027,
            context=HUMAN,
        )
        qoth_round = _round(paired_qoth, division_id, 8)
        qoth_payload = _snapshot_payload(qoth_round)
        assert qoth_payload["as_of_round"] == 7
        assert qoth_payload["options"] == {"kind": "queen_of_the_hill"}
        standings_after_seven = service.get_division_standings(division_id)
        assert [row.rank for row in standings_after_seven.rows] == list(range(1, 10))
        ranked_after_seven = [row.display_number for row in standings_after_seven.rows]
        minimum_byes = min(row.byes for row in standings_after_seven.rows)
        bye_candidates = [
            row.display_number for row in standings_after_seven.rows if row.byes == minimum_byes
        ]
        expected_bye_display = bye_candidates[-1]
        remaining = [number for number in ranked_after_seven if number != expected_bye_display]
        expected_qoth_display = [
            (remaining[0], remaining[2]),
            (remaining[1], remaining[3]),
            (remaining[4], remaining[6]),
            (remaining[5], remaining[7]),
        ]
        assert qoth_round.standalone_outcomes[0].player_id == by_display[expected_bye_display]
        assert [board.players for board in qoth_round.boards] == [
            (by_display[first], by_display[second]) for first, second in expected_qoth_display
        ]
        qoth_entry = service.audit_history()[-1]
        qoth_trace = _audit_trace(qoth_entry)
        _assert_orientation_rule(qoth_round, qoth_payload, qoth_trace)
        assert qoth_entry.details_dict()["as_of_round"] == 7
        first_qoth_provenance = qoth_round.pairing_provenance
        first_qoth_version = paired_qoth.state_version

        replayed = service.pair_round(
            division_id,
            8,
            strategy=QUEEN_OF_THE_HILL_STRATEGY,
            options=QueenOfTheHillOptions(),
            seed=2027,
            context=HUMAN,
        )
        replayed_round = _round(replayed, division_id, 8)
        assert replayed.state_version == first_qoth_version + 1
        assert replayed_round.boards == qoth_round.boards
        assert replayed_round.standalone_outcomes == qoth_round.standalone_outcomes
        assert replayed_round.pairing_provenance == first_qoth_provenance
        assert _audit_trace(service.audit_history()[-1]) == qoth_trace

        # Manual bye reassignment through draft edits clears provenance.
        bye_player = by_display[expected_bye_display]
        removed = service.remove_draft_standalone_outcome(division_id, 8, bye_player, context=HUMAN)
        assert _round(removed, division_id, 8).pairing_provenance is None
        first_board_players = replayed_round.boards[0].players
        # Choose the board player who is not player 1 as the new bye.
        new_bye = (
            first_board_players[1]
            if first_board_players[0] == players[0]
            else first_board_players[0]
        )
        assert new_bye not in (players[0], bye_player)
        service.set_draft_board_players(
            division_id,
            8,
            1,
            players[0],
            bye_player,
            context=HUMAN,
        )
        assert service.get_round(division_id, 8).pairing_provenance is None
        edited = service.add_draft_standalone_outcome(
            division_id,
            8,
            new_bye,
            StandaloneOutcomeKind.BYE,
            context=HUMAN,
        )
        edited_round = _round(edited, division_id, 8)
        assert edited_round.pairing_provenance is None
        assert edited_round.boards[0].players == (players[0], bye_player)
        assert edited_round.standalone_outcomes[0].player_id == new_bye
        assert edited_round.standalone_outcomes[0].spread == 75
        assert edited_round.entry_player_ids == set(players)
        assert service.audit_history()[-1].operation == "round.standalone.add"

        final_tournament = service.get_tournament()
        final_history = service.audit_history()
        final_standings = service.get_division_standings(division_id)
        final_provenance = {
            round_.number: round_.pairing_provenance
            for round_ in _division(final_tournament, "Hill").rounds
        }
        assert len(final_history) == final_tournament.state_version
        assert [entry.version for entry in final_history] == list(
            range(1, final_tournament.state_version + 1)
        )
        assert final_standings == calculate_standings(final_tournament, division_id)

    copy_path.write_bytes(source_path.read_bytes())
    with SqliteTournamentRepository.open(copy_path) as reopened:
        reopened_service = _service(reopened)
        assert reopened_service.get_tournament() == final_tournament
        assert reopened_service.audit_history() == final_history
        assert reopened_service.get_division_standings(division_id) == final_standings
        reopened_provenance = {
            round_.number: round_.pairing_provenance
            for round_ in _division(reopened_service.get_tournament(), "Hill").rounds
        }
        assert reopened_provenance == final_provenance
    assert sorted(item.name for item in tmp_path.iterdir()) == [copy_path.name, source_path.name]


def test_e5_swiss_repeat_cap_promotion_and_regular_vs_fontes_as_of(tmp_path: Path) -> None:
    db_path = tmp_path / "e5-swiss.db"
    with SqliteTournamentRepository.create_file(db_path) as repository:
        service = _service(repository)
        tournament = service.create_tournament(
            name="E5 Swiss Acceptance",
            ruleset=WESPA_0_1,
            planned_rounds=4,
            context=HUMAN,
        )
        tournament = service.add_division("Repeat", context=HUMAN)
        tournament = service.add_division("Groups", context=HUMAN)
        repeat_id = _division(tournament, "Repeat").id
        groups_id = _division(tournament, "Groups").id
        for name, rating in (("Repeat One", 1900), ("Repeat Two", 1800)):
            tournament = service.add_player(
                repeat_id, confirmed_player(name, rating=rating), context=HUMAN
            )
        for number in range(1, 9):
            tournament = service.add_player(
                groups_id,
                confirmed_player(f"Group {number}", rating=2000 - number * 10),
                context=HUMAN,
            )
        tournament = service.start_tournament(context=HUMAN)
        repeat_players = [player.id for player in _division(tournament, "Repeat").players]
        groups_players = [player.id for player in _division(tournament, "Groups").players]
        groups_display = _display_by_id(tournament, groups_id)
        groups_display_by_id = {
            str(player_id): str(number) for player_id, number in groups_display.items()
        }

        # Repeat division: hard cap refusal, explicit increase, then re-pair with a higher cap.
        service.create_round(repeat_id, context=HUMAN)
        service.pair_round(
            repeat_id,
            1,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=0),
            seed=7,
            as_of_round=0,
            context=HUMAN,
        )
        service.start_round(repeat_id, 1, context=HUMAN)
        service.record_game_result(repeat_id, 1, 1, 410, 350, context=HUMAN)
        service.create_round(repeat_id, context=HUMAN)
        before_refusal = service.get_tournament()
        before_refusal_history = service.audit_history()
        refused = _assert_refused(
            service,
            lambda: service.pair_round(
                repeat_id,
                2,
                strategy=SWISS_STRATEGY,
                options=SwissOptions(allowed_repeats=0),
                seed=8,
                as_of_round=1,
                context=HUMAN,
            ),
            DiagnosticCode.NO_LEGAL_DRAW,
        )
        diagnostic = refused.diagnostics[0]
        assert diagnostic.context["allowed_repeats"] == 0
        assert diagnostic.context["max_meetings_per_pair"] == 1
        assert diagnostic.context["suggested_action"] == "increase_allowed_repeats"
        assert _round(service.get_tournament(), repeat_id, 2).boards == ()
        assert _round(service.get_tournament(), repeat_id, 2).pairing_provenance is None
        assert service.get_tournament() == before_refusal
        assert service.audit_history() == before_refusal_history

        increased = service.pair_round(
            repeat_id,
            2,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=1),
            seed=8,
            as_of_round=1,
            context=HUMAN,
        )
        increased_round = _round(increased, repeat_id, 2)
        increased_payload = _snapshot_payload(increased_round)
        assert increased_payload["as_of_round"] == 1
        assert increased_payload["options"] == {"kind": "swiss", "allowed_repeats": 1}
        assert increased_round.boards[0].players == (repeat_players[0], repeat_players[1])
        assert increased_round.pairing_provenance is not None
        assert increased_round.pairing_provenance.seed == 8
        repeat_events = [
            event
            for event in _audit_trace(service.audit_history()[-1])
            if event["kind"] == "repeat_used"
        ]
        assert len(repeat_events) == 1
        assert repeat_events[0]["context"]["repeat_count"] == 1
        assert repeat_events[0]["context"]["allowed_repeats"] == 1
        plan_after_increase = service.get_tournament()
        history_after_increase = service.audit_history()

        with pytest.raises(PairingError) as still_refused:
            service.pair_round(
                repeat_id,
                2,
                strategy=SWISS_STRATEGY,
                options=SwissOptions(allowed_repeats=0),
                seed=9,
                as_of_round=1,
                context=HUMAN,
            )
        assert still_refused.value.diagnostics[0].code is DiagnosticCode.NO_LEGAL_DRAW
        assert service.get_tournament() == plan_after_increase
        assert service.audit_history() == history_after_increase
        assert _round(service.get_tournament(), repeat_id, 2).pairing_provenance == (
            increased_round.pairing_provenance
        )

        increased_again = service.pair_round(
            repeat_id,
            2,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=2),
            seed=9,
            as_of_round=1,
            context=HUMAN,
        )
        assert increased_again.state_version == plan_after_increase.state_version + 1
        re_paired_round = _round(increased_again, repeat_id, 2)
        re_paired_payload = _snapshot_payload(re_paired_round)
        assert re_paired_payload["options"] == {"kind": "swiss", "allowed_repeats": 2}
        assert re_paired_round.pairing_provenance is not None
        assert re_paired_round.pairing_provenance.seed == 9
        assert re_paired_round.pairing_provenance != increased_round.pairing_provenance

        # Groups division: round 1 pre-tournament seeding, round 2 regular as-of 1,
        # round 3 promotion from as-of 2, round 4 Fontes from the same as-of 2 snapshot.
        service.create_round(groups_id, context=HUMAN)
        service.pair_round(
            groups_id,
            1,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=0),
            seed=101,
            context=HUMAN,
        )
        round_one = service.get_round(groups_id, 1)
        payload_one = _snapshot_payload(round_one)
        assert payload_one["as_of_round"] == 0
        assert payload_one["options"] == {"kind": "swiss", "allowed_repeats": 0}
        assert [board.players for board in round_one.boards] == [
            (groups_players[0], groups_players[4]),
            (groups_players[1], groups_players[5]),
            (groups_players[2], groups_players[6]),
            (groups_players[3], groups_players[7]),
        ]
        trace_one = _audit_trace(service.audit_history()[-1])
        group_events_one = [event for event in trace_one if event["kind"] == "score_group_formed"]
        assert len(group_events_one) == 1
        assert group_events_one[0]["context"]["points_half_units"] == 0
        assert group_events_one[0]["context"]["player_count"] == 8
        service.start_round(groups_id, 1, context=HUMAN)
        for board_number, scores in enumerate(
            ((500, 400), (500, 400), (500, 400), (300, 500)),
            start=1,
        ):
            service.record_game_result(groups_id, 1, board_number, *scores, context=HUMAN)

        service.create_round(groups_id, context=HUMAN)
        service.pair_round(
            groups_id,
            2,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=0),
            seed=102,
            as_of_round=1,
            context=HUMAN,
        )
        round_two = service.get_round(groups_id, 2)
        payload_two = _snapshot_payload(round_two)
        assert payload_two["as_of_round"] == 1
        trace_two = _audit_trace(service.audit_history()[-1])
        group_events_two = [event for event in trace_two if event["kind"] == "score_group_formed"]
        assert [event["context"]["points_half_units"] for event in group_events_two] == [2, 0]
        assert [event["context"]["player_count"] for event in group_events_two] == [4, 4]
        assert {
            groups_display_by_id[player_id]
            for player_id in cast("list[str]", group_events_two[0]["context"]["players"])
        } == {"1", "2", "3", "8"}
        assert {
            groups_display_by_id[player_id]
            for player_id in cast("list[str]", group_events_two[1]["context"]["players"])
        } == {"4", "5", "6", "7"}
        service.start_round(groups_id, 2, context=HUMAN)
        round_two_boards = round_two.boards
        service.record_game_result(
            groups_id, 2, round_two_boards[0].number, 360, 360, context=HUMAN
        )
        for board in round_two_boards[1:]:
            service.record_game_result(groups_id, 2, board.number, 430, 350, context=HUMAN)

        service.create_round(groups_id, context=HUMAN)
        service.pair_round(
            groups_id,
            3,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=1),
            seed=103,
            as_of_round=2,
            context=HUMAN,
        )
        round_three = service.get_round(groups_id, 3)
        payload_three = _snapshot_payload(round_three)
        assert payload_three["as_of_round"] == 2
        trace_three = _audit_trace(service.audit_history()[-1])
        group_events_three = [
            event for event in trace_three if event["kind"] == "score_group_formed"
        ]
        assert any(
            cast(int, event["context"]["player_count"]) % 2 == 1 for event in group_events_three
        )
        assert any(event["kind"] == "group_promotion" for event in trace_three)
        service.start_round(groups_id, 3, context=HUMAN)
        for board in round_three.boards:
            service.record_game_result(groups_id, 3, board.number, 420, 360, context=HUMAN)

        # Fontes round 4 reuses as-of 2 and ignores round 3 results entirely.
        service.create_round(groups_id, context=HUMAN)
        service.pair_round(
            groups_id,
            4,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=1),
            seed=103,
            as_of_round=2,
            context=HUMAN,
        )
        round_four = service.get_round(groups_id, 4)
        payload_four = _snapshot_payload(round_four)
        assert payload_four["as_of_round"] == 2
        assert payload_four["players"] == payload_three["players"]
        assert round_four.boards == round_three.boards
        assert round_four.standalone_outcomes == round_three.standalone_outcomes
        assert service.audit_history()[-1].details_dict()["as_of_round"] == 2
        assert service.audit_history()[-1].details_dict()["strategy_identifier"] == "swiss"
        standings = service.get_division_standings(groups_id)
        assert standings == calculate_standings(service.get_tournament(), groups_id)
        assert any(row.points_half_units % 2 == 1 for row in standings.rows)

        # Public pure pairing fallback trace remains available in the same workflow.
        fallback_request = pairing_api.PairingRequest(
            ruleset=pairing_api.RulesetRef("wespa", "0.1"),
            division_id="fallback",
            round_number=2,
            players=(
                pairing_api.PairingPlayer(
                    "p1",
                    1,
                    history=pairing_api.PlayerHistory(rank=1, points_half_units=4),
                ),
                pairing_api.PairingPlayer(
                    "p2",
                    2,
                    history=pairing_api.PlayerHistory(rank=2, points_half_units=4),
                ),
                pairing_api.PairingPlayer(
                    "p3",
                    3,
                    history=pairing_api.PlayerHistory(
                        rank=3,
                        points_half_units=2,
                        previous_opponents=("p4",),
                        last_round_opponent="p4",
                    ),
                ),
                pairing_api.PairingPlayer(
                    "p4",
                    4,
                    history=pairing_api.PlayerHistory(
                        rank=4,
                        points_half_units=2,
                        previous_opponents=("p3",),
                        last_round_opponent="p3",
                    ),
                ),
            ),
            strategy=pairing_api.SWISS_STRATEGY,
            options=pairing_api.SwissOptions(allowed_repeats=0),
            seed=5,
            as_of_round=1,
        )
        fallback_outcome = pairing_api.pair(fallback_request)
        assert isinstance(fallback_outcome, pairing_api.PairingResult)
        assert any(
            event.kind is pairing_api.TraceEventKind.WHOLE_DIVISION_FALLBACK
            for event in fallback_outcome.trace
        )


QUARTILE_GROUPS: dict[int, tuple[tuple[str, ...], ...]] = {
    8: (("1", "4", "5", "8"), ("2", "3", "6", "7")),
    9: (("1", "4", "5", "9"), ("2", "3", "6", "7", "8")),
    10: (("1", "6", "7", "10"), ("2", "3", "4", "5", "8", "9")),
    11: (("1", "6", "7", "11"), ("2", "5", "8", "10"), ("3", "4", "9")),
    12: (("1", "6", "7", "12"), ("2", "5", "8", "11"), ("3", "4", "9", "10")),
    13: (("1", "6", "7", "13"), ("2", "5", "8", "12"), ("3", "4", "9", "10", "11")),
    14: (("1", "8", "9", "14"), ("2", "7", "10", "13"), ("3", "4", "5", "6", "11", "12")),
    15: (("1", "8", "9", "15"), ("2", "7", "10", "14"), ("3", "6", "11", "13"), ("4", "5", "12")),
}


def test_e5_quartile_shapes_blocks_byes_continuation_and_strategy_switch(
    tmp_path: Path,
) -> None:
    # Pure public API covers all 8-15 field shapes and agreed examples.
    for count, expected_groups in QUARTILE_GROUPS.items():
        request = pairing_api.PairingRequest(
            ruleset=pairing_api.RulesetRef("wespa", "0.1"),
            division_id="open",
            round_number=1,
            players=tuple(
                pairing_api.PairingPlayer(
                    str(number),
                    number,
                    history=pairing_api.PlayerHistory(rank=number),
                )
                for number in range(1, count + 1)
            ),
            strategy=pairing_api.QUARTILE_STRATEGY,
            options=pairing_api.QuartileOptions(),
            seed=2026,
            as_of_round=0,
        )
        outcome = pairing_api.pair(request)
        assert isinstance(outcome, pairing_api.PairingResult)
        groups = tuple(
            cast("tuple[str, ...]", event.context["players"])
            for event in outcome.trace
            if event.kind is pairing_api.TraceEventKind.QUARTILE_GROUP_FORMED
        )
        assert groups == expected_groups
        assert len(outcome.byes) == count % 2

    db_path = tmp_path / "e5-quartile.db"
    with SqliteTournamentRepository.create_file(db_path) as repository:
        service = _service(repository)
        tournament = service.create_tournament(
            name="E5 Quartile Acceptance",
            ruleset=WESPA_0_1,
            planned_rounds=4,
            default_bye_spread=80,
            context=HUMAN,
        )
        tournament = service.add_division("Block13", context=HUMAN)
        tournament = service.add_division("Switch10", context=HUMAN)
        block_id = _division(tournament, "Block13").id
        switch_id = _division(tournament, "Switch10").id
        for number in range(1, 14):
            tournament = service.add_player(
                block_id,
                confirmed_player(f"Block {number:02d}", rating=2200 - number * 20),
                context=HUMAN,
            )
        for number in range(1, 11):
            tournament = service.add_player(
                switch_id,
                confirmed_player(f"Switch {number:02d}", rating=2100 - number * 20),
                context=HUMAN,
            )
        tournament = service.start_tournament(context=HUMAN)
        block_players = [player.id for player in _division(tournament, "Block13").players]
        block_display = _display_by_id(tournament, block_id)
        switch_display = _display_by_id(tournament, switch_id)
        by_display = {number: block_players[number - 1] for number in range(1, 14)}

        expected_block_pairs: dict[int, list[tuple[int, int]]] = {
            1: [(1, 13), (6, 7), (2, 12), (5, 8), (3, 11), (4, 10)],
            2: [(1, 7), (6, 13), (2, 8), (5, 12), (3, 10), (4, 9)],
            3: [(1, 6), (7, 13), (2, 5), (8, 12), (3, 4), (9, 11)],
        }
        expected_block_byes = {1: 9, 2: 11, 3: 10}
        block_start_players: Any = None
        for round_number in (1, 2, 3):
            service.create_round(block_id, context=HUMAN)
            options = (
                QuartileOptions() if round_number == 1 else QuartileOptions(block_start_round=1)
            )
            paired = service.pair_round(
                block_id,
                round_number,
                strategy=QUARTILE_STRATEGY,
                options=options,
                seed=4242,
                context=HUMAN,
            )
            round_ = _round(paired, block_id, round_number)
            payload = _snapshot_payload(round_)
            assert payload["as_of_round"] == 0
            assert payload["seed"] == 4242
            assert payload["options"] == {
                "kind": "quartile",
                "block_start_round": None if round_number == 1 else 1,
            }
            if block_start_players is None:
                block_start_players = payload["players"]
            else:
                assert payload["players"] == block_start_players
                for player_entry in cast("list[dict[str, Any]]", payload["players"]):
                    history = cast("dict[str, Any]", player_entry["history"])
                    assert history["games"] == 0
                    assert history["points_half_units"] == 0
                    assert history["spread"] == 0
            assert [board.players for board in round_.boards] == [
                (by_display[first], by_display[second])
                for first, second in expected_block_pairs[round_number]
            ]
            assert len(round_.standalone_outcomes) == 1
            assert (
                round_.standalone_outcomes[0].player_id
                == by_display[expected_block_byes[round_number]]
            )
            assert round_.standalone_outcomes[0].kind is StandaloneOutcomeKind.BYE
            assert round_.standalone_outcomes[0].spread == 80
            details = service.audit_history()[-1].details_dict()
            assert details["strategy_identifier"] == "quartile"
            assert details["as_of_round"] == 0
            assert details["seed"] == 4242
            assert details["block_start_round"] == 1
            assert details["round_offset"] == round_number
            trace = _audit_trace(service.audit_history()[-1])
            assert _trace_groups_display(trace, block_display) == list(QUARTILE_GROUPS[13])
            assert any(
                event["kind"] == "quartile_block_selected"
                and event["context"]["round_offset"] == round_number
                for event in trace
            )
            service.start_round(block_id, round_number, context=HUMAN)
            for board in round_.boards:
                service.record_game_result(
                    block_id,
                    round_number,
                    board.number,
                    400,
                    350,
                    context=HUMAN,
                )

        # Fresh Quartile block after a complete three-round block.
        service.create_round(block_id, context=HUMAN)
        fresh = service.pair_round(
            block_id,
            4,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(block_start_round=4),
            seed=909,
            context=HUMAN,
        )
        fresh_round = _round(fresh, block_id, 4)
        fresh_payload = _snapshot_payload(fresh_round)
        assert fresh_payload["as_of_round"] == 3
        assert fresh_payload["options"] == {
            "kind": "quartile",
            "block_start_round": 4,
        }
        fresh_details = service.audit_history()[-1].details_dict()
        assert fresh_details["block_start_round"] == 4
        assert fresh_details["round_offset"] == 1
        assert fresh_details["as_of_round"] == 3
        assert any(
            cast("dict[str, Any]", entry["history"])["games"] > 0
            for entry in cast("list[dict[str, Any]]", fresh_payload["players"])
        )
        service.start_round(block_id, 4, context=HUMAN)
        for board in fresh_round.boards:
            service.record_game_result(block_id, 4, board.number, 420, 380, context=HUMAN)

        # 10-player block: groups of 4 and 6, no byes, no repeated pairs in three rounds.
        seen_pairs: set[frozenset[PlayerId]] = set()
        switch_start_players: Any = None
        for round_number in (1, 2, 3):
            service.create_round(switch_id, context=HUMAN)
            paired = service.pair_round(
                switch_id,
                round_number,
                strategy=QUARTILE_STRATEGY,
                options=(
                    QuartileOptions() if round_number == 1 else QuartileOptions(block_start_round=1)
                ),
                seed=777,
                context=HUMAN,
            )
            round_ = _round(paired, switch_id, round_number)
            payload = _snapshot_payload(round_)
            assert payload["as_of_round"] == 0
            if switch_start_players is None:
                switch_start_players = payload["players"]
            else:
                assert payload["players"] == switch_start_players
            assert round_.standalone_outcomes == ()
            assert len(round_.boards) == 5
            trace = _audit_trace(service.audit_history()[-1])
            assert _trace_groups_display(trace, switch_display) == list(QUARTILE_GROUPS[10])
            for board in round_.boards:
                pair_key = frozenset(board.players)
                assert pair_key not in seen_pairs
                seen_pairs.add(pair_key)
            service.start_round(switch_id, round_number, context=HUMAN)
            for board in round_.boards:
                service.record_game_result(
                    switch_id,
                    round_number,
                    board.number,
                    400,
                    360,
                    context=HUMAN,
                )
        assert len(seen_pairs) == 15

        # After three rounds the group structure is discarded; strategy switching is allowed.
        service.create_round(switch_id, context=HUMAN)
        switched = service.pair_round(
            switch_id,
            4,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=2),
            seed=55,
            context=HUMAN,
        )
        switched_round = _round(switched, switch_id, 4)
        switched_payload = _snapshot_payload(switched_round)
        assert switched_payload["as_of_round"] == 3
        assert switched_payload["options"] == {"kind": "swiss", "allowed_repeats": 2}
        assert "block_start_round" not in service.audit_history()[-1].details_dict()
        assert any(
            cast("dict[str, Any]", entry["history"])["games"] > 0
            for entry in cast("list[dict[str, Any]]", switched_payload["players"])
        )
        service.start_round(switch_id, 4, context=HUMAN)
        for board in switched_round.boards:
            service.record_game_result(switch_id, 4, board.number, 410, 350, context=HUMAN)
        assert switch_display
        completed = service.complete_tournament(context=HUMAN)
        assert completed.status is TournamentStatus.COMPLETED
        assert all(
            round_.status is RoundStatus.COMPLETED
            for division in completed.divisions
            for round_ in division.rounds
        )
        assert len(seen_pairs) == 15


def test_e5_quartile_refusals_are_atomic(tmp_path: Path) -> None:
    db_path = tmp_path / "e5-quartile-refusals.db"
    with SqliteTournamentRepository.create_file(db_path) as repository:
        service = _service(repository)
        tournament = service.create_tournament(
            name="E5 Quartile Refusals",
            ruleset=WESPA_0_1,
            planned_rounds=2,
            context=HUMAN,
        )
        for division_name, count, prefix in (
            ("Drift", 10, "Drift"),
            ("Cleared", 10, "Cleared"),
            ("Small", 7, "Small"),
        ):
            tournament = service.add_division(division_name, context=HUMAN)
            division_id = _division(tournament, division_name).id
            for number in range(1, count + 1):
                tournament = service.add_player(
                    division_id,
                    confirmed_player(f"{prefix} {number:02d}", rating=2000 - number * 10),
                    context=HUMAN,
                )
        tournament = service.start_tournament(context=HUMAN)
        drift_id = _division(tournament, "Drift").id
        cleared_id = _division(tournament, "Cleared").id
        small_id = _division(tournament, "Small").id
        drift_players = [player.id for player in _division(tournament, "Drift").players]

        # Minimum field size: 7 eligible players refuses without touching draft state.
        service.create_round(small_id, context=HUMAN)
        too_small = _assert_refused(
            service,
            lambda: service.pair_round(
                small_id,
                1,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(),
                seed=7,
                context=HUMAN,
            ),
            DiagnosticCode.NO_LEGAL_DRAW,
            reason="below_minimum_field_size",
        )
        assert too_small.diagnostics[0].context["minimum_eligible_player_count"] == 8
        assert _round(service.get_tournament(), small_id, 1).boards == ()
        assert _round(service.get_tournament(), small_id, 1).pairing_provenance is None

        service.create_round(drift_id, context=HUMAN)
        service.pair_round(
            drift_id,
            1,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(),
            seed=42,
            context=HUMAN,
        )
        service.start_round(drift_id, 1, context=HUMAN)
        for board in service.get_round(drift_id, 1).boards:
            service.record_game_result(drift_id, 1, board.number, 400, 350, context=HUMAN)
        service.create_round(drift_id, context=HUMAN)

        _assert_refused(
            service,
            lambda: service.pair_round(
                drift_id,
                2,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(),
                seed=42,
                context=HUMAN,
            ),
            DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
            reason="unfinished_block_restart",
        )
        _assert_refused(
            service,
            lambda: service.pair_round(
                drift_id,
                2,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(block_start_round=2),
                seed=42,
                context=HUMAN,
            ),
            DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
            reason="unfinished_block_restart",
        )
        _assert_refused(
            service,
            lambda: service.pair_round(
                drift_id,
                2,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(block_start_round=3),
                seed=42,
                context=HUMAN,
            ),
            DiagnosticCode.UNSUPPORTED_ROUND_NUMBER,
        )
        _assert_refused(
            service,
            lambda: service.pair_round(
                drift_id,
                2,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(block_start_round=1),
                seed=43,
                context=HUMAN,
            ),
            DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
            reason="seed_mismatch",
        )
        _assert_refused(
            service,
            lambda: service.pair_round(
                drift_id,
                2,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(block_start_round=1),
                seed=42,
                as_of_round=1,
                context=HUMAN,
            ),
            DiagnosticCode.INVALID_AS_OF_ROUND,
            reason="block_start_as_of_mismatch",
        )
        _assert_refused(
            service,
            lambda: service.pair_round(
                drift_id,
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
                drift_id,
                2,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(block_start_round=1),
                seed=cast(int, True),
                context=HUMAN,
            ),
            DiagnosticCode.INVALID_SEED,
        )
        _assert_refused(
            service,
            lambda: service.pair_round(
                drift_id,
                2,
                strategy=SWISS_STRATEGY,
                options=SwissOptions(allowed_repeats=1),
                seed=42,
                context=HUMAN,
            ),
            DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
            reason="active_block_strategy_switch",
        )
        _assert_refused(
            service,
            lambda: service.pair_round(
                drift_id,
                2,
                strategy=KING_OF_THE_HILL_STRATEGY,
                options=KingOfTheHillOptions(),
                seed=42,
                context=HUMAN,
            ),
            DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
            reason="active_block_strategy_switch",
        )
        assert _round(service.get_tournament(), drift_id, 2).boards == ()
        assert _round(service.get_tournament(), drift_id, 2).pairing_provenance is None

        service.withdraw_player(drift_players[-1], context=HUMAN)
        _assert_refused(
            service,
            lambda: service.pair_round(
                drift_id,
                2,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(block_start_round=1),
                seed=42,
                context=HUMAN,
            ),
            DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
            reason="player_snapshot_mismatch",
        )

        # Clearing prior-round provenance by a direct draft edit refuses continuation atomically.
        service.create_round(cleared_id, context=HUMAN)
        service.pair_round(
            cleared_id,
            1,
            strategy=QUARTILE_STRATEGY,
            options=QuartileOptions(),
            seed=42,
            context=HUMAN,
        )
        service.create_round(cleared_id, context=HUMAN)
        cleared = service.set_draft_board_first_player(
            cleared_id,
            1,
            1,
            None,
            context=HUMAN,
        )
        assert _round(cleared, cleared_id, 1).pairing_provenance is None
        _assert_refused(
            service,
            lambda: service.pair_round(
                cleared_id,
                2,
                strategy=QUARTILE_STRATEGY,
                options=QuartileOptions(block_start_round=1),
                seed=42,
                context=HUMAN,
            ),
            DiagnosticCode.QUARTILE_BLOCK_CONTINUITY,
            reason="missing_provenance",
        )
        assert _round(service.get_tournament(), cleared_id, 2).boards == ()
        assert _round(service.get_tournament(), cleared_id, 2).pairing_provenance is None


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "dornkirk.cli", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_e5_plan_prepare_simulation_and_cli_path(tmp_path: Path) -> None:
    plan_path = REPO_ROOT / "examples" / "e5_plan.toml"
    scenario_path = REPO_ROOT / "examples" / "e5_scenario.toml"
    plan = load_plan_toml(plan_path)
    scenario = load_scenario_toml(scenario_path)
    assert plan.name == "Dornkirk E5 Example Lab"
    assert scenario.master_seed == 20260505

    database_path = tmp_path / "prepared-e5.db"
    prepared = _run_cli("prepare", str(plan_path), "--database", str(database_path))
    assert prepared.returncode == 0, prepared.stderr
    assert "Prepared 'Dornkirk E5 Example Lab' in setup stage at version 1" in prepared.stdout
    assert "effective_plan_exportable: yes" in prepared.stdout
    assert "tournament.prepare by local-director (human)" in prepared.stdout
    with SqliteTournamentRepository.open(database_path) as repository:
        service = _service(repository)
        tournament = service.get_tournament()
        history = service.audit_history()
        view = service.get_tournament_plan()
    assert tournament.status is TournamentStatus.SETUP
    assert tournament.state_version == 1
    assert tournament.prepared_plan is not None
    assert tournament.prepared_plan.digest == plan_digest(plan)
    assert view.schedule_complete
    assert view.effective_plan is not None
    assert parse_plan_toml(view.export_toml()) == view.effective_plan
    assert len(history) == 1
    assert history[0].operation == "tournament.prepare"
    schedule = tournament.pairing_schedule[0]
    assert [policy.round_number for policy in schedule.rounds] == [1, 2, 3, 4, 5, 6]
    assert [policy.strategy_identifier for policy in schedule.rounds] == [
        "quartile",
        "quartile",
        "quartile",
        "swiss",
        "king_of_the_hill",
        "queen_of_the_hill",
    ]
    assert [policy.as_of_round for policy in schedule.rounds] == [0, 0, 0, 2, None, 0]

    with sqlite3.connect(database_path) as connection:
        versions = [
            cast(int, row[0])
            for row in connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        ]
        assert versions == [1, 2, 3, 4, 5, 6]
        raw_options = {
            cast(int, row[0]): cast(str, row[1])
            for row in connection.execute(
                "SELECT round_number, options_json FROM pairing_schedule ORDER BY round_number"
            ).fetchall()
        }
    assert raw_options[1] == (
        '{"$dornkirk_schedule_policy":{"as_of_round":0,'
        '"options":{"block_start_round":1,"seed":123},"version":1}}'
    )
    assert raw_options[4] == (
        '{"$dornkirk_schedule_policy":{"as_of_round":2,'
        '"options":{"allowed_repeats":2},"version":1}}'
    )
    assert raw_options[5] == '{"seed":11}'
    assert raw_options[6] == (
        '{"$dornkirk_schedule_policy":{"as_of_round":0,"options":{"seed":12},"version":1}}'
    )

    run_output = tmp_path / "e5-run"
    run_result = _run_cli(
        "run",
        str(plan_path),
        str(scenario_path),
        "--output",
        str(run_output),
    )
    assert run_result.returncode == 0, run_result.stderr
    assert "Simulation completed" in run_result.stdout
    assert sorted(item.name for item in run_output.iterdir()) == [
        "report.html",
        "run.json",
        "tournament.db",
    ]
    document = cast(
        "dict[str, Any]",
        json.loads((run_output / "run.json").read_text(encoding="utf-8")),
    )
    assert document["ok"] is True
    assert document["status"] == "completed"
    assert document["versions"]["tournament_schema"] == 6
    assert document["summary"]["plan_digest"] == plan_digest(plan)
    assert document["summary"]["completed_round_count"] == 6
    assert document["summary"]["failure_count"] == 0
    assert document["plan"]["resolved"]["schedule"][0]["rounds"][0]["as_of_round"] == 0
    open_resolved = next(
        item for item in document["plan"]["resolved"]["schedule"] if item["division_key"] == "open"
    )
    assert [round_["as_of_round"] for round_ in open_resolved["rounds"]] == [
        0,
        0,
        0,
        2,
        None,
        0,
    ]
    assert [entry["as_of_round"] for entry in document["schedule"][0]["rounds"]] == [
        0,
        0,
        0,
        2,
        None,
        0,
    ]
    pairing_seeds = document["seeds"]["pairing"]
    assert [item["strategy_identifier"] for item in pairing_seeds] == [
        "quartile",
        "quartile",
        "quartile",
        "swiss",
        "king_of_the_hill",
        "queen_of_the_hill",
    ]
    assert [item["seed"] for item in pairing_seeds] == [
        123,
        123,
        123,
        derive_pairing_seed(scenario.master_seed, "open", 4),
        11,
        12,
    ]
    assert [item["source"] for item in pairing_seeds] == [
        "plan",
        "plan",
        "plan",
        "derived",
        "plan",
        "plan",
    ]

    with SqliteTournamentRepository.open(run_output / "tournament.db") as repository:
        run_service = TournamentService(repository)
        run_tournament = run_service.get_tournament()
        run_history = run_service.audit_history()
    assert run_tournament.status is TournamentStatus.COMPLETED
    assert run_tournament.state_version == len(run_history)
    round_provenance = {
        round_.number: round_.pairing_provenance for round_ in run_tournament.divisions[0].rounds
    }
    snapshots: dict[int, dict[str, Any]] = {}
    for number, provenance in round_provenance.items():
        assert provenance is not None
        loaded = json.loads(provenance.input_snapshot)
        assert isinstance(loaded, dict)
        snapshots[number] = cast("dict[str, Any]", loaded)
    assert [snapshots[number]["as_of_round"] for number in range(1, 7)] == [0, 0, 0, 2, 4, 0]
    assert snapshots[1]["options"] == {
        "kind": "quartile",
        "block_start_round": 1,
    }
    assert snapshots[2]["options"] == {
        "kind": "quartile",
        "block_start_round": 1,
    }
    assert snapshots[2]["players"] == snapshots[1]["players"]
    assert snapshots[3]["players"] == snapshots[1]["players"]
    assert snapshots[4]["options"] == {"kind": "swiss", "allowed_repeats": 2}
    assert snapshots[5]["options"] == {"kind": "king_of_the_hill"}
    assert snapshots[6]["options"] == {"kind": "queen_of_the_hill"}
    assert sum(entry.operation == "round.pair" for entry in run_history) == 6
    for entry in run_history:
        if entry.operation != "round.pair":
            continue
        details = entry.details_dict()
        assert "trace" in details
        assert "input_snapshot_sha256" in details
    assert "Dornkirk E5 Example Lab" in (run_output / "report.html").read_text(encoding="utf-8")


def test_e5_example_runs_and_persists_state(tmp_path: Path) -> None:
    script = REPO_ROOT / "examples" / "e5_pairing.py"
    database_path = tmp_path / "e5-pairing-example.db"
    result = subprocess.run(
        [sys.executable, str(script), str(database_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    for line in (
        "Round Hill/1: king_of_the_hill, seed 2026, as_of 0",
        "Round Hill/2: queen_of_the_hill, seed 2026, as_of 1",
        "Swiss repeat cap refused at round 2: no_legal_draw",
        "Round Swiss/2: swiss, seed 8, as_of 1, allowed_repeats=1",
        "Round Swiss/3: swiss, seed 9, as_of 0, allowed_repeats=0",
        "Round Quartile/1: quartile, seed 2026, as_of 0",
        "Round Quartile/2: quartile, seed 2026, as_of 0, block_start_round=1",
        "Bye: Quinn Quartile 04 (spread +75)",
        "Completed 'Dornkirk E5 Pairing Night' (3 divisions, 9 paired rounds",
    ):
        assert line in result.stdout

    with SqliteTournamentRepository.open(database_path) as repository:
        service = _service(repository)
        tournament = service.get_tournament()
        history = service.audit_history()
    assert tournament.status is TournamentStatus.COMPLETED
    assert tournament.ruleset == WESPA_0_1
    assert tournament.default_bye_spread == 75
    assert [division.name for division in tournament.divisions] == ["Hill", "Swiss", "Quartile"]
    assert all(
        round_.status is RoundStatus.COMPLETED
        for division in tournament.divisions
        for round_ in division.rounds
    )
    strategies = {
        division.name: [
            cast("Any", round_.pairing_provenance).strategy_identifier for round_ in division.rounds
        ]
        for division in tournament.divisions
    }
    assert strategies == {
        "Hill": ["king_of_the_hill", "queen_of_the_hill", "king_of_the_hill"],
        "Swiss": ["swiss", "swiss", "swiss"],
        "Quartile": ["quartile", "quartile", "quartile"],
    }
    swiss = _division(tournament, "Swiss")
    swiss_payloads = [_snapshot_payload(round_) for round_ in swiss.rounds]
    assert [payload["as_of_round"] for payload in swiss_payloads] == [0, 1, 0]
    assert [payload["options"]["allowed_repeats"] for payload in swiss_payloads] == [0, 1, 0]
    quartile = _division(tournament, "Quartile")
    quartile_payloads = [_snapshot_payload(round_) for round_ in quartile.rounds]
    assert [payload["as_of_round"] for payload in quartile_payloads] == [0, 0, 0]
    assert [payload["options"]["block_start_round"] for payload in quartile_payloads] == [
        None,
        1,
        1,
    ]
    assert quartile_payloads[1]["players"] == quartile_payloads[0]["players"]
    assert quartile_payloads[2]["players"] == quartile_payloads[0]["players"]
    quartile_bye_names = {
        next(
            player.details.name
            for player in quartile.players
            if player.id == round_.standalone_outcomes[0].player_id
        )
        for round_ in quartile.rounds
    }
    assert quartile_bye_names == {
        "Quinn Quartile 03",
        "Quinn Quartile 04",
        "Quinn Quartile 09",
    }
    assert all(round_.standalone_outcomes[0].spread == 75 for round_ in quartile.rounds)
    assert len(history) == tournament.state_version
    assert sum(entry.operation == "round.pair" for entry in history) == 9
    for entry in history:
        if entry.operation == "round.pair":
            assert _audit_trace(entry)


def test_e5_example_rejects_bad_usage_and_existing_file(tmp_path: Path) -> None:
    script = REPO_ROOT / "examples" / "e5_pairing.py"
    existing = tmp_path / "existing.db"
    existing.write_bytes(b"keep")
    usage = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert usage.returncode == 2
    assert "Usage:" in usage.stderr
    refused = subprocess.run(
        [sys.executable, str(script), str(existing)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode == 1
    assert "Could not create example tournament" in refused.stderr
    assert existing.read_bytes() == b"keep"


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    return modules


def test_e5_architecture_boundaries_and_schema_version_stay_v4(tmp_path: Path) -> None:
    src_root = REPO_ROOT / "src" / "dornkirk"
    forbidden = {
        "sqlite3",
        "textual",
        "rich",
        "openai",
        "anthropic",
        "requests",
        "httpx",
        "urllib",
        "http",
        "socket",
        "ssl",
        "subprocess",
    }
    violations: list[str] = []
    for package_name in ("pairing", "tournament_plan"):
        package_root = src_root / package_name
        source_files = sorted(package_root.glob("*.py"))
        assert source_files
        for path in source_files:
            for module in sorted(_imported_modules(path)):
                top_level = module.split(".", maxsplit=1)[0]
                if top_level == "dornkirk":
                    allowed = module == f"dornkirk.{package_name}" or module.startswith(
                        f"dornkirk.{package_name}."
                    )
                    if not allowed:
                        violations.append(f"{package_name}/{path.name}: imports {module}")
                    continue
                if top_level in forbidden or top_level not in sys.stdlib_module_names:
                    violations.append(f"{package_name}/{path.name}: imports {module}")
    assert violations == []

    database_path = tmp_path / "schema-v4.db"
    with SqliteTournamentRepository.create_file(database_path):
        pass
    with sqlite3.connect(database_path) as connection:
        versions = [
            cast(int, row[0])
            for row in connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        ]
        tables = {
            cast(str, row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
    assert versions == [1, 2, 3, 4, 5, 6]
    assert tables == {
        "audit_entries",
        "board_outcomes",
        "boards",
        "divisions",
        "pairing_schedule",
        "players",
        "prepared_plan_divisions",
        "prepared_plan_players",
        "round_participants",
        "rounds",
        "schema_migrations",
        "standalone_outcomes",
        "tournament",
    }

    # The E5 example plan uses the public no-schema-bump wrapper in options_json.
    plan_path = REPO_ROOT / "examples" / "e5_plan.toml"
    database_path_two = tmp_path / "schema-v4-plan.db"
    prepared = _run_cli("prepare", str(plan_path), "--database", str(database_path_two))
    assert prepared.returncode == 0, prepared.stderr
    with sqlite3.connect(database_path_two) as connection:
        assert connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone() == (6,)
