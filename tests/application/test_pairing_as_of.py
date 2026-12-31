"""Application-level as-of snapshot projection, new strategies, and provenance."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from dornkirk.application import (
    KING_OF_THE_HILL_STRATEGY,
    QUARTILE_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    SWISS_STRATEGY,
    Actor,
    ChangeSource,
    DiagnosticCode,
    InMemoryTournamentRepository,
    KingOfTheHillOptions,
    PairingError,
    PairingOptions,
    QuartileOptions,
    QueenOfTheHillOptions,
    RequestContext,
    StrategyRef,
    SwissOptions,
    TournamentService,
)
from dornkirk.application.pairing import build_pairing_request
from dornkirk.domain import (
    Board,
    DivisionId,
    PlayerId,
    Round,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
)
from dornkirk.pairing import PairingFailure, pair, serialize_trace
from dornkirk.rules import calculate_standings
from dornkirk.storage import SqliteTournamentRepository
from tests.support import confirmed_player

NOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
HUMAN = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
RULESET = ("wespa", "0.1")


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
    player_specs: Sequence[tuple[str, int | None]],
    *,
    planned_rounds: int = 4,
    default_bye_spread: int = 100,
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    tournament = service.create_tournament(
        name="Pairing Projection Open",
        ruleset=RulesetRef(*RULESET),
        planned_rounds=planned_rounds,
        default_bye_spread=default_bye_spread,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for name, rating in player_specs:
        tournament = service.add_player(
            division_id,
            confirmed_player(name, rating=rating),
            context=HUMAN,
        )
    tournament = service.start_tournament(context=HUMAN)
    return tournament, division_id, tuple(player.id for player in tournament.divisions[0].players)


def _round(tournament: Tournament, number: int = 1) -> Round:
    return tournament.divisions[0].rounds[number - 1]


def _snapshot_payload(tournament: Tournament, number: int = 1) -> dict[str, Any]:
    round_ = _round(tournament, number)
    provenance = round_.pairing_provenance
    assert provenance is not None
    payload = json.loads(provenance.input_snapshot)
    assert isinstance(payload, dict)
    return cast("dict[str, Any]", payload)


def _history_by_display_number(payload: dict[str, Any]) -> dict[int, dict[str, Any]]:
    players = cast("list[dict[str, Any]]", payload["players"])
    return {
        cast(int, entry["display_number"]): cast("dict[str, Any]", entry["history"])
        for entry in players
    }


def _play_manual_round(
    service: TournamentService,
    division_id: DivisionId,
    round_number: int,
    boards: Sequence[tuple[PlayerId, PlayerId, PlayerId, int, int]],
    byes: Sequence[PlayerId] = (),
    *,
    bye_spread: int = 100,
) -> Tournament:
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        round_number,
        tuple(
            Board(index, (player_1, player_2), first_player_id=first)
            for index, (player_1, player_2, first, _, _) in enumerate(boards, start=1)
        ),
        tuple(
            StandaloneOutcome(player_id, StandaloneOutcomeKind.BYE, bye_spread)
            for player_id in byes
        ),
        context=HUMAN,
    )
    service.start_round(division_id, round_number, context=HUMAN)
    for index, (_, _, _, score_1, score_2) in enumerate(boards, start=1):
        service.record_game_result(
            division_id,
            round_number,
            index,
            score_1,
            score_2,
            context=HUMAN,
        )
    return service.get_tournament()


def test_round_zero_seeding_ranks_by_rating_with_ties_missing_last_and_zero_history() -> None:
    service, _ = _new_service()
    _, division_id, players = _started_tournament(
        service,
        [
            ("Alice", 1800),
            ("Bob", 2000),
            ("Cara", 1800),
            ("Dan", None),
            ("Eve", None),
        ],
        planned_rounds=1,
    )
    alice, bob, cara, dan, eve = players
    service.withdraw_player(eve, context=HUMAN)
    service.create_round(division_id, context=HUMAN)

    paired = service.pair_round(
        division_id,
        1,
        strategy=KING_OF_THE_HILL_STRATEGY,
        options=KingOfTheHillOptions(),
        seed=11,
        context=HUMAN,
    )

    payload = _snapshot_payload(paired)
    assert payload["as_of_round"] == 0
    assert payload["options"] == {"kind": "king_of_the_hill"}
    by_number = _history_by_display_number(payload)
    assert [by_number[number]["rank"] for number in range(1, 6)] == [2, 1, 2, 4, 4]
    for number in range(1, 6):
        history = by_number[number]
        assert history["points_half_units"] == 0
        assert history["spread"] == 0
        assert history["games"] == 0
        assert history["wins"] == 0
        assert history["draws"] == 0
        assert history["losses"] == 0
        assert history["byes"] == 0
        assert history["forfeits"] == 0
        assert history["previous_opponents"] == []
        assert history["first_player_count"] == 0
        assert history["second_player_count"] == 0
        assert history["last_round_opponent"] is None

    players_payload = {
        cast(int, entry["display_number"]): entry
        for entry in cast("list[dict[str, Any]]", payload["players"])
    }
    assert players_payload[5]["eligible"] is False
    assert {players_payload[number]["player_id"] for number in range(1, 5)} == {
        str(alice),
        str(bob),
        str(cara),
        str(dan),
    }
    assert {player_id for board in _round(paired).boards for player_id in board.players} <= {
        alice,
        bob,
        cara,
        dan,
    }
    assert eve not in _round(paired).entry_player_ids

    paired_provenance = _round(paired).pairing_provenance
    assert paired_provenance is not None
    audit_history = service.audit_history()
    details = audit_history[-1].details_dict()
    assert details["as_of_round"] == 0
    assert details["strategy_identifier"] == "king_of_the_hill"
    assert details["seed"] == 11
    assert (
        details["input_snapshot_sha256"]
        == hashlib.sha256(paired_provenance.input_snapshot.encode("utf-8")).hexdigest()
    )
    trace_text = cast(str, details["trace"])
    trace_events = json.loads(trace_text)
    assert isinstance(trace_events, list) and trace_events
    assert any(event["kind"] == "ranking_tie" for event in trace_events)

    replaced = service.pair_round(
        division_id,
        1,
        strategy=KING_OF_THE_HILL_STRATEGY,
        options=KingOfTheHillOptions(),
        seed=11,
        context=HUMAN,
    )
    assert _round(replaced).boards == _round(paired).boards
    assert _round(replaced).standalone_outcomes == _round(paired).standalone_outcomes
    assert _round(replaced).pairing_provenance == _round(paired).pairing_provenance
    assert replaced.state_version == paired.state_version + 1
    assert service.audit_history()[-1].details_dict()["trace"] == trace_text


def test_as_of_one_projection_ignores_later_results_and_sets_last_round_opponent() -> None:
    service, _ = _new_service()
    _, division_id, players = _started_tournament(
        service,
        [("Alice", 1800), ("Bob", 1700), ("Cara", 1600), ("Dan", 1500)],
        planned_rounds=3,
    )
    alice, bob, cara, dan = players
    _play_manual_round(
        service,
        division_id,
        1,
        [
            (alice, bob, alice, 400, 300),
            (cara, dan, dan, 320, 390),
        ],
    )
    _play_manual_round(
        service,
        division_id,
        2,
        [
            (cara, alice, cara, 500, 310),
            (bob, dan, bob, 360, 310),
        ],
    )
    service.create_round(division_id, context=HUMAN)
    service.withdraw_player(dan, context=HUMAN)

    paired = service.pair_round(
        division_id,
        3,
        strategy=SWISS_STRATEGY,
        options=SwissOptions(allowed_repeats=1),
        seed=21,
        as_of_round=1,
        context=HUMAN,
    )
    payload = _snapshot_payload(paired, 3)
    assert payload["as_of_round"] == 1
    assert payload["options"] == {"kind": "swiss", "allowed_repeats": 1}
    by_number = _history_by_display_number(payload)
    # Round 1 only: Alice beat Bob, Dan beat Cara.
    assert by_number[1]["points_half_units"] == 2
    assert by_number[1]["spread"] == 100
    assert by_number[1]["previous_opponents"] == [str(bob)]
    assert by_number[1]["first_player_count"] == 1
    assert by_number[1]["second_player_count"] == 0
    assert by_number[1]["last_round_opponent"] == str(bob)
    assert by_number[2]["points_half_units"] == 0
    assert by_number[2]["spread"] == -100
    assert by_number[2]["previous_opponents"] == [str(alice)]
    assert by_number[2]["last_round_opponent"] == str(alice)
    assert by_number[3]["points_half_units"] == 0
    assert by_number[3]["spread"] == -70
    assert by_number[3]["previous_opponents"] == [str(dan)]
    assert by_number[3]["last_round_opponent"] == str(dan)
    assert by_number[4]["points_half_units"] == 2
    assert by_number[4]["spread"] == 70
    assert by_number[4]["previous_opponents"] == [str(cara)]
    assert by_number[4]["last_round_opponent"] == str(cara)

    players_payload = {
        cast(int, entry["display_number"]): entry
        for entry in cast("list[dict[str, Any]]", payload["players"])
    }
    assert players_payload[4]["eligible"] is False
    assert dan not in _round(paired, 3).entry_player_ids

    details = service.audit_history()[-1].details_dict()
    assert details["as_of_round"] == 1
    current = service.get_tournament()
    expected_request = build_pairing_request(
        current,
        current.divisions[0],
        _round(paired, 3),
        strategy=SWISS_STRATEGY,
        options=SwissOptions(allowed_repeats=1),
        seed=21,
        as_of_round=1,
    )
    expected_outcome = pair(expected_request)
    assert not isinstance(expected_outcome, PairingFailure)
    assert details["trace"] == serialize_trace(expected_outcome.trace)


def test_fontes_n_minus_two_projection_includes_only_rounds_through_as_of() -> None:
    service, _ = _new_service()
    _, division_id, players = _started_tournament(
        service,
        [("Alice", 1800), ("Bob", 1700), ("Cara", 1600), ("Dan", 1500), ("Eve", 1400)],
        planned_rounds=5,
    )
    alice, bob, cara, dan, eve = players
    _play_manual_round(
        service,
        division_id,
        1,
        [(alice, bob, alice, 410, 350), (cara, dan, cara, 390, 370)],
        byes=(eve,),
    )
    _play_manual_round(
        service,
        division_id,
        2,
        [(alice, bob, bob, 330, 410), (cara, dan, dan, 340, 380)],
        byes=(eve,),
    )
    _play_manual_round(
        service,
        division_id,
        3,
        [(alice, cara, alice, 450, 300), (bob, dan, bob, 420, 310)],
        byes=(eve,),
    )
    service.create_round(division_id, context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        5,
        (
            Board(1, (alice, eve), first_player_id=eve),
            Board(2, (bob, cara), first_player_id=bob),
        ),
        (StandaloneOutcome(dan, StandaloneOutcomeKind.BYE, 100),),
        context=HUMAN,
    )
    tournament_before = service.get_tournament()
    expected_standings = calculate_standings(tournament_before, division_id, through_round=2)

    paired = service.pair_round(
        division_id,
        4,
        strategy=QUEEN_OF_THE_HILL_STRATEGY,
        options=QueenOfTheHillOptions(),
        seed=77,
        as_of_round=2,
        context=HUMAN,
    )
    payload = _snapshot_payload(paired, 4)
    assert payload["as_of_round"] == 2
    by_number = _history_by_display_number(payload)
    for row in expected_standings.rows:
        history = by_number[row.display_number]
        assert history["rank"] == row.rank
        assert history["points_half_units"] == row.points_half_units
        assert history["spread"] == row.spread
        assert history["games"] == row.games_played
        assert history["wins"] == row.wins
        assert history["draws"] == row.draws
        assert history["losses"] == row.losses
        assert history["byes"] == row.byes
        assert history["forfeits"] == row.forfeits

    # Repeat meetings are preserved as a multiset; round 3 results are ignored.
    assert by_number[1]["previous_opponents"] == [str(bob), str(bob)]
    assert by_number[2]["previous_opponents"] == [str(alice), str(alice)]
    assert by_number[1]["last_round_opponent"] == str(bob)
    assert by_number[2]["last_round_opponent"] == str(alice)
    assert by_number[1]["first_player_count"] == 1
    assert by_number[1]["second_player_count"] == 1
    assert by_number[5]["previous_opponents"] == []
    assert by_number[5]["last_round_opponent"] is None
    assert by_number[5]["byes"] == 2
    assert by_number[5]["points_half_units"] == 4

    details = service.audit_history()[-1].details_dict()
    assert details["as_of_round"] == 2
    assert details["strategy_identifier"] == "queen_of_the_hill"
    assert details["seed"] == 77
    trace_events = json.loads(cast(str, details["trace"]))
    assert isinstance(trace_events, list) and trace_events


def test_explicit_as_of_zero_on_later_round_ignores_started_results() -> None:
    service, _ = _new_service()
    _, division_id, players = _started_tournament(
        service,
        [("Alice", 1800), ("Bob", 1700), ("Cara", 1600), ("Dan", 1500)],
        planned_rounds=2,
    )
    alice, bob, cara, dan = players
    _play_manual_round(
        service,
        division_id,
        1,
        [(alice, bob, alice, 420, 300), (cara, dan, cara, 380, 350)],
    )
    service.create_round(division_id, context=HUMAN)
    paired = service.pair_round(
        division_id,
        2,
        strategy=KING_OF_THE_HILL_STRATEGY,
        options=KingOfTheHillOptions(),
        seed=5,
        as_of_round=0,
        context=HUMAN,
    )
    payload = _snapshot_payload(paired, 2)
    assert payload["as_of_round"] == 0
    by_number = _history_by_display_number(payload)
    for number in range(1, 5):
        assert by_number[number]["points_half_units"] == 0
        assert by_number[number]["games"] == 0
        assert by_number[number]["previous_opponents"] == []
        assert by_number[number]["first_player_count"] == 0
        assert by_number[number]["second_player_count"] == 0
        assert by_number[number]["last_round_opponent"] is None
    assert [by_number[number]["rank"] for number in range(1, 5)] == [1, 2, 3, 4]


@pytest.mark.parametrize(
    ("strategy", "options", "strategy_identifier", "options_kind"),
    [
        (
            KING_OF_THE_HILL_STRATEGY,
            KingOfTheHillOptions(),
            "king_of_the_hill",
            "king_of_the_hill",
        ),
        (
            QUEEN_OF_THE_HILL_STRATEGY,
            QueenOfTheHillOptions(),
            "queen_of_the_hill",
            "queen_of_the_hill",
        ),
        (
            SWISS_STRATEGY,
            SwissOptions(allowed_repeats=1),
            "swiss",
            "swiss",
        ),
        (
            QUARTILE_STRATEGY,
            QuartileOptions(),
            "quartile",
            "quartile",
        ),
    ],
)
def test_each_ranking_strategy_pairs_through_application_with_provenance_and_audit_trace(
    strategy: StrategyRef,
    options: PairingOptions,
    strategy_identifier: str,
    options_kind: str,
) -> None:
    service, _ = _new_service()
    _, division_id, _ = _started_tournament(
        service,
        [(f"Player {number}", 2000 - number * 50) for number in range(1, 9)],
        planned_rounds=2,
        default_bye_spread=75,
    )
    service.create_round(division_id, context=HUMAN)
    previous = service.get_tournament()

    paired = service.pair_round(
        division_id,
        1,
        strategy=strategy,
        options=options,
        seed=42,
        context=HUMAN,
    )
    assert paired.state_version == previous.state_version + 1
    round_ = _round(paired)
    assert round_.pairing_provenance is not None
    assert round_.pairing_provenance.strategy_identifier == strategy_identifier
    assert round_.pairing_provenance.strategy_version == "1"
    assert round_.pairing_provenance.seed == 42
    payload = _snapshot_payload(paired)
    assert payload["as_of_round"] == 0
    assert payload["options"]["kind"] == options_kind
    assert len(round_.boards) == 4
    assert round_.standalone_outcomes == ()
    assert round_.entry_player_ids == {player.id for player in paired.divisions[0].players}

    entry = service.audit_history()[-1]
    assert entry.operation == "round.pair"
    details = entry.details_dict()
    assert details["strategy_identifier"] == strategy_identifier
    assert details["strategy_version"] == "1"
    assert details["ruleset_identifier"] == "wespa"
    assert details["ruleset_version"] == "0.1"
    assert details["seed"] == 42
    assert details["as_of_round"] == 0
    assert details["division_id"] == str(division_id)
    assert details["round_number"] == 1
    assert (
        details["input_snapshot_sha256"]
        == hashlib.sha256(round_.pairing_provenance.input_snapshot.encode("utf-8")).hexdigest()
    )
    trace_text = cast(str, details["trace"])
    trace_events = json.loads(trace_text)
    assert isinstance(trace_events, list) and trace_events
    assert all(isinstance(event, dict) and "kind" in event for event in trace_events)

    replaced = service.pair_round(
        division_id,
        1,
        strategy=strategy,
        options=options,
        seed=42,
        context=HUMAN,
    )
    replaced_round = _round(replaced)
    assert replaced_round.boards == round_.boards
    assert replaced_round.standalone_outcomes == round_.standalone_outcomes
    assert replaced_round.pairing_provenance == round_.pairing_provenance
    assert replaced.state_version == paired.state_version + 1
    assert service.audit_history()[-1].details_dict()["trace"] == trace_text


def test_invalid_as_of_round_and_draft_reference_fail_atomically() -> None:
    service, _ = _new_service()
    _, division_id, _ = _started_tournament(
        service,
        [("Alice", 1800), ("Bob", 1700), ("Cara", 1600), ("Dan", 1500)],
        planned_rounds=3,
    )
    service.create_round(division_id, context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    service.create_round(division_id, context=HUMAN)
    snapshot = service.get_tournament()
    history = service.audit_history()

    invalid_values: tuple[object, ...] = (-1, 2, True, 3)
    for value in invalid_values:
        with pytest.raises(PairingError) as error:
            service.pair_round(
                division_id,
                2,
                strategy=KING_OF_THE_HILL_STRATEGY,
                options=KingOfTheHillOptions(),
                seed=1,
                as_of_round=cast(int, value),
                context=HUMAN,
            )
        assert any(
            item.code is DiagnosticCode.INVALID_AS_OF_ROUND for item in error.value.diagnostics
        )
        assert service.get_tournament() == snapshot
        assert service.audit_history() == history

    with pytest.raises(PairingError) as draft_as_of:
        service.pair_round(
            division_id,
            2,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(),
            seed=1,
            as_of_round=1,
            context=HUMAN,
        )
    assert draft_as_of.value.diagnostics[0].code is DiagnosticCode.INVALID_AS_OF_ROUND
    assert draft_as_of.value.diagnostics[0].context["reason"] == "round_not_started"
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history

    # Manual explicit as-of is validated too; omitted legacy behavior is unchanged.
    with pytest.raises(PairingError) as manual_invalid:
        service.pair_round(
            division_id,
            2,
            strategy=StrategyRef("manual", "1"),
            options=__import__("dornkirk.application", fromlist=["ManualOptions"]).ManualOptions(),
            seed=None,
            as_of_round=1,
            context=HUMAN,
        )
    assert manual_invalid.value.diagnostics[0].code is DiagnosticCode.INVALID_AS_OF_ROUND


def test_invalid_options_seed_strategy_and_quartile_minimum_fail_atomically() -> None:
    service, _ = _new_service()
    _, division_id, _ = _started_tournament(
        service,
        [("Alice", 1800), ("Bob", 1700), ("Cara", 1600), ("Dan", 1500)],
        planned_rounds=1,
    )
    service.create_round(division_id, context=HUMAN)
    snapshot = service.get_tournament()
    history = service.audit_history()

    cases: tuple[tuple[StrategyRef, object, int | None, DiagnosticCode], ...] = (
        (
            SWISS_STRATEGY,
            SwissOptions(allowed_repeats=-1),
            5,
            DiagnosticCode.INVALID_STRATEGY_OPTIONS,
        ),
        (
            SWISS_STRATEGY,
            SwissOptions(allowed_repeats=cast(int, True)),
            5,
            DiagnosticCode.INVALID_STRATEGY_OPTIONS,
        ),
        (
            QUARTILE_STRATEGY,
            QuartileOptions(block_start_round=0),
            5,
            DiagnosticCode.INVALID_STRATEGY_OPTIONS,
        ),
        (
            QUARTILE_STRATEGY,
            QuartileOptions(block_start_round=cast(int, True)),
            5,
            DiagnosticCode.INVALID_STRATEGY_OPTIONS,
        ),
        (
            KING_OF_THE_HILL_STRATEGY,
            SwissOptions(),
            5,
            DiagnosticCode.INVALID_STRATEGY_OPTIONS,
        ),
        (
            KING_OF_THE_HILL_STRATEGY,
            KingOfTheHillOptions(),
            None,
            DiagnosticCode.SEED_REQUIRED,
        ),
        (
            KING_OF_THE_HILL_STRATEGY,
            KingOfTheHillOptions(),
            cast(int, True),
            DiagnosticCode.INVALID_SEED,
        ),
        (
            QUARTILE_STRATEGY,
            QuartileOptions(),
            5,
            DiagnosticCode.NO_LEGAL_DRAW,
        ),
    )
    for strategy, options, seed, expected_code in cases:
        with pytest.raises(PairingError) as error:
            service.pair_round(
                division_id,
                1,
                strategy=strategy,
                options=cast(PairingOptions, options),
                seed=seed,
                context=HUMAN,
            )
        assert error.value.diagnostics
        assert error.value.diagnostics[0].code is expected_code
        assert service.get_tournament() == snapshot
        assert service.audit_history() == history

    with pytest.raises(PairingError) as unsupported_options:
        service.pair_round(
            division_id,
            1,
            strategy=KING_OF_THE_HILL_STRATEGY,
            options=cast(PairingOptions, object()),
            seed=5,
            context=HUMAN,
        )
    assert unsupported_options.value.diagnostics[0].code is DiagnosticCode.INVALID_STRATEGY_OPTIONS
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history


def test_manual_bye_reassignment_through_draft_operations_clears_provenance() -> None:
    service, _ = _new_service()
    _, division_id, players = _started_tournament(
        service,
        [("Alice", 1800), ("Bob", 1700), ("Cara", 1600)],
        planned_rounds=1,
        default_bye_spread=75,
    )
    alice, bob, cara = players
    service.create_round(division_id, context=HUMAN)
    paired = service.pair_round(
        division_id,
        1,
        strategy=KING_OF_THE_HILL_STRATEGY,
        options=KingOfTheHillOptions(),
        seed=3,
        context=HUMAN,
    )
    round_ = _round(paired)
    assert round_.pairing_provenance is not None
    assert len(round_.boards) == 1
    assert round_.boards[0].players == (alice, bob)
    assert round_.boards[0].first_player_id in (alice, bob)
    assert round_.standalone_outcomes == (StandaloneOutcome(cara, StandaloneOutcomeKind.BYE, 75),)

    removed = service.remove_draft_standalone_outcome(division_id, 1, cara, context=HUMAN)
    assert _round(removed).pairing_provenance is None
    reassigned = service.set_draft_board_players(
        division_id,
        1,
        1,
        alice,
        cara,
        context=HUMAN,
    )
    assert _round(reassigned).pairing_provenance is None
    added = service.add_draft_standalone_outcome(
        division_id,
        1,
        bob,
        StandaloneOutcomeKind.BYE,
        context=HUMAN,
    )
    final_round = _round(added)
    assert final_round.pairing_provenance is None
    assert final_round.boards == (Board(1, (alice, cara)),)
    assert final_round.standalone_outcomes == (
        StandaloneOutcome(bob, StandaloneOutcomeKind.BYE, 75),
    )
    started = service.start_round(division_id, 1, context=HUMAN)
    assert _round(started).participants is not None
    assert _round(started).pairing_provenance is None


def test_persisted_copy_reopen_preserves_as_of_provenance_and_audit_trace(tmp_path: Path) -> None:
    source_path = tmp_path / "pairing.db"
    copy_path = tmp_path / "pairing-copy.db"
    with SqliteTournamentRepository.create_file(source_path) as repository:
        service = TournamentService(
            repository,
            clock=FixedClock(),
            id_generator=SequentialIdGenerator(),
        )
        _, division_id, _ = _started_tournament(
            service,
            [("Alice", 1800), ("Bob", 1700), ("Cara", 1600), ("Dan", 1500), ("Eve", 1400)],
            planned_rounds=3,
            default_bye_spread=80,
        )
        service.create_round(division_id, context=HUMAN)
        service.pair_round(
            division_id,
            1,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=1),
            seed=12,
            context=HUMAN,
        )
        service.start_round(division_id, 1, context=HUMAN)
        round_one = service.get_round(division_id, 1)
        for board in round_one.boards:
            service.record_game_result(
                division_id,
                1,
                board.number,
                410,
                350,
                context=HUMAN,
            )
        service.create_round(division_id, context=HUMAN)
        paired_two = service.pair_round(
            division_id,
            2,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(allowed_repeats=1),
            seed=23,
            context=HUMAN,
        )
        payload = _snapshot_payload(paired_two, 2)
        assert payload["as_of_round"] == 1
        by_number = _history_by_display_number(payload)
        assert sum(by_number[number]["games"] for number in range(1, 6)) == 4
        assert _round(paired_two, 2).pairing_provenance is not None
        assert _round(paired_two, 1).pairing_provenance is not None
        final_state = service.get_tournament()
        final_history = service.audit_history()
        trace_detail = cast(
            str,
            next(
                entry.details_dict()["trace"]
                for entry in reversed(final_history)
                if entry.operation == "round.pair"
            ),
        )
        assert json.loads(trace_detail)

    shutil.copy2(source_path, copy_path)
    with SqliteTournamentRepository.open(copy_path) as reopened:
        reopened_service = TournamentService(reopened)
        assert reopened_service.get_tournament() == final_state
        assert reopened_service.audit_history() == final_history
        reopened_round_two = reopened_service.get_round(division_id, 2)
        assert reopened_round_two.pairing_provenance is not None
        assert json.loads(reopened_round_two.pairing_provenance.input_snapshot)["as_of_round"] == 1
        reopened_trace = cast(
            str,
            next(
                entry.details_dict()["trace"]
                for entry in reversed(reopened_service.audit_history())
                if entry.operation == "round.pair"
            ),
        )
        assert reopened_trace == trace_detail
