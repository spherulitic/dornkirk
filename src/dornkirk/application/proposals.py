"""Session-scoped proposal lifecycle, confirmation handlers, and idempotent execution.

A :class:`ProposalClient` wraps a :class:`TournamentService` and its
:class:`OperationDispatcher`. Clients create single-operation proposals for
registered mutations, inspect structured :class:`ProposalPreview` values, and execute
the exact stored :class:`MutationPlan` using the registry's confirmation policy.

Proposals live only in the client session (no schema change). Executed proposals keep
their original :class:`ProposalExecutionResult` so repeated confirmation or execution
returns ``already_executed=True`` without applying anything again. Before commit, the
client verifies that the repository still matches the proposal's captured base state;
any intervening change raises :class:`StaleProposalError` without writes or clock reads.
After a restart, an old proposal is unknown in the new session, while an old plan
replayed against advanced state is still rejected as stale by the state version.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Protocol, runtime_checkable
from uuid import uuid4

from dornkirk.application.audit import (
    Actor,
    AuditDetails,
    AuditEntry,
    ChangeSource,
    RequestContext,
)
from dornkirk.application.errors import (
    ConfirmationDeniedError,
    ConfirmationRequiredError,
    StaleProposalError,
    StaleStateError,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
    UnknownProposalError,
)
from dornkirk.application.execution import OperationDispatcher, QueryResult
from dornkirk.application.planning import MutationPlan
from dornkirk.application.registry import ConfirmationPolicy, get_operation
from dornkirk.application.service import TournamentService
from dornkirk.domain import Tournament, TournamentId


@dataclass(frozen=True, slots=True)
class ProposalPreview:
    """Structured, side-effect-free view of a proposal before execution.

    ``base_state_version`` and ``base_tournament_id`` are ``None`` for a proposal that
    creates the first tournament in an empty repository. ``change_details`` are the
    exact structured details planned for the audit entry (before proposal identity
    metadata is appended on execution).
    """

    proposal_id: str
    operation: str
    description: str
    arguments: object
    context: RequestContext
    confirmation_policy: ConfirmationPolicy
    base_state_version: int | None
    base_tournament_id: TournamentId | None
    target_state_version: int
    change_details: AuditDetails

    def __post_init__(self) -> None:
        if not self.proposal_id.strip():
            raise ValueError("proposal id must not be empty")
        if not self.operation.strip():
            raise ValueError("preview operation must not be empty")
        if not self.description.strip():
            raise ValueError("preview description must not be empty")
        if self.target_state_version < 1:
            raise ValueError("preview target state version must be positive")
        if self.base_state_version is not None and self.base_state_version < 1:
            raise ValueError("preview base state version must be positive")

    @property
    def actor(self) -> Actor:
        """Actor bound to the proposal."""
        return self.context.actor

    @property
    def source(self) -> ChangeSource:
        """Change source bound to the proposal."""
        return self.context.source

    @property
    def is_initial(self) -> bool:
        """Whether this proposal creates the first tournament in an empty repository."""
        return self.base_state_version is None


@dataclass(frozen=True, slots=True)
class Proposal:
    """A session-scoped, single-operation proposal bound to a planned transition."""

    proposal_id: str
    operation: str
    description: str
    arguments: object
    context: RequestContext
    confirmation_policy: ConfirmationPolicy
    plan: MutationPlan
    base_tournament: Tournament | None = None

    def __post_init__(self) -> None:
        if not self.proposal_id.strip():
            raise ValueError("proposal id must not be empty")
        if not self.operation.strip():
            raise ValueError("proposal operation must not be empty")
        if self.plan.operation != self.operation:
            raise ValueError("proposal operation must match its mutation plan")
        if self.confirmation_policy is not self.plan.confirmation_policy:
            raise ValueError("proposal policy must match its mutation plan")
        if self.plan.base_state_version is None:
            if self.base_tournament is not None:
                raise ValueError("an initial proposal cannot carry a base tournament")
        elif self.base_tournament is not None and (
            self.base_tournament.state_version != self.plan.base_state_version
            or self.base_tournament.id != self.plan.base_tournament_id
        ):
            raise ValueError("proposal base tournament must match its mutation plan")

    @property
    def actor(self) -> Actor:
        """Actor bound to the proposal."""
        return self.context.actor

    @property
    def source(self) -> ChangeSource:
        """Change source bound to the proposal."""
        return self.context.source

    @property
    def base_state_version(self) -> int | None:
        """Repository state version the proposal was prepared against."""
        return self.plan.base_state_version

    @property
    def base_tournament_id(self) -> TournamentId | None:
        """Tournament identity the proposal was prepared against."""
        return self.plan.base_tournament_id

    @property
    def target_state_version(self) -> int:
        """State version the planned transition would produce."""
        return self.plan.target_state_version

    @property
    def change_details(self) -> AuditDetails:
        """Structured change details planned for the proposal."""
        return self.plan.details

    @property
    def preview(self) -> ProposalPreview:
        """Return the structured preview for this proposal."""
        return ProposalPreview(
            proposal_id=self.proposal_id,
            operation=self.operation,
            description=self.description,
            arguments=self.arguments,
            context=self.context,
            confirmation_policy=self.confirmation_policy,
            base_state_version=self.plan.base_state_version,
            base_tournament_id=self.plan.base_tournament_id,
            target_state_version=self.plan.target_state_version,
            change_details=self.plan.details,
        )


@dataclass(frozen=True, slots=True)
class ProposalExecutionResult:
    """Outcome of confirming/executing a proposal, including idempotent repeats."""

    proposal_id: str
    operation: str
    tournament: Tournament
    state_version: int
    already_executed: bool
    audit_entry: AuditEntry | None = None

    def __post_init__(self) -> None:
        if not self.proposal_id.strip():
            raise ValueError("proposal id must not be empty")
        if not self.operation.strip():
            raise ValueError("result operation must not be empty")
        if self.state_version != self.tournament.state_version:
            raise ValueError("result state version must match the resulting tournament")

    @property
    def version(self) -> int:
        """Alias for :attr:`state_version`."""
        return self.state_version


class ConfirmationDecision(StrEnum):
    """Typed approve/deny decision returned by a confirmation handler."""

    APPROVE = "approve"
    DENY = "deny"


@runtime_checkable
class ConfirmationHandler(Protocol):
    """Client-supplied confirmation policy handler."""

    def confirm(self, preview: ProposalPreview) -> ConfirmationDecision: ...


class AutoConfirmHandler:
    """Handler that approves every preview.

    This is the runner-facing mechanism for automated clients using
    ``ChangeSource.AUTOMATED``; it has no UI or LLM dependency.
    """

    def confirm(self, preview: ProposalPreview) -> ConfirmationDecision:
        del preview
        return ConfirmationDecision.APPROVE


AlwaysConfirmHandler = AutoConfirmHandler


class DenyConfirmationHandler:
    """Handler that rejects every preview without applying changes."""

    def confirm(self, preview: ProposalPreview) -> ConfirmationDecision:
        del preview
        return ConfirmationDecision.DENY


type ProposalIdFactory = Callable[[], str]


def _default_proposal_id() -> str:
    return str(uuid4())


def _proposal_metadata(plan_details: AuditDetails, proposal_id: str) -> AuditDetails:
    occupied = {key for key, _ in plan_details}
    key = "proposal_id"
    if key in occupied:
        suffix = 2
        while f"proposal_id_{suffix}" in occupied:
            suffix += 1
        key = f"proposal_id_{suffix}"
    return ((key, proposal_id),)


class ProposalClient:
    """Create, preview, confirm, and execute single-operation proposals.

    The client is built on the registry-backed :class:`OperationDispatcher` and keeps
    proposals and execution records in memory for this session only. ``query`` remains
    side-effect-free and available alongside proposals.
    """

    def __init__(
        self,
        service: TournamentService,
        *,
        proposal_id_factory: ProposalIdFactory | None = None,
    ) -> None:
        self._service = service
        self._dispatcher = OperationDispatcher(service)
        self._proposal_id_factory: ProposalIdFactory = (
            _default_proposal_id if proposal_id_factory is None else proposal_id_factory
        )
        self._proposals: dict[str, Proposal] = {}
        self._executions: dict[str, ProposalExecutionResult] = {}
        self._order: list[str] = []

    def _next_proposal_id(self) -> str:
        raw = self._proposal_id_factory()
        if not isinstance(raw, str):
            raise TypeError("proposal_id_factory must return a string")
        proposal_id = raw.strip()
        if not proposal_id:
            raise ValueError("proposal_id_factory returned an empty proposal id")
        if proposal_id in self._proposals:
            raise ValueError(f"duplicate proposal id: {proposal_id!r}")
        return proposal_id

    def _current_tournament(self) -> Tournament | None:
        try:
            return self._service.get_tournament()
        except TournamentNotFoundError:
            return None

    def create_proposal(
        self,
        operation: str,
        arguments: object,
        *,
        context: RequestContext,
    ) -> Proposal:
        """Plan one registered mutation and store it as a proposal.

        Creation is side-effect-free: it does not write the repository or audit history,
        increment versions, or read the clock.
        """
        base = self._current_tournament()
        plan = self._dispatcher.preview(operation, arguments)
        entry = get_operation(operation)
        proposal_id = self._next_proposal_id()
        proposal = Proposal(
            proposal_id=proposal_id,
            operation=entry.name,
            description=entry.description,
            arguments=arguments,
            context=context,
            confirmation_policy=entry.confirmation_policy,
            plan=plan,
            base_tournament=None if plan.is_initial else base,
        )
        self._proposals[proposal_id] = proposal
        self._order.append(proposal_id)
        return proposal

    # A shorter synonym for callers that prefer proposal-oriented naming.
    propose = create_proposal

    def get_proposal(self, proposal_id: str) -> Proposal:
        """Return one stored proposal, raising UnknownProposalError when absent."""
        try:
            return self._proposals[proposal_id]
        except KeyError:
            raise UnknownProposalError(proposal_id) from None

    def list_proposals(self) -> tuple[Proposal, ...]:
        """Return proposals in creation order for this session."""
        return tuple(self._proposals[proposal_id] for proposal_id in self._order)

    def preview(self, proposal_id: str) -> ProposalPreview:
        """Return the structured preview of a stored proposal."""
        return self.get_proposal(proposal_id).preview

    preview_proposal = preview

    def query(self, operation: str, arguments: object) -> QueryResult:
        """Dispatch a registered query without side effects."""
        return self._dispatcher.query(operation, arguments)

    def _stale_error(
        self,
        proposal: Proposal,
        current: Tournament | None,
    ) -> StaleProposalError:
        return StaleProposalError(
            proposal.proposal_id,
            proposal.operation,
            base_state_version=proposal.plan.base_state_version,
            current_state_version=None if current is None else current.state_version,
            base_tournament_id=proposal.plan.base_tournament_id,
            current_tournament_id=None if current is None else current.id,
        )

    def _ensure_fresh(self, proposal: Proposal) -> None:
        current = self._current_tournament()
        plan = proposal.plan
        if plan.base_state_version is None:
            if current is not None:
                raise self._stale_error(proposal, current)
            return
        if current is None:
            raise self._stale_error(proposal, None)
        if current.state_version != plan.base_state_version or (
            plan.base_tournament_id is not None and current.id != plan.base_tournament_id
        ):
            raise self._stale_error(proposal, current)
        if proposal.base_tournament is not None and current != proposal.base_tournament:
            raise self._stale_error(proposal, current)

    def execute(
        self,
        proposal_id: str,
        *,
        handler: ConfirmationHandler | None = None,
    ) -> ProposalExecutionResult:
        """Enforce confirmation policy and execute the exact stored plan.

        Already-completed proposals return ``already_executed=True`` with the original
        recorded tournament/version before any confirmation handler is invoked. Stale
        proposals raise :class:`StaleProposalError`. ``ConfirmationPolicy.NONE``
        proposals never invoke a handler even when one is supplied; ``CONFIRM`` proposals
        require an approving handler or raise a typed confirmation error.
        """
        recorded = self._executions.get(proposal_id)
        if recorded is not None:
            return replace(recorded, already_executed=True)

        proposal = self.get_proposal(proposal_id)
        self._ensure_fresh(proposal)

        if proposal.confirmation_policy is ConfirmationPolicy.CONFIRM:
            if handler is None:
                raise ConfirmationRequiredError(proposal.proposal_id, proposal.operation)
            decision = handler.confirm(proposal.preview)
            if decision is ConfirmationDecision.DENY:
                raise ConfirmationDeniedError(proposal.proposal_id, proposal.operation)
            if decision is not ConfirmationDecision.APPROVE:
                raise TypeError(
                    "confirmation handler must return ConfirmationDecision.APPROVE "
                    "or ConfirmationDecision.DENY"
                )

        metadata = _proposal_metadata(proposal.plan.details, proposal.proposal_id)
        try:
            tournament = self._dispatcher.apply(
                proposal.plan,
                proposal.context,
                extra_details=metadata,
            )
        except StaleStateError as error:
            current = self._current_tournament()
            raise self._stale_error(proposal, current) from error
        except TournamentAlreadyExistsError as error:
            current = self._current_tournament()
            raise self._stale_error(proposal, current) from error

        history = self._service.audit_history()
        audit_entry = history[-1] if history else None
        result = ProposalExecutionResult(
            proposal_id=proposal.proposal_id,
            operation=proposal.operation,
            tournament=tournament,
            state_version=tournament.state_version,
            already_executed=False,
            audit_entry=audit_entry,
        )
        self._executions[proposal.proposal_id] = result
        return result

    def confirm(
        self,
        proposal_id: str,
        *,
        handler: ConfirmationHandler | None = None,
    ) -> ProposalExecutionResult:
        """Confirm according to policy and execute the proposal."""
        return self.execute(proposal_id, handler=handler)

    def run(
        self,
        operation: str,
        arguments: object,
        *,
        context: RequestContext,
        handler: ConfirmationHandler | None = None,
    ) -> ProposalExecutionResult:
        """Create a proposal and immediately confirm/execute it."""
        proposal = self.create_proposal(operation, arguments, context=context)
        return self.execute(proposal.proposal_id, handler=handler)


__all__ = [
    "AlwaysConfirmHandler",
    "AutoConfirmHandler",
    "ConfirmationDecision",
    "ConfirmationHandler",
    "DenyConfirmationHandler",
    "Proposal",
    "ProposalClient",
    "ProposalExecutionResult",
    "ProposalIdFactory",
    "ProposalPreview",
]
