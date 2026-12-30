import json
from dataclasses import FrozenInstanceError

import pytest

from dornkirk.pairing import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    ManualBoard,
    ManualOptions,
    PairingPlayer,
    PairingRequest,
    PlayerHistory,
    RoundRobinOptions,
    RulesetRef,
    SeededRandomOptions,
    StrategyRef,
    serialize_request,
)


def _player(
    player_id: str,
    display_number: int,
    *,
    eligible: bool = True,
    previous_opponents: tuple[str, ...] = (),
    points_half_units: int = 0,
) -> PairingPlayer:
    return PairingPlayer(
        player_id=player_id,
        display_number=display_number,
        eligible=eligible,
        history=PlayerHistory(
            rank=display_number,
            points_half_units=points_half_units,
            spread=10,
            games=1,
            wins=1,
            draws=0,
            losses=0,
            byes=0,
            forfeits=0,
            previous_opponents=previous_opponents,
            first_player_count=1,
            second_player_count=0,
        ),
    )


def _request(
    players: tuple[PairingPlayer, ...],
    *,
    byes: tuple[str, ...] = (),
    boards: tuple[ManualBoard, ...] = (),
) -> PairingRequest:
    return PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=2,
        players=players,
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(boards=boards, byes=byes),
        seed=17,
    )


def test_contract_values_are_frozen() -> None:
    player = _player("p1", 1)
    request = _request((player,))

    with pytest.raises(FrozenInstanceError):
        player.display_number = 2  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        request.round_number = 3  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        request.ruleset.identifier = "other"  # type: ignore[misc]


def test_canonical_serialization_is_deterministic_and_input_order_independent() -> None:
    players = (
        _player("p3", 3, previous_opponents=("p2", "p1")),
        _player("p1", 1, previous_opponents=("p3", "p2")),
        _player("p2", 2, eligible=False, previous_opponents=("p1",)),
    )
    reordered = (players[1], players[2], players[0])

    first = serialize_request(_request(players, byes=("p2", "p1")))
    second = serialize_request(_request(reordered, byes=("p1", "p2")))
    third = serialize_request(_request(reordered, byes=("p1", "p2")))

    assert first == second == third
    payload = json.loads(first)
    assert payload["ruleset"] == {"identifier": "wespa", "version": "0.1"}
    assert payload["strategy"] == {"identifier": "manual", "version": "1"}
    assert payload["seed"] == 17
    assert [player["player_id"] for player in payload["players"]] == ["p1", "p2", "p3"]
    assert payload["players"][0]["history"]["previous_opponents"] == ["p2", "p3"]
    assert payload["options"]["byes"] == ["p1", "p2"]


def test_canonical_serialization_preserves_manual_board_semantics() -> None:
    players = (_player("p1", 1), _player("p2", 2), _player("p3", 3), _player("p4", 4))
    board_a = ManualBoard(("p1", "p2"), "p2")
    board_b = ManualBoard(("p3", "p4"), "p3")

    first = serialize_request(_request(players, boards=(board_a, board_b)))
    reversed_boards = serialize_request(_request(players, boards=(board_b, board_a)))
    reversed_pair = serialize_request(
        _request(players, boards=(ManualBoard(("p2", "p1"), "p2"), board_b))
    )

    assert first != reversed_boards
    assert first != reversed_pair


def test_canonical_serialization_has_sorted_keys_and_compact_output() -> None:
    request = _request((_player("p1", 1),))
    text = serialize_request(request)

    assert ": " not in text
    payload = json.loads(text)
    assert json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False) == text


def test_canonical_serialization_covers_other_strategy_options() -> None:
    players = (_player("p1", 1), _player("p2", 2))
    random_text = serialize_request(
        PairingRequest(
            ruleset=RulesetRef("wespa", "0.1"),
            division_id="open",
            round_number=1,
            players=players,
            strategy=SEEDED_RANDOM_STRATEGY,
            options=SeededRandomOptions(),
            seed=5,
        )
    )
    round_robin_text = serialize_request(
        PairingRequest(
            ruleset=RulesetRef("wespa", "0.1"),
            division_id="open",
            round_number=1,
            players=players,
            strategy=ROUND_ROBIN_STRATEGY,
            options=RoundRobinOptions(),
            seed=None,
        )
    )

    assert json.loads(random_text)["options"] == {"kind": "seeded_random"}
    assert json.loads(round_robin_text)["options"] == {"kind": "round_robin"}


def test_unknown_strategy_ref_still_serializes_as_data() -> None:
    request = PairingRequest(
        ruleset=RulesetRef("wespa", "0.1"),
        division_id="open",
        round_number=1,
        players=(_player("p1", 1),),
        strategy=StrategyRef("future", "9"),
        options=ManualOptions(),
    )
    payload = json.loads(serialize_request(request))
    assert payload["strategy"] == {"identifier": "future", "version": "9"}
    assert payload["seed"] is None
