"""Errors raised by application and repository operations."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from dornkirk.domain.ids import DivisionId, PlayerId, TournamentId
from dornkirk.pairing import Diagnostic


class ApplicationError(Exception):
    """Base class for errors outside domain validation."""


class TournamentNotFoundError(ApplicationError):
    """No tournament exists in the repository yet."""

    def __init__(self) -> None:
        super().__init__("No tournament exists in this repository.")


class TournamentAlreadyExistsError(ApplicationError):
    """A repository that already holds a tournament was asked to create another."""

    def __init__(self) -> None:
        super().__init__("This repository already contains a tournament.")


class StaleStateError(ApplicationError):
    """A write was prepared against a state version that is no longer current."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Cannot save state prepared for version {expected_version}; "
            f"the current version is {actual_version}."
        )


class RepositoryInvariantError(ApplicationError):
    """A repository client attempted an internally inconsistent write."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class PairingError(ApplicationError):
    """A pairing request or strategy result was rejected with structured diagnostics."""

    def __init__(self, diagnostics: Sequence[Diagnostic]) -> None:
        items = tuple(diagnostics)
        if not items:
            raise ValueError("PairingError requires at least one diagnostic.")
        self.diagnostics = items
        summary = "; ".join(f"{item.code.value}: {item.message}" for item in items)
        super().__init__(f"Pairing failed: {summary}")


class UnknownOperationError(ApplicationError):
    """No registry entry exists for the requested operation name."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.operation = name
        super().__init__(f"Unknown operation {name!r}.")


class InvalidOperationInputError(ApplicationError):
    """Typed operation arguments failed validation before any change was attempted."""

    def __init__(self, operation: str, message: str, *, field: str | None = None) -> None:
        self.operation = operation
        self.field = field
        self.message = message
        location = operation if field is None else f"{operation}.{field}"
        super().__init__(f"Invalid input for {location}: {message}")


