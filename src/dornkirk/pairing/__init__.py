"""Self-contained pure pairing contracts, validation, and built-in strategies.

Implements manual, seeded-random, round-robin, King-of-the-Hill (KOTH),
Queen-of-the-Hill (QOTH), regular WESPA Swiss, and fixed-group three-round
Quartile pairing for the supported tsh 3.340 rule profile. All automatic
strategies require an explicit seed and standings snapshot (``as_of_round``),
rank equal-rank ties with the pairing seed, apply the shared orientation
(fewer firsts, then more seconds, then seeded fallback) and bye (lowest-ranked
among fewest byes) rules, and emit structured trace events. KOTH/QOTH pair by
strict ranked position and ignore repeat history; Swiss groups by points in
half-point units with a hard repeat cap; Quartile uses fixed groups/schedules
for fields of at least eight eligible players. Imports only the standard
library and this package: no storage, rules/domain, application, UI, or LLM.
"""

from dornkirk.pairing.diagnostics import Diagnostic, DiagnosticCode, DiagnosticValue
from dornkirk.pairing.models import (
    DivisionId,
    KingOfTheHillOptions,
    ManualBoard,
    ManualOptions,
    PairingFailure,
    PairingOptions,
    PairingOutcome,
    PairingPlayer,
    PairingRequest,
    PairingResult,
    PlayerHistory,
    PlayerId,
    QuartileOptions,
    QueenOfTheHillOptions,
    ResultBoard,
    RoundRobinOptions,
    RulesetRef,
    SeededRandomOptions,
    StrategyRef,
    SwissOptions,
    TraceEvent,
    TraceEventKind,
    TraceValue,
    trace_event,
)
from dornkirk.pairing.serialization import serialize_request, serialize_trace
from dornkirk.pairing.strategies import (
    KING_OF_THE_HILL_STRATEGY,
    MANUAL_STRATEGY,
    QUARTILE_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    SWISS_STRATEGY,
    PairingStrategy,
    pair,
    registered_strategies,
)
from dornkirk.pairing.validation import (
    validate_pairing,
    validate_request,
    validate_result,
)

__all__ = [
    "KING_OF_THE_HILL_STRATEGY",
    "MANUAL_STRATEGY",
    "QUARTILE_STRATEGY",
    "QUEEN_OF_THE_HILL_STRATEGY",
    "ROUND_ROBIN_STRATEGY",
    "SEEDED_RANDOM_STRATEGY",
    "SWISS_STRATEGY",
    "Diagnostic",
    "DiagnosticCode",
    "DiagnosticValue",
    "DivisionId",
    "KingOfTheHillOptions",
    "ManualBoard",
    "ManualOptions",
    "PairingFailure",
    "PairingOptions",
    "PairingOutcome",
    "PairingPlayer",
    "PairingRequest",
    "PairingResult",
    "PairingStrategy",
    "PlayerHistory",
    "PlayerId",
    "QuartileOptions",
    "QueenOfTheHillOptions",
    "ResultBoard",
    "RoundRobinOptions",
    "RulesetRef",
    "SeededRandomOptions",
    "StrategyRef",
    "SwissOptions",
    "TraceEvent",
    "TraceEventKind",
    "TraceValue",
    "pair",
    "registered_strategies",
    "serialize_request",
    "serialize_trace",
    "trace_event",
    "validate_pairing",
    "validate_request",
    "validate_result",
]
