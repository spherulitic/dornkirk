"""Frozen, self-contained pairing request and result contracts.

All types in this module are immutable value objects. They intentionally avoid
runtime validation at construction time so that invalid requests and results can
be represented as data and rejected by the shared validator with structured
diagnostics instead of exceptions.
"""

from dataclasses import dataclass, field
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


type PairingOptions = ManualOptions | SeededRandomOptions | RoundRobinOptions


@dataclass(frozen=True, slots=True)
class PairingRequest:
    """A complete frozen input snapshot for one pairing draw.

    ``players`` includes both eligible and ineligible request players so the
    result can explicitly report who was not paired. Input ordering is not
    semantically significant for canonical serialization or strategy behavior;
    strategies canonicalize their own working order. ``seed`` is optional in the
    shared contract and required by the seeded random strategy.
    """

    ruleset: RulesetRef
    division_id: DivisionId
    round_number: int
    players: tuple[PairingPlayer, ...]
    strategy: StrategyRef
    options: PairingOptions
    seed: int | None = None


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


@dataclass(frozen=True, slots=True)
class PairingResult:
    """A complete proposed draw.

    ``unpaired_players`` explicitly lists request players not placed on a board
    or bye. For a valid complete result this is exactly the set of ineligible
    request players. ``diagnostics`` may carry non-fatal informational notes;
    failures use ``PairingFailure`` instead.
    """

    boards: tuple[ResultBoard, ...] = ()
    byes: tuple[PlayerId, ...] = ()
    unpaired_players: tuple[PlayerId, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True, slots=True)
class PairingFailure:
    """An explicit failed pairing attempt with structured diagnostics."""

    diagnostics: tuple[Diagnostic, ...]


type PairingOutcome = PairingResult | PairingFailure