class ArtifactOutputError(ApplicationError):
    """HTML report artifacts could not be written safely."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class ReferenceKind(StrEnum):
    """Kind of human-facing tournament reference being resolved."""

    DIVISION = "division"
    PLAYER = "player"


@dataclass(frozen=True, slots=True)
class DivisionCandidate:
    """Structured context for one division matching a human reference."""

    division_id: DivisionId
    name: str


@dataclass(frozen=True, slots=True)
class PlayerCandidate:
    """Structured context for one player matching a human reference."""

    player_id: PlayerId
    name: str
    display_number: int
    division_id: DivisionId
    division_name: str


type ReferenceCandidate = DivisionCandidate | PlayerCandidate


def _candidate_label(candidate: ReferenceCandidate) -> str:
    if isinstance(candidate, DivisionCandidate):
        return f"{candidate.name} ({candidate.division_id})"
    return (
        f"#{candidate.display_number} {candidate.name} "
        f"({candidate.player_id}, division {candidate.division_name} {candidate.division_id})"
    )


class ReferenceResolutionError(ApplicationError):
    """Base class for failures resolving a human-facing reference."""

    def __init__(self, message: str, *, kind: ReferenceKind, query: str) -> None:
        self.kind = kind
        self.query = query
        super().__init__(message)


class AmbiguousReferenceError(ReferenceResolutionError):
    """A human reference matched more than one tournament object."""

    def __init__(
        self,
        kind: ReferenceKind,
        query: str,
        candidates: Sequence[ReferenceCandidate],
    ) -> None:
        items = tuple(candidates)
        if not items:
            raise ValueError("AmbiguousReferenceError requires at least one candidate.")
        self.candidates = items
        labels = "; ".join(_candidate_label(candidate) for candidate in items)
        super().__init__(
            f"Ambiguous {kind.value} reference {query!r}: {labels}.",
            kind=kind,
            query=query,
        )


class ReferenceNotFoundError(ReferenceResolutionError):
    """A human reference matched no tournament object."""

    def __init__(self, kind: ReferenceKind, query: str) -> None:
        super().__init__(
            f"No {kind.value} matches reference {query!r}.",
            kind=kind,
            query=query,
        )


class TournamentPlanDerivationError(ApplicationError):
    """Stored plan/schedule metadata could not be converted into an effective plan."""

    def __init__(self, path: str, message: str) -> None:
        self.path = path
        self.message = message
        super().__init__(f"Stored tournament plan/schedule is invalid at {path}: {message}")


class TournamentPlanExportError(ApplicationError):
    """A tournament plan view is incomplete and cannot be exported as valid TOML."""

    def __init__(self, reasons: Sequence[str]) -> None:
        items = tuple(reasons)
        if not items:
            raise ValueError("TournamentPlanExportError requires at least one reason.")
        self.reasons = items
        super().__init__("Cannot export tournament plan: " + "; ".join(items))


class ProposalError(ApplicationError):
    """Base class for proposal lifecycle and confirmation failures."""


class UnknownProposalError(ProposalError):
    """No proposal with the requested identity exists in this client session."""

    def __init__(self, proposal_id: str) -> None:
        self.proposal_id = proposal_id
        super().__init__(f"Unknown proposal {proposal_id!r} in this client session.")


class StaleProposalError(ProposalError):
    """The repository changed after a proposal was prepared."""

    def __init__(
        self,
        proposal_id: str,
        operation: str,
        *,
        base_state_version: int | None,
        current_state_version: int | None,
        base_tournament_id: TournamentId | None = None,
        current_tournament_id: TournamentId | None = None,
    ) -> None:
        self.proposal_id = proposal_id
        self.operation = operation
        self.base_state_version = base_state_version
        self.current_state_version = current_state_version
        self.base_tournament_id = base_tournament_id
        self.current_tournament_id = current_tournament_id
        if base_state_version is None:
            base_label = "the empty repository"
        else:
            base_label = f"version {base_state_version}"
            if base_tournament_id is not None:
                base_label += f" of tournament {base_tournament_id}"
        if current_state_version is None:
            current_label = "the empty repository"
        else:
            current_label = f"version {current_state_version}"
            if current_tournament_id is not None:
                current_label += f" of tournament {current_tournament_id}"
        super().__init__(
            f"Proposal {proposal_id!r} for operation {operation!r} was prepared against "
            f"{base_label}, but the repository is now at {current_label}."
        )


class ConfirmationRequiredError(ProposalError):
    """A deliberate-confirmation proposal was executed without a handler."""

    def __init__(self, proposal_id: str, operation: str) -> None:
        self.proposal_id = proposal_id
        self.operation = operation
        super().__init__(
            f"Proposal {proposal_id!r} for operation {operation!r} requires an explicit "
            "confirmation handler."
        )


class ConfirmationDeniedError(ProposalError):
    """A confirmation handler rejected a proposal."""

    def __init__(self, proposal_id: str, operation: str) -> None:
        self.proposal_id = proposal_id
        self.operation = operation
        super().__init__(
            f"Confirmation denied for proposal {proposal_id!r} for operation {operation!r}."
        )


class ProposalGroupError(ProposalError):
    """Base class for sequential proposal-group lifecycle and confirmation failures."""


class UnknownProposalGroupError(UnknownProposalError, ProposalGroupError):
    """No proposal group with the requested identity exists in this client session."""

    def __init__(self, group_id: str) -> None:
        self.group_id = group_id
        self.proposal_id = group_id
        ProposalError.__init__(self, f"Unknown proposal group {group_id!r} in this client session.")


# Short alias for callers that name the namespace rather than the lifecycle prefix.
UnknownGroupError = UnknownProposalGroupError


class UnknownGroupItemError(UnknownProposalError, ProposalGroupError):
    """No accepted item with the requested identity exists in a proposal group."""

    def __init__(self, group_id: str, item_id: str) -> None:
        self.group_id = group_id
        self.item_id = item_id
        self.proposal_id = item_id
        ProposalError.__init__(
            self,
            f"Unknown item {item_id!r} in proposal group {group_id!r} in this client session.",
        )


class GroupConfirmationRequiredError(ConfirmationRequiredError):
    """A confirmation-required proposal group was executed without a handler."""

    def __init__(self, group_id: str, operations: Sequence[str]) -> None:
        self.group_id = group_id
        self.proposal_id = group_id
        self.operation = "proposal_group"
        self.operations = tuple(operations)
        ProposalError.__init__(
            self,
            f"Proposal group {group_id!r} requires an explicit confirmation handler.",
        )


class GroupConfirmationDeniedError(ConfirmationDeniedError):
    """A confirmation handler rejected a proposal group."""

    def __init__(self, group_id: str, operations: Sequence[str]) -> None:
        self.group_id = group_id
        self.proposal_id = group_id
        self.operation = "proposal_group"
        self.operations = tuple(operations)
        ProposalError.__init__(
            self,
            f"Confirmation denied for proposal group {group_id!r}.",
        )


# Descriptive aliases matching the proposal-group model names.
ProposalGroupConfirmationRequiredError = GroupConfirmationRequiredError
ProposalGroupConfirmationDeniedError = GroupConfirmationDeniedError
