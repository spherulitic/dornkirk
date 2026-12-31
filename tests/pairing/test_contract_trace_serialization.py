import json
from dataclasses import FrozenInstanceError

import pytest

import dornkirk.pairing as pairing
from dornkirk.pairing import (
    KING_OF_THE_HILL_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    DiagnosticCode,
    KingOfTheHillOptions,
    PairingFailure,
    PairingOptions,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerHistory,
    QueenOfTheHillOptions,
    RulesetRef,
    StrategyRef,
    TraceEvent,
    TraceEventKind,
    serialize_request,
    serialize_trace,
    trace_event,
    validate_request,
)


def _player(
    player_id: str,
    display_number: int,
    *,
    history: PlayerHistory | None = None,
) -> PairingPlayer:
    return PairingPlayer(
        player_id=player_id,
        display_number=display_number,
        history=history if history is not None else PlayerHistory(rank=display_number),
    )


def _request(
    players: tuple[PairingPlayer, ...] | None = None,
    *,
    as_of_round: int | None = None,
    options: PairingOptions | None = None,
    strategy: StrategyRef | None = None,
) -> PairingRequest:
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=2,
        players=players if players is not None else (_player("p1", 1),),
        strategy=(strategy if strategy is not None else KING_OF_THE_HILL_STRATEGY),
        options=(options if options is not None else KingOfTheHillOptions()),
        seed=17,
        as_of_round=as_of_round,
    )


def test_request_as_of_round_defaults_to_none_and_validates_non_negative() -> None:
    assert _request().as_of_round is None
    assert validate_request(_request(as_of_round=0)) == ()
    assert validate_request(_request(as_of_round=3)) == ()

    negative = validate_request(_request(as_of_round=-1))
    assert {item.code for item in negative} == {DiagnosticCode.INVALID_AS_OF_ROUND}
    assert negative[0].context["as_of_round"] == -1

    boolean = validate_request(
        PairingRequest(
            ruleset=RulesetRef("wespa", "0.1"),
            division_id="open",
            round_number=1,
            players=(_player("p1", 1),),
            strategy=KING_OF_THE_HILL_STRATEGY,
            options=KingOfTheHillOptions(),
            seed=1,
            as_of_round=True,
        )
    )
    assert {item.code for item in boolean} == {DiagnosticCode.INVALID_AS_OF_ROUND}


def test_pairing_request_as_of_round_is_frozen() -> None:
    request = _request(as_of_round=1)
    with pytest.raises(FrozenInstanceError):
        request.as_of_round = 2  # type: ignore[misc]


def test_history_last_round_opponent_and_previous_opponents_multiset_serialize() -> None:
    history = PlayerHistory(
        rank=1,
        previous_opponents=("p3", "p2", "p3", "p1"),
        last_round_opponent="p3",
    )
    assert history.last_round_opponent == "p3"
    payload = json.loads(serialize_request(_request((_player("p1", 1, history=history),))))
    serialized_history = payload["players"][0]["history"]
    assert serialized_history["previous_opponents"] == ["p1", "p2", "p3", "p3"]
    assert serialized_history["last_round_opponent"] == "p3"


def test_serialize_request_includes_as_of_round_and_ranked_options() -> None:
    none_payload = json.loads(serialize_request(_request(as_of_round=None)))
    assert none_payload["as_of_round"] is None
    assert none_payload["options"] == {"kind": "king_of_the_hill"}

    zero_payload = json.loads(
        serialize_request(
            _request(
                as_of_round=0,
                strategy=QUEEN_OF_THE_HILL_STRATEGY,
                options=QueenOfTheHillOptions(),
            )
        )
    )
    assert zero_payload["as_of_round"] == 0
    assert zero_payload["strategy"] == {
        "identifier": "queen_of_the_hill",
        "version": "1",
    }
    assert zero_payload["options"] == {"kind": "queen_of_the_hill"}


def test_canonical_request_serialization_is_input_order_independent() -> None:
    players = (
        _player(
            "p2",
            2,
            history=PlayerHistory(
                rank=2,
                previous_opponents=("p1", "p1"),
                last_round_opponent="p1",
            ),
        ),
        _player(
            "p1",
            1,
            history=PlayerHistory(
                rank=1,
                previous_opponents=("p2", "p2"),
                last_round_opponent="p2",
            ),
        ),
    )
    reordered = (players[1], players[0])
    assert serialize_request(_request(players, as_of_round=2)) == serialize_request(
        _request(reordered, as_of_round=2)
    )


def test_result_trace_defaults_empty_and_events_are_immutable() -> None:
    result = PairingResult()
    assert result.trace == ()

    event = TraceEvent(
        kind=TraceEventKind.BYE_ASSIGNED,
        message="bye",
        context={"player_id": "p1", "byes": 0},
    )
    with pytest.raises(FrozenInstanceError):
        event.kind = TraceEventKind.BOARD_PAIRED  # type: ignore[misc]
    with pytest.raises(TypeError):
        event.context["player_id"] = "p2"  # type: ignore[index]


def test_trace_event_helper_and_canonical_serialization() -> None:
    events = (
        trace_event(
            TraceEventKind.BYE_ASSIGNED,
            "Player p1 receives the bye.",
            player_id="p1",
            byes=0,
        ),
        trace_event(
            TraceEventKind.ORIENTATION_SELECTED,
            "Board 1 first player is p2.",
            board_number=1,
            players=("p1", "p2"),
            first_player_id="p2",
            reason="seeded_random",
        ),
    )
    text = serialize_trace(events)
    assert ": " not in text
    payload = json.loads(text)
    assert payload[0]["kind"] == "bye_assigned"
    assert payload[0]["context"]["player_id"] == "p1"
    assert payload[1]["kind"] == "orientation_selected"
    assert payload[1]["context"]["players"] == ["p1", "p2"]
    assert text == serialize_trace(events)
    assert text == json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def test_public_exports_include_new_contracts_and_trace_helpers() -> None:
    expected = {
        "KING_OF_THE_HILL_STRATEGY",
        "QUEEN_OF_THE_HILL_STRATEGY",
        "KingOfTheHillOptions",
        "QueenOfTheHillOptions",
        "TraceEvent",
        "TraceEventKind",
        "TraceValue",
        "trace_event",
        "serialize_trace",
    }
    assert expected <= set(pairing.__all__)
    for name in expected:
        assert getattr(pairing, name) is not None


def test_ranked_failures_are_diagnostics_only_not_partial_results() -> None:
    outcome = pairing.pair(_request(as_of_round=0, options=QueenOfTheHillOptions()))
    assert isinstance(outcome, PairingFailure)
    assert outcome.diagnostics
    assert outcome.diagnostics[0].code is DiagnosticCode.INVALID_STRATEGY_OPTIONS
