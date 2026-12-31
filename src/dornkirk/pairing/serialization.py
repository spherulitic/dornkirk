"""Canonical deterministic serialization of pairing requests."""

import json
from collections.abc import Iterable, Mapping

from dornkirk.pairing.models import (
    KingOfTheHillOptions,
    ManualOptions,
    PairingOptions,
    PairingPlayer,
    PairingRequest,
    PlayerHistory,
    QuartileOptions,
    QueenOfTheHillOptions,
    RoundRobinOptions,
    SeededRandomOptions,
    SwissOptions,
    TraceEvent,
)

type JsonValue = str | int | bool | tuple["JsonValue", ...] | Mapping[str, "JsonValue"] | None


def _player_sort_key(player: PairingPlayer) -> tuple[int, str]:
    return (player.display_number, player.player_id)


def _history_to_dict(history: PlayerHistory) -> dict[str, JsonValue]:
    return {
        "rank": history.rank,
        "points_half_units": history.points_half_units,
        "spread": history.spread,
        "games": history.games,
        "wins": history.wins,
        "draws": history.draws,
        "losses": history.losses,
        "byes": history.byes,
        "forfeits": history.forfeits,
        "previous_opponents": tuple(sorted(history.previous_opponents)),
        "first_player_count": history.first_player_count,
        "second_player_count": history.second_player_count,
        "last_round_opponent": history.last_round_opponent,
    }


def _options_to_dict(options: PairingOptions) -> dict[str, JsonValue]:
    if isinstance(options, ManualOptions):
        return {
            "kind": "manual",
            "boards": tuple(
                {
                    "players": tuple(board.players),
                    "first_player_id": board.first_player_id,
                }
                for board in options.boards
            ),
            "byes": tuple(sorted(options.byes)),
        }
    if isinstance(options, SeededRandomOptions):
        return {"kind": "seeded_random"}
    if isinstance(options, RoundRobinOptions):
        return {"kind": "round_robin"}
    if isinstance(options, KingOfTheHillOptions):
        return {"kind": "king_of_the_hill"}
    if isinstance(options, QueenOfTheHillOptions):
        return {"kind": "queen_of_the_hill"}
    if isinstance(options, SwissOptions):
        return {
            "kind": "swiss",
            "allowed_repeats": options.allowed_repeats,
        }
    if isinstance(options, QuartileOptions):
        return {
            "kind": "quartile",
            "block_start_round": options.block_start_round,
        }
    raise TypeError(f"Unsupported pairing options type: {type(options).__name__}")


def request_to_canonical_dict(request: PairingRequest) -> dict[str, JsonValue]:
    """Return a canonical JSON-compatible mapping for ``request``.

    Players are ordered by ``(display_number, player_id)``; prior opponents
    (a multiset, sorted lexicographically while preserving duplicate meetings)
    and manual byes are ordered lexicographically by player ID. Manual board
    order and each manual board's ordered player pair are preserved because they
    are semantic input, not incidental ordering.
    """

    ordered_players = sorted(request.players, key=_player_sort_key)
    return {
        "ruleset": {
            "identifier": request.ruleset.identifier,
            "version": request.ruleset.version,
        },
        "division_id": request.division_id,
        "round_number": request.round_number,
        "as_of_round": request.as_of_round,
        "strategy": {
            "identifier": request.strategy.identifier,
            "version": request.strategy.version,
        },
        "options": _options_to_dict(request.options),
        "seed": request.seed,
        "players": tuple(
            {
                "player_id": player.player_id,
                "display_number": player.display_number,
                "eligible": player.eligible,
                "history": _history_to_dict(player.history),
            }
            for player in ordered_players
        ),
    }


def serialize_request(request: PairingRequest) -> str:
    """Serialize a request into canonical deterministic JSON text.

    The output has sorted object keys, compact separators, preserved non-ASCII
    text, and no insignificant whitespace. It is independent of input tuple,
    mapping, set, or hash ordering and is suitable for provenance persistence.
    """

    return json.dumps(
        request_to_canonical_dict(request),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def serialize_trace(events: Iterable[TraceEvent]) -> str:
    """Serialize trace events into canonical deterministic JSON text.

    Event order is preserved because it reflects decision order. Object keys
    within each event are sorted, separators are compact, non-ASCII text is
    preserved, and no insignificant whitespace is emitted.
    """

    payload = tuple(
        {
            "kind": event.kind.value,
            "message": event.message,
            "context": dict(event.context),
        }
        for event in events
    )
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
