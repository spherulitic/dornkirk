"""Self-contained pure pairing contracts, validation, and baseline strategies."""

from dornkirk.pairing.diagnostics import Diagnostic, DiagnosticCode, DiagnosticValue
from dornkirk.pairing.models import (
    DivisionId,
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
    ResultBoard,
    RoundRobinOptions,
    RulesetRef,
    SeededRandomOptions,
    StrategyRef,
)
from dornkirk.pairing.serialization import serialize_request
from dornkirk.pairing.strategies import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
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
    "MANUAL_STRATEGY",
    "ROUND_ROBIN_STRATEGY",
    "SEEDED_RANDOM_STRATEGY",
    "Diagnostic",
    "DiagnosticCode",
    "DiagnosticValue",
    "DivisionId",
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
    "ResultBoard",
    "RoundRobinOptions",
    "RulesetRef",
    "SeededRandomOptions",
    "StrategyRef",
    "pair",
    "registered_strategies",
    "serialize_request",
    "validate_pairing",
    "validate_request",
    "validate_result",
]
