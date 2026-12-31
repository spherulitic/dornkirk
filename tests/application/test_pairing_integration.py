"""Application integration tests for the uniform draft pairing operation."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

import pytest

from dornkirk.application import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    Actor,
    ChangeSource,
    DiagnosticCode,
    InMemoryTournamentRepository,
    ManualBoard,
    ManualOptions,
    PairingError,
    RequestContext,
    RoundRobinOptions,
    SeededRandomOptions,
    StrategyRef,
    TournamentService,
)
from dornkirk.domain import (
    Board,
    DivisionId,
    DivisionNotFoundError,
    PlayerId,
    PlayerStatus,
    Round,
    RoundNotFoundError,
    RoundStateError,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentId,
    TournamentNotInProgressError,
    TournamentStatus,
)
from dornkirk.pairing import PairingResult, ResultBoard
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


def _new_service() -> TournamentService:
    repository = InMemoryTournamentRepository()
    return TournamentService(
        repository,
        clock=FixedClock(),
        id_generator=SequentialIdGenerator(),
    )


def _started_tournament(
    service: TournamentService,
    *,
    players: int = 4,
    planned_rounds: int = 2,
    default_bye_spread: int = 100,
    default_forfeit_spread: int = -100,
) -> tuple[Tournament, DivisionId, tuple[PlayerId, ...]]:
    tournament = service.create_tournament(
        name="Pairing Open",
        ruleset=RULESET,
        planned_rounds=planned_rounds,
        default_bye_spread=default_bye_spread,
        default_forfeit_spread=default_forfeit_spread,
        context=HUMAN,
    )
    tournament = service.add_division("Open", context=HUMAN)
    division_id = tournament.divisions[0].id
    for number in range(1, players + 1):
        tournament = service.add_player(
            division_id,
            confirmed_player(f"Player {number}"),
            context=HUMAN,
        )
    tournament = service.start_tournament(context=HUMAN)
    return tournament, division_id, tuple(player.id for player in tournament.divisions[0].players)


def _round(tournament: Tournament, number: int = 1) -> Round:
    return tournament.divisions[0].rounds[number - 1]


def _assert_unchanged(
    service: TournamentService,
    snapshot: Tournament,
    history: tuple[object, ...],
) -> None:
    assert service.get_tournament() == snapshot
    assert service.audit_history() == history


def _snapshot_payload(round_: Round) -> dict[str, object]:
    assert round_.pairing_provenance is not None
    payload = json.loads(round_.pairing_provenance.input_snapshot)
    assert isinstance(payload, dict)
    return payload


def test_request_projection_uses_standings_started_history_and_excludes_drafts() -> None:
    service = _new_service()
    _, division_id, players = _started_tournament(
        service,
        players=5,
        planned_rounds=3,
        default_bye_spread=75,
        default_forfeit_spread=-50,
    )
    p1, p2, p3, p4, p5 = players

    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        1,
        (
            Board(1, (p1, p2), first_player_id=p1),
            Board(2, (p3, p4), first_player_id=p3),
        ),
        (StandaloneOutcome(p5, StandaloneOutcomeKind.BYE, 75),),
        context=HUMAN,
    )
    service.start_round(division_id, 1, context=HUMAN)
    service.record_no_show(division_id, 1, 1, p2, context=HUMAN)
    service.record_game_result(division_id, 1, 2, 410, 350, context=HUMAN)

    # Prior draft plans in other rounds and in the target round must be ignored.
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        2,
        (
            Board(1, (p4, p5), first_player_id=p4),
            Board(2, (p1, p3), first_player_id=p1),
        ),
        (StandaloneOutcome(p2, StandaloneOutcomeKind.BYE, 75),),
        context=HUMAN,
    )
    service.create_round(division_id, context=HUMAN)
    service.set_draft_round(
        division_id,
        3,
        (
            Board(1, (p2, p5), first_player_id=p2),
            Board(2, (p1, p4), first_player_id=p4),
        ),
        (StandaloneOutcome(p3, StandaloneOutcomeKind.BYE, 75),),
        context=HUMAN,
    )

    manual_options = ManualOptions(
        boards=(
            ManualBoard((p1, p2), p2),
            ManualBoard((p3, p4), p3),
        ),
        byes=(p5,),
    )
    pair3 = service.pair_round(
        division_id,
        3,
        strategy=MANUAL_STRATEGY,
        options=manual_options,
        context=HUMAN,
    )
    pair2 = service.pair_round(
        division_id,
        2,
        strategy=MANUAL_STRATEGY,
        options=manual_options,
        context=HUMAN,
    )

    payload3 = _snapshot_payload(_round(pair3, 3))
    payload2 = _snapshot_payload(_round(pair2, 2))
    assert payload3["ruleset"] == {"identifier": "wespa", "version": "0.1"}
    assert payload3["division_id"] == str(division_id)
    assert payload3["round_number"] == 3
    assert payload3["strategy"] == {"identifier": "manual", "version": "1"}
    assert payload3["seed"] is None
    assert payload2["round_number"] == 2
    assert payload3["players"] == payload2["players"]

    assert isinstance(payload3["players"], list)
    by_number = {entry["display_number"]: entry for entry in payload3["players"]}
    assert set(by_number) == {1, 2, 3, 4, 5}
    for number, player in enumerate(players, start=1):
        assert by_number[number]["player_id"] == str(player)
        assert by_number[number]["eligible"] is True

    history = {number: by_number[number]["history"] for number in range(1, 6)}
    assert history[1] == {
        "rank": 1,
        "points_half_units": 2,
        "spread": 75,
        "games": 0,
        "wins": 0,
        "draws": 0,
        "losses": 0,
        "byes": 1,
        "forfeits": 0,
        "previous_opponents": [str(p2)],
        "first_player_count": 1,
        "second_player_count": 0,
        "last_round_opponent": None,
    }
    assert history[2] == {
        "rank": 4,
        "points_half_units": 0,
        "spread": -50,
        "games": 0,
        "wins": 0,
        "draws": 0,
        "losses": 0,
        "byes": 0,
        "forfeits": 1,
        "previous_opponents": [str(p1)],
        "first_player_count": 0,
        "second_player_count": 1,
        "last_round_opponent": None,
    }
    assert history[3]["rank"] == 3
    assert history[3]["points_half_units"] == 2
    assert history[3]["spread"] == 60
    assert history[3]["games"] == 1
    assert history[3]["wins"] == 1
    assert history[3]["previous_opponents"] == [str(p4)]
    assert history[3]["first_player_count"] == 1
    assert history[3]["second_player_count"] == 0
    assert history[4]["rank"] == 5
    assert history[4]["spread"] == -60
    assert history[4]["losses"] == 1
    assert history[4]["previous_opponents"] == [str(p3)]
    assert history[4]["first_player_count"] == 0
    assert history[4]["second_player_count"] == 1
    assert history[5]["rank"] == 1
    assert history[5]["points_half_units"] == 2
    assert history[5]["spread"] == 75
    assert history[5]["byes"] == 1
    assert history[5]["previous_opponents"] == []

    # Draft round 2's planned rematches/orientations never leaked into history.
    assert history[1]["previous_opponents"] == [str(p2)]
    assert history[4]["previous_opponents"] == [str(p3)]
    assert history[5]["previous_opponents"] == []


def test_withdrawn_player_is_ineligible_and_not_added_to_the_draft() -> None:
    service = _new_service()
    _, division_id, players = _started_tournament(service, players=5, planned_rounds=1)
    p1, p2, p3, p4, p5 = players
    service.withdraw_player(p5, context=HUMAN)
    service.create_round(division_id, context=HUMAN)

    updated = service.pair_round(
        division_id,
        1,
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(
            boards=(
                ManualBoard((p1, p2), p1),
                ManualBoard((p3, p4), p3),
            )
        ),
        context=HUMAN,
    )
    round_ = _round(updated)
    assert [board.players for board in round_.boards] == [(p1, p2), (p3, p4)]
    assert round_.standalone_outcomes == ()
    assert p5 not in round_.entry_player_ids

    payload = _snapshot_payload(round_)
    assert isinstance(payload["players"], list)
    by_number = {entry["display_number"]: entry for entry in payload["players"]}
    assert by_number[5]["eligible"] is False
    assert by_number[5]["player_id"] == str(p5)
    assert all(by_number[number]["eligible"] is True for number in (1, 2, 3, 4))


def test_manual_pairing_persists_plan_provenance_and_audit_details() -> None:
    service = _new_service()
    _, division_id, players = _started_tournament(
        service,
        players=5,
        planned_rounds=1,
        default_bye_spread=60,
    )
    p1, p2, p3, p4, p5 = players
    service.create_round(division_id, context=HUMAN)
    prior = service.get_tournament()

    updated = service.pair_round(
        division_id,
        1,
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(
            boards=(
                ManualBoard((p4, p1), p1),
                ManualBoard((p2, p3), p3),
            ),
            byes=(p5,),
        ),
        context=HUMAN,
    )

    assert updated.state_version == prior.state_version + 1
    round_ = _round(updated)
    assert round_.boards == (
        Board(1, (p4, p1), first_player_id=p1),
        Board(2, (p2, p3), first_player_id=p3),
    )
    assert round_.standalone_outcomes == (StandaloneOutcome(p5, StandaloneOutcomeKind.BYE, 60),)
    provenance = round_.pairing_provenance
    assert provenance is not None
    assert provenance.ruleset == RULESET
    assert provenance.strategy_identifier == "manual"
    assert provenance.strategy_version == "1"
    assert provenance.seed is None
    payload = _snapshot_payload(round_)
    options = payload["options"]
    assert isinstance(options, dict)
    assert options["kind"] == "manual"
    assert options["boards"] == [
        {"first_player_id": str(p1), "players": [str(p4), str(p1)]},
        {"first_player_id": str(p3), "players": [str(p2), str(p3)]},
    ]
    assert options["byes"] == [str(p5)]

    history = service.audit_history()
    assert len(history) == updated.state_version
    entry = history[-1]
    assert entry.version == updated.state_version
    assert entry.operation == "round.pair"
    assert entry.timestamp == NOW
    details = entry.details_dict()
    assert details["strategy_identifier"] == "manual"
    assert details["strategy_version"] == "1"
    assert details["ruleset_identifier"] == "wespa"
    assert details["ruleset_version"] == "0.1"
    assert details["seed"] is None
    assert (
        details["input_snapshot_sha256"]
        == hashlib.sha256(provenance.input_snapshot.encode("utf-8")).hexdigest()
    )
    assert "input_snapshot" not in details
    assert details["division_id"] == str(division_id)
    assert details["round_number"] == 1


def test_seeded_random_requires_seed_and_is_deterministic_on_replacement() -> None:
    service = _new_service()
    _, division_id, players = _started_tournament(
        service,
        players=5,
        planned_rounds=1,
        default_bye_spread=80,
    )
    p1, p2, p3, p4, p5 = players
    service.create_round(division_id, context=HUMAN)
    snapshot = service.get_tournament()
    history = service.audit_history()

    with pytest.raises(PairingError) as missing_seed:
        service.pair_round(
            division_id,
            1,
            strategy=SEEDED_RANDOM_STRATEGY,
            options=SeededRandomOptions(),
            context=HUMAN,
        )
    assert {item.code for item in missing_seed.value.diagnostics} == {DiagnosticCode.SEED_REQUIRED}
    assert missing_seed.value.diagnostics[0].context == {
        "strategy": "seeded_random",
        "version": "1",
    }
    _assert_unchanged(service, snapshot, history)

    first = service.pair_round(
        division_id,
        1,
        strategy=SEEDED_RANDOM_STRATEGY,
        options=SeededRandomOptions(),
        seed=2026,
        context=HUMAN,
    )
    first_round = _round(first)
    assert first_round.boards == (
        Board(1, (p5, p3), first_player_id=p3),
        Board(2, (p2, p4), first_player_id=p2),
    )
    assert first_round.standalone_outcomes == (
        StandaloneOutcome(p1, StandaloneOutcomeKind.BYE, 80),
    )
    first_provenance = first_round.pairing_provenance
    assert first_provenance is not None
    assert first_provenance.strategy_identifier == "seeded_random"
    assert first_provenance.strategy_version == "1"
    assert first_provenance.seed == 2026
    assert _snapshot_payload(first_round)["seed"] == 2026

    second = service.pair_round(
        division_id,
        1,
        strategy=SEEDED_RANDOM_STRATEGY,
        options=SeededRandomOptions(),
        seed=2026,
        context=HUMAN,
    )
    second_round = _round(second)
    assert second_round.boards == first_round.boards
    assert second_round.standalone_outcomes == first_round.standalone_outcomes
    assert second_round.pairing_provenance == first_provenance
    assert second.state_version == first.state_version + 1
    assert service.audit_history()[-1].operation == "round.pair"
    assert first_provenance.seed is not None
    assert p1 not in {player for board in second_round.boards for player in board.players}


def test_round_robin_handles_odd_field_bye_and_unsupported_round_fails_atomically() -> None:
    service = _new_service()
    _, division_id, _ = _started_tournament(
        service,
        players=5,
        planned_rounds=5,
        default_bye_spread=65,
    )
    service.create_round(division_id, context=HUMAN)

    paired = service.pair_round(
        division_id,
        1,
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
        context=HUMAN,
    )
    round_ = _round(paired)
    assert len(round_.boards) == 2
    assert len(round_.standalone_outcomes) == 1
    bye = round_.standalone_outcomes[0]
    assert bye.kind is StandaloneOutcomeKind.BYE
    assert bye.spread == 65
    assert round_.entry_player_ids == frozenset(player.id for player in paired.divisions[0].players)
    provenance = round_.pairing_provenance
    assert provenance is not None
    assert provenance.strategy_identifier == "round_robin"
    assert provenance.strategy_version == "1"
    assert provenance.seed is None

    tight_service = _new_service()
    _, tight_division, _ = _started_tournament(tight_service, players=2, planned_rounds=2)
    tight_service.create_round(tight_division, context=HUMAN)
    tight_service.create_round(tight_division, context=HUMAN)
    snapshot = tight_service.get_tournament()
    history = tight_service.audit_history()
    with pytest.raises(PairingError) as unsupported:
        tight_service.pair_round(
            tight_division,
            2,
            strategy=ROUND_ROBIN_STRATEGY,
            options=RoundRobinOptions(),
            context=HUMAN,
        )
    diagnostic = unsupported.value.diagnostics[0]
    assert diagnostic.code is DiagnosticCode.UNSUPPORTED_ROUND_NUMBER
    assert diagnostic.context["round_number"] == 2
    assert diagnostic.context["max_supported_rounds"] == 1
    assert diagnostic.context["eligible_player_count"] == 2
    assert diagnostic.context["strategy"] == "round_robin"
    _assert_unchanged(tight_service, snapshot, history)


def test_manual_failures_raise_typed_diagnostics_and_preserve_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _new_service()
    _, division_id, players = _started_tournament(service, players=4, planned_rounds=1)
    p1, p2, p3, p4 = players
    service.create_round(division_id, context=HUMAN)
    service.pair_round(
        division_id,
        1,
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(
            boards=(
                ManualBoard((p1, p2), p1),
                ManualBoard((p3, p4), p3),
            )
        ),
        context=HUMAN,
    )
    snapshot = service.get_tournament()
    history = service.audit_history()
    assert _round(snapshot).pairing_provenance is not None
    unknown_player = PlayerId(UUID(int=999))

    cases: tuple[tuple[ManualOptions, DiagnosticCode], ...] = (
        (
            ManualOptions(boards=(ManualBoard((p1, p2), p1),)),
            DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED,
        ),
        (
            ManualOptions(
                boards=(
                    ManualBoard((p1, p2), p1),
                    ManualBoard((p3, unknown_player), p3),
                )
            ),
            DiagnosticCode.UNKNOWN_PLAYER,
        ),
        (
            ManualOptions(
                boards=(
                    ManualBoard((p1, p2), p1),
                    ManualBoard((p1, p3), p1),
                )
            ),
            DiagnosticCode.DUPLICATE_RESULT_PLAYER,
        ),
        (
            ManualOptions(
                boards=(
                    ManualBoard((p1, p1), p1),
                    ManualBoard((p2, p3), p2),
                )
            ),
            DiagnosticCode.SELF_PAIRING,
        ),
        (
            ManualOptions(
                boards=(
                    ManualBoard((p1, p2), p3),
                    ManualBoard((p3, p4), p3),
                )
            ),
            DiagnosticCode.INVALID_FIRST_PLAYER,
        ),
        (
            ManualOptions(
                boards=(ManualBoard((p1, p2), p1),),
                byes=(p3,),
            ),
            DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED,
        ),
    )
    for options, expected_code in cases:
        with pytest.raises(PairingError) as failure:
            service.pair_round(
                division_id,
                1,
                strategy=MANUAL_STRATEGY,
                options=options,
                context=HUMAN,
            )
        assert failure.value.diagnostics
        assert any(
            item.code is expected_code and item.message and item.context
            for item in failure.value.diagnostics
        )
        _assert_unchanged(service, snapshot, history)

    with pytest.raises(PairingError) as unsupported_strategy:
        service.pair_round(
            division_id,
            1,
            strategy=StrategyRef("unknown", "1"),
            options=RoundRobinOptions(),
            context=HUMAN,
        )
    assert unsupported_strategy.value.diagnostics[0].code is DiagnosticCode.UNSUPPORTED_STRATEGY
    assert unsupported_strategy.value.diagnostics[0].context["supported_strategies"] == (
        "king_of_the_hill",
        "manual",
        "quartile",
        "queen_of_the_hill",
        "round_robin",
        "seeded_random",
        "swiss",
    )
    _assert_unchanged(service, snapshot, history)

    with pytest.raises(PairingError) as wrong_options:
        service.pair_round(
            division_id,
            1,
            strategy=MANUAL_STRATEGY,
            options=SeededRandomOptions(),
            context=HUMAN,
        )
    assert wrong_options.value.diagnostics[0].code is DiagnosticCode.INVALID_STRATEGY_OPTIONS
    assert wrong_options.value.diagnostics[0].context["expected_options"] == "ManualOptions"
    assert wrong_options.value.diagnostics[0].context["actual_options"] == "SeededRandomOptions"
    _assert_unchanged(service, snapshot, history)

    with pytest.raises(PairingError) as invalid_seed:
        service.pair_round(
            division_id,
            1,
            strategy=SEEDED_RANDOM_STRATEGY,
            options=SeededRandomOptions(),
            seed=True,
            context=HUMAN,
        )
    assert {item.code for item in invalid_seed.value.diagnostics} == {DiagnosticCode.INVALID_SEED}
    _assert_unchanged(service, snapshot, history)

    def invalid_result(_request: object) -> PairingResult:
        return PairingResult(
            boards=(ResultBoard(1, (str(p1), str(p2)), str(p1)),),
            byes=(),
            unpaired_players=(),
        )

    with monkeypatch.context() as patch:
        patch.setattr("dornkirk.pairing.pair", invalid_result)
        with pytest.raises(PairingError) as bad_result:
            service.pair_round(
                division_id,
                1,
                strategy=MANUAL_STRATEGY,
                options=ManualOptions(
                    boards=(
                        ManualBoard((p1, p2), p1),
                        ManualBoard((p3, p4), p3),
                    )
                ),
                context=HUMAN,
            )
    assert {item.code for item in bad_result.value.diagnostics} >= {
        DiagnosticCode.ELIGIBLE_PLAYER_UNPAIRED,
        DiagnosticCode.UNPAIRED_PLAYERS_MISMATCH,
    }
    _assert_unchanged(service, snapshot, history)


def test_manual_ineligible_player_failure_preserves_existing_provenance() -> None:
    service = _new_service()
    _, division_id, players = _started_tournament(service, players=4, planned_rounds=1)
    p1, p2, p3, p4 = players
    service.create_round(division_id, context=HUMAN)
    service.pair_round(
        division_id,
        1,
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(
            boards=(
                ManualBoard((p1, p2), p1),
                ManualBoard((p3, p4), p3),
            )
        ),
        context=HUMAN,
    )
    withdrawn = service.withdraw_player(p4, context=HUMAN)
    assert withdrawn.divisions[0].players[3].status is PlayerStatus.WITHDRAWN
    assert _round(withdrawn).pairing_provenance is not None
    snapshot = service.get_tournament()
    history = service.audit_history()

    with pytest.raises(PairingError) as failure:
        service.pair_round(
            division_id,
            1,
            strategy=MANUAL_STRATEGY,
            options=ManualOptions(
                boards=(ManualBoard((p1, p4), p1),),
                byes=(p2,),
            ),
            context=HUMAN,
        )
    ineligible = next(
        item
        for item in failure.value.diagnostics
        if item.code is DiagnosticCode.INELIGIBLE_PLAYER_PAIRED
    )
    assert ineligible.context["player_id"] == str(p4)
    assert ineligible.context["role"] == "board"
    _assert_unchanged(service, snapshot, history)


def test_pairing_refusals_by_lifecycle_division_round_and_non_draft() -> None:
    service = _new_service()
    setup = service.create_tournament(
        name="Pairing Refusals",
        ruleset=RULESET,
        planned_rounds=1,
        context=HUMAN,
    )
    setup = service.add_division("Open", context=HUMAN)
    division_id = setup.divisions[0].id
    for number in range(1, 5):
        setup = service.add_player(
            division_id,
            confirmed_player(f"Player {number}"),
            context=HUMAN,
        )
    players = tuple(player.id for player in setup.divisions[0].players)
    p1, p2, p3, p4 = players
    valid_options = ManualOptions(
        boards=(
            ManualBoard((p1, p2), p1),
            ManualBoard((p3, p4), p3),
        )
    )

    setup_snapshot = service.get_tournament()
    setup_history = service.audit_history()
    with pytest.raises(TournamentNotInProgressError):
        service.pair_round(
            division_id,
            1,
            strategy=MANUAL_STRATEGY,
            options=valid_options,
            context=HUMAN,
        )
    _assert_unchanged(service, setup_snapshot, setup_history)

    started = service.start_tournament(context=HUMAN)
    started_history = service.audit_history()
    with pytest.raises(RoundNotFoundError):
        service.pair_round(
            division_id,
            1,
            strategy=MANUAL_STRATEGY,
            options=valid_options,
            context=HUMAN,
        )
    _assert_unchanged(service, started, started_history)
    assert service.get_tournament().divisions[0].rounds == ()

    service.create_round(division_id, context=HUMAN)
    before_bad_division = service.get_tournament()
    before_bad_division_history = service.audit_history()
    with pytest.raises(DivisionNotFoundError):
        service.pair_round(
            DivisionId(UUID(int=999999)),
            1,
            strategy=MANUAL_STRATEGY,
            options=valid_options,
            context=HUMAN,
        )
    _assert_unchanged(service, before_bad_division, before_bad_division_history)

    paired = service.pair_round(
        division_id,
        1,
        strategy=MANUAL_STRATEGY,
        options=valid_options,
        context=HUMAN,
    )
    provenance = _round(paired).pairing_provenance
    assert provenance is not None
    started_round = service.start_round(division_id, 1, context=HUMAN)
    assert _round(started_round).pairing_provenance == provenance
    in_progress_snapshot = service.get_tournament()
    in_progress_history = service.audit_history()
    with pytest.raises(RoundStateError):
        service.pair_round(
            division_id,
            1,
            strategy=MANUAL_STRATEGY,
            options=valid_options,
            context=HUMAN,
        )
    _assert_unchanged(service, in_progress_snapshot, in_progress_history)

    completed_round = service.record_game_result(division_id, 1, 1, 400, 350, context=HUMAN)
    completed_round = service.record_game_result(division_id, 1, 2, 360, 320, context=HUMAN)
    assert _round(completed_round).pairing_provenance == provenance
    completed_snapshot = service.get_tournament()
    completed_history = service.audit_history()
    with pytest.raises(RoundStateError):
        service.pair_round(
            division_id,
            1,
            strategy=MANUAL_STRATEGY,
            options=valid_options,
            context=HUMAN,
        )
    _assert_unchanged(service, completed_snapshot, completed_history)

    completed_tournament = service.complete_tournament(context=HUMAN)
    assert completed_tournament.status is TournamentStatus.COMPLETED
    completed_tournament_snapshot = service.get_tournament()
    completed_tournament_history = service.audit_history()
    with pytest.raises(TournamentNotInProgressError):
        service.pair_round(
            division_id,
            1,
            strategy=MANUAL_STRATEGY,
            options=valid_options,
            context=HUMAN,
        )
    _assert_unchanged(service, completed_tournament_snapshot, completed_tournament_history)


def test_replacement_default_bye_spread_and_provenance_lifecycle() -> None:
    service = _new_service()
    _, division_id, players = _started_tournament(
        service,
        players=5,
        planned_rounds=3,
        default_bye_spread=75,
    )
    p1, p2, p3, p4, p5 = players
    service.create_round(division_id, context=HUMAN)

    manual = service.pair_round(
        division_id,
        1,
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(
            boards=(
                ManualBoard((p1, p2), p1),
                ManualBoard((p3, p4), p3),
            ),
            byes=(p5,),
        ),
        context=HUMAN,
    )
    assert _round(manual).standalone_outcomes == (
        StandaloneOutcome(p5, StandaloneOutcomeKind.BYE, 75),
    )
    manual_provenance = _round(manual).pairing_provenance
    assert manual_provenance is not None
    assert manual_provenance.strategy_identifier == "manual"

    seeded = service.pair_round(
        division_id,
        1,
        strategy=SEEDED_RANDOM_STRATEGY,
        options=SeededRandomOptions(),
        seed=42,
        context=HUMAN,
    )
    assert seeded.state_version == manual.state_version + 1
    seeded_round = _round(seeded)
    assert seeded_round.pairing_provenance is not None
    assert seeded_round.pairing_provenance.strategy_identifier == "seeded_random"
    assert seeded_round.pairing_provenance.seed == 42
    assert all(outcome.spread == 75 for outcome in seeded_round.standalone_outcomes)

    robin = service.pair_round(
        division_id,
        1,
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
        context=HUMAN,
    )
    robin_provenance = _round(robin).pairing_provenance
    assert robin_provenance is not None
    assert robin_provenance.strategy_identifier == "round_robin"
    assert robin_provenance.seed is None
    assert _round(robin).standalone_outcomes
    assert all(outcome.spread == 75 for outcome in _round(robin).standalone_outcomes)

    started = service.start_round(division_id, 1, context=HUMAN)
    assert _round(started).pairing_provenance == robin_provenance
    first_result = service.record_game_result(division_id, 1, 1, 410, 350, context=HUMAN)
    assert _round(first_result).pairing_provenance == robin_provenance
    corrected = service.correct_game_result(division_id, 1, 1, 420, 340, context=HUMAN)
    assert _round(corrected).pairing_provenance == robin_provenance
    completed = service.record_game_result(division_id, 1, 2, 360, 330, context=HUMAN)
    assert _round(completed).pairing_provenance == robin_provenance

    withdrawn = service.withdraw_player(p5, context=HUMAN)
    assert _round(withdrawn).pairing_provenance == robin_provenance
    reinstated = service.reinstate_player(p5, context=HUMAN)
    assert _round(reinstated).pairing_provenance == robin_provenance

    service.create_round(division_id, context=HUMAN)
    round2 = service.pair_round(
        division_id,
        2,
        strategy=SEEDED_RANDOM_STRATEGY,
        options=SeededRandomOptions(),
        seed=5,
        context=HUMAN,
    )
    assert _round(round2, 2).pairing_provenance is not None
    edited = service.set_draft_board_first_player(division_id, 2, 1, None, context=HUMAN)
    assert _round(edited, 2).pairing_provenance is None

    service.create_round(division_id, context=HUMAN)
    round3 = service.pair_round(
        division_id,
        3,
        strategy=ROUND_ROBIN_STRATEGY,
        options=RoundRobinOptions(),
        context=HUMAN,
    )
    assert _round(round3, 3).pairing_provenance is not None
    replaced = service.set_draft_round(
        division_id,
        3,
        (
            Board(1, (p1, p2), first_player_id=p1),
            Board(2, (p3, p4), first_player_id=p3),
        ),
        (StandaloneOutcome(p5, StandaloneOutcomeKind.BYE, 75),),
        context=HUMAN,
    )
    assert _round(replaced, 3).pairing_provenance is None
