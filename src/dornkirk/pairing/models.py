"""Frozen, self-contained pairing request and result contracts.

All types in this module are immutable value objects. They intentionally avoid
runtime validation at construction time so that invalid requests and results can
be represented as data and rejected by the shared validator with structured
diagnostics instead of exceptions.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import ClassVar, Literal

from dornkirk.pairing.diagnostics import Diagnostic

type PlayerId = str
"""Opaque string identifier for a player within a pairing request."""

type DivisionId = str
"""Opaque string identifier for the division being paired."""


@dataclass(frozen=True, slots=True)
class RulesetRef:
    """Ruleset identifier and version governing the tournament."""

    identifier: str
    version: str


@dataclass(frozen=True, slots=True)
class StrategyRef:
    """Pairing strategy identifier and version."""

    identifier: str
    version: str


@dataclass(frozen=True, slots=True)
class PlayerHistory:
    """Neutral per-player standings and history projection.

    The pairing package does not compute these values. ``points_half_units``
    represents exact tournament points in half-point units (for example ``4``
    means 2.0 points). ``first_player_count`` and ``second_player_count`` count
    previous board orientations without implying a preference policy.

    ``previous_opponents`` is a multiset: it contains one entry per prior
    meeting, so meeting the same opponent twice is represented by two entries.
    ``last_round_opponent`` optionally records the opponent from the
    immediately preceding round.
    """

    rank: int = 0
    points_half_units: int = 0
    spread: int = 0
    games: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0
    byes: int = 0
    forfeits: int = 0
    previous_opponents: tuple[PlayerId, ...] = ()
    first_player_count: int = 0
    second_player_count: int = 0
    last_round_opponent: PlayerId | None = None


@dataclass(frozen=True, slots=True)
class PairingPlayer:
    """A player in the request projection, with eligibility and history."""

    player_id: PlayerId
    display_number: int
    eligible: bool = True
    history: PlayerHistory = field(default_factory=PlayerHistory)


@dataclass(frozen=True, slots=True)
class ManualBoard:
    """An explicit manual board: an ordered pair and its first player."""

    players: tuple[PlayerId, PlayerId]
    first_player_id: PlayerId


@dataclass(frozen=True, slots=True)
class ManualOptions:
    """Typed options for manual pairing.

    Board numbers are assigned sequentially from the tuple order, starting at 1.
    The supplied draw is validated rather than repaired or completed.
    """

    boards: tuple[ManualBoard, ...] = ()
    byes: tuple[PlayerId, ...] = ()
    kind: ClassVar[Literal["manual"]] = "manual"


@dataclass(frozen=True, slots=True)
class SeededRandomOptions:
    """Typed options for seeded random pairing (no additional options)."""

    kind: ClassVar[Literal["seeded_random"]] = "seeded_random"


@dataclass(frozen=True, slots=True)
class RoundRobinOptions:
    """Typed options for deterministic round-robin pairing."""

    kind: ClassVar[Literal["round_robin"]] = "round_robin"


@dataclass(frozen=True, slots=True)
class KingOfTheHillOptions:
    """Typed options for ranked adjacent King-of-the-Hill pairing.

    The strategy assigns a bye first when needed, then pairs the remaining
    ranked players adjacently (1v2, 3v4, ...). Repeat history is ignored.
    """

    kind: ClassVar[Literal["king_of_the_hill"]] = "king_of_the_hill"


@dataclass(frozen=True, slots=True)
class QueenOfTheHillOptions:
    """Typed options for ranked Queen-of-the-Hill block pairing.

    The strategy assigns a bye first when needed, then pairs ranked players in
    blocks of four as 1v3 and 2v4 (5v7, 6v8, ...), pairing an even tail of two
    players together. Repeat history is ignored.
    """

    kind: ClassVar[Literal["queen_of_the_hill"]] = "queen_of_the_hill"


@dataclass(frozen=True, slots=True)
class SwissOptions:
    """Typed options for regular WESPA/tsh-style Swiss pairing.

    ``allowed_repeats`` is a hard repeat allowance. A value of ``n``
    permits a pair to meet at most ``n + 1`` times in total, so a pair with
    ``p`` prior meetings is legal only while ``p <= n``. Values are validated
    as non-negative integers (booleans are rejected).
    """

    allowed_repeats: int = 0
    kind: ClassVar[Literal["swiss"]] = "swiss"


@dataclass(frozen=True, slots=True)
class QuartileOptions:
    """Typed options for fixed-group three-round Quartile pairing.

    ``block_start_round`` identifies the first round of the three-round block.
    ``None`` starts a block at the request's ``round_number``. A continuation
    round must lie within ``block_start_round`` through
    ``block_start_round + 2``; values are validated as positive integers
    (booleans are rejected). The pure strategy consumes the supplied snapshot
    for every round; roster and as-of snapshot continuity for continuation
    rounds is enforced by the application layer.
    """

    block_start_round: int | None = None
    kind: ClassVar[Literal["quartile"]] = "quartile"


type PairingOptions = (
    ManualOptions
    | SeededRandomOptions
    | RoundRobinOptions
    | KingOfTheHillOptions
    | QueenOfTheHillOptions
    | SwissOptions
    | QuartileOptions
)


@dataclass(frozen=True, slots=True)
class PairingRequest:
    """A complete frozen input snapshot for one pairing draw.

    ``players`` includes both eligible and ineligible request players so the
    result can explicitly report who was not paired. Input ordering is not
    semantically significant for canonical serialization or strategy behavior;
    strategies canonicalize their own working order. ``seed`` is optional in the
    shared contract and required by the seeded random and ranking-based
    strategies. ``as_of_round`` optionally identifies the standings snapshot
    round the request represents; ranking-based strategies require a valid
    explicit snapshot value (``0`` means pre-tournament seeding).
    """

    ruleset: RulesetRef
    division_id: DivisionId
    round_number: int
    players: tuple[PairingPlayer, ...]
    strategy: StrategyRef
    options: PairingOptions
    seed: int | None = None
    as_of_round: int | None = None


@dataclass(frozen=True, slots=True)
class ResultBoard:
    """One board in a pairing result.

    ``players`` is an ordered pair. ``first_player_id`` explicitly records
    which of the two players takes the first-player seat. Orientation is neutral
    data, not a policy encoded in the contract.
    """

    number: int
    players: tuple[PlayerId, PlayerId]
    first_player_id: PlayerId


type TraceValue = str | int | bool | tuple[str, ...] | None


def _empty_trace_context() -> Mapping[str, TraceValue]:
    return MappingProxyType({})


class TraceEventKind(StrEnum):
    """Stable machine-readable kinds for pairing trace events."""

    RANKING_TIE = "ranking_tie"
    BYE_ASSIGNED = "bye_assigned"
    BOARD_PAIRED = "board_paired"
    ORIENTATION_SELECTED = "orientation_selected"
    SCORE_GROUP_FORMED = "score_group_formed"
    GROUP_PROMOTION = "group_promotion"
    GROUP_FLOAT = "group_float"
    SCORE_GROUP_MERGED = "score_group_merged"
    WHOLE_DIVISION_FALLBACK = "whole_division_fallback"
    REPEAT_USED = "repeat_used"
    QUARTILE_BLOCK_SELECTED = "quartile_block_selected"
    QUARTILE_CONSTRUCTED = "quartile_constructed"
    QUARTILE_GROUP_FORMED = "quartile_group_formed"
    SCHEDULE_SELECTED = "schedule_selected"


@dataclass(frozen=True, slots=True)
class TraceEvent:
    """One immutable structured explanation of a significant pairing decision.

    ``kind`` is a stable machine-readable ``TraceEventKind``; ``context`` carries
    structured values such as player IDs, board numbers, ranks, and decision
    reasons so callers can explain a draw without parsing prose.
    """

    kind: TraceEventKind
    message: str = ""
    context: Mapping[str, TraceValue] = field(default_factory=_empty_trace_context)

    def __post_init__(self) -> None:
        object.__setattr__(self, "context", MappingProxyType(dict(self.context)))


def trace_event(
    kind: TraceEventKind,
    message: str,
    **context: TraceValue,
) -> TraceEvent:
    """Build a trace event with structured context in a compact way."""

    return TraceEvent(kind=kind, message=message, context=context)


@dataclass(frozen=True, slots=True)
class PairingResult:
    """A complete proposed draw.

    ``unpaired_players`` explicitly lists request players not placed on a board
    or bye. For a valid complete result this is exactly the set of ineligible
    request players. ``diagnostics`` may carry non-fatal informational notes;
    ``trace`` carries immutable structured decision events. Failures use
    ``PairingFailure`` diagnostics instead.
    """

    boards: tuple[ResultBoard, ...] = ()
    byes: tuple[PlayerId, ...] = ()
    unpaired_players: tuple[PlayerId, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    trace: tuple[TraceEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class PairingFailure:
    """An explicit failed pairing attempt with structured diagnostics."""

    diagnostics: tuple[Diagnostic, ...]


type PairingOutcome = PairingResult | PairingFailure
