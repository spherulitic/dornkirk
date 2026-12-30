"""Application operations, audit records, and repository boundaries."""

from dornkirk.application.audit import (
    Actor,
    AuditDetails,
    AuditEntry,
    AuditValue,
    ChangeSource,
    RequestContext,
)
from dornkirk.application.errors import (
    ApplicationError,
    PairingError,
    RepositoryInvariantError,
    StaleStateError,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
)
from dornkirk.application.memory import InMemoryTournamentRepository
from dornkirk.application.pairing import (
    MANUAL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    Diagnostic,
    DiagnosticCode,
    DiagnosticValue,
    ManualBoard,
    ManualOptions,
    PairingOptions,
    RoundRobinOptions,
    SeededRandomOptions,
    StrategyRef,
)
from dornkirk.application.protocols import (
    Clock,
    IdGenerator,
    SystemClock,
    Uuid4IdGenerator,
)
from dornkirk.application.repository import TournamentRepository
from dornkirk.application.service import TournamentService

__all__ = [
    "MANUAL_STRATEGY",
    "ROUND_ROBIN_STRATEGY",
    "SEEDED_RANDOM_STRATEGY",
    "Actor",
    "ApplicationError",
    "AuditDetails",
    "AuditEntry",
    "AuditValue",
    "ChangeSource",
    "Clock",
    "Diagnostic",
    "DiagnosticCode",
    "DiagnosticValue",
    "IdGenerator",
    "InMemoryTournamentRepository",
    "ManualBoard",
    "ManualOptions",
    "PairingError",
    "PairingOptions",
    "RepositoryInvariantError",
    "RequestContext",
    "RoundRobinOptions",
    "SeededRandomOptions",
    "StaleStateError",
    "StrategyRef",
    "SystemClock",
    "TournamentAlreadyExistsError",
    "TournamentNotFoundError",
    "TournamentRepository",
    "TournamentService",
    "Uuid4IdGenerator",
]
