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

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from enum import StrEnum
from types import MappingProxyType
from typing import Protocol, cast, runtime_checkable
from uuid import uuid4

from dornkirk.application.audit import (
    Actor,
    AuditDetails,
    AuditEntry,
    ChangeSource,
    RequestContext,
)
from dornkirk.application.errors import (
    ApplicationError,
    ConfirmationDeniedError,
    ConfirmationRequiredError,
    GroupConfirmationDeniedError,
    GroupConfirmationRequiredError,
    InvalidOperationInputError,
    PairingError,
    RepositoryInvariantError,
    StaleProposalError,
    StaleStateError,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
    UnknownGroupItemError,
    UnknownOperationError,
    UnknownProposalError,
    UnknownProposalGroupError,
)
from dornkirk.application.execution import OperationDispatcher, QueryResult
from dornkirk.application.planning import MutationPlan
from dornkirk.application.registry import ConfirmationPolicy, ErrorCategory, get_operation
from dornkirk.application.service import TournamentService
from dornkirk.domain import (
    BoardNotFoundError,
    DivisionId,
    DivisionNotFoundError,
    DomainError,
    PlayerId,
    PlayerNotFoundError,
    RoundNotFoundError,
    Tournament,
    TournamentId,
)
from dornkirk.pairing import Diagnostic
from dornkirk.rules import RulesError
from dornkirk.tournament_plan import PlanError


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


type GroupIdFactory = Callable[[], str]
type ProposalGroupFailureContextValue = str | int | float | bool | tuple[str, ...] | None


@dataclass(frozen=True, slots=True)
class OperationRequest:
    """One ordered candidate operation supplied to a sequential proposal group.

    ``operation`` is a stable registry operation name and ``arguments`` is the
    typed registry input object (or malformed input, which is reported as a
    structured per-item planning failure rather than aborting the whole group).
    """

    operation: str
    arguments: object


def _empty_group_failure_context() -> Mapping[str, ProposalGroupFailureContextValue]:
    return MappingProxyType({})


def _failure_context_value(value: object) -> ProposalGroupFailureContextValue:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (tuple, list)):
        return tuple(str(item) for item in value)
    if isinstance(value, (TournamentId, DivisionId, PlayerId)):
        return str(value)
    if hasattr(value, "value") and isinstance(value.value, str):
        return str(value.value)
    return str(value)


def _classify_proposal_error(error: Exception, operation: str) -> ErrorCategory:
    if isinstance(error, UnknownOperationError):
        return ErrorCategory.UNKNOWN_OPERATION
    try:
        entry = get_operation(operation)
    except UnknownOperationError:
        entry = None
    if entry is not None:
        for shape in entry.error_shapes:
            if isinstance(error, shape.error_type):
                return shape.category
    if isinstance(error, InvalidOperationInputError):
        return ErrorCategory.INVALID_INPUT
    if isinstance(error, PairingError):
        return ErrorCategory.PAIRING
    if isinstance(
        error,
        (StaleProposalError, StaleStateError, TournamentAlreadyExistsError),
    ):
        return ErrorCategory.STATE_CONFLICT
    if isinstance(error, RepositoryInvariantError):
        return ErrorCategory.REPOSITORY_INVARIANT
    if isinstance(error, PlanError):
        return ErrorCategory.PLAN
    if isinstance(error, RulesError):
        return ErrorCategory.RULES
    if isinstance(
        error,
        (
            TournamentNotFoundError,
            DivisionNotFoundError,
            PlayerNotFoundError,
            RoundNotFoundError,
            BoardNotFoundError,
        ),
    ):
        return ErrorCategory.NOT_FOUND
    if isinstance(error, DomainError):
        return ErrorCategory.DOMAIN_RULE
    return ErrorCategory.DOMAIN_RULE


@dataclass(frozen=True, slots=True)
class ProposalGroupItemFailure:
    """Structured planning or execution failure for one rejected group candidate.

    The original typed exception is retained in :attr:`error` (excluded from
    equality/repr), while ``error_type``, ``error_category``, ``message``,
    ``field``, ``diagnostics`` and structured ``context`` are safe to inspect or
    pass to a presentational layer without flattening domain or pairing errors
    into plain strings.
    """

    index: int
    operation: str
    arguments: object
    error_type: str
    error_category: ErrorCategory
    message: str
    field: str | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    context: Mapping[str, ProposalGroupFailureContextValue] = dataclass_field(
        default_factory=_empty_group_failure_context
    )
    error: Exception | None = dataclass_field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ValueError("failure index must not be negative")
        if not self.message.strip():
            raise ValueError("failure message must not be empty")
        frozen = {key: self.context[key] for key in sorted(self.context)}
        object.__setattr__(self, "context", MappingProxyType(frozen))

    @property
    def category(self) -> ErrorCategory:
        """Alias for :attr:`error_category`."""
        return self.error_category

    @property
    def error_name(self) -> str:
        """Short exception class name derived from :attr:`error_type`."""
        return self.error_type.rsplit(".", 1)[-1]

    @property
    def error_class(self) -> type[Exception] | None:
        """The concrete exception class when the original error is available."""
        return None if self.error is None else type(self.error)

    @property
    def details(self) -> Mapping[str, ProposalGroupFailureContextValue]:
        """Alias for the structured failure :attr:`context`."""
        return self.context


def _failure_from_exception(
    index: int,
    operation: str,
    arguments: object,
    error: Exception,
) -> ProposalGroupItemFailure:
    context: dict[str, ProposalGroupFailureContextValue] = {}
    if isinstance(error, InvalidOperationInputError):
        context["operation"] = error.operation
        context["field"] = error.field
        context["input_message"] = error.message
    for key, raw in sorted(vars(error).items()):
        if key == "diagnostics":
            continue
        converted = _failure_context_value(raw)
        if converted is not None and key not in context:
            context[key] = converted
    if isinstance(error, PairingError):
        context["diagnostic_count"] = len(error.diagnostics)
    context.setdefault("operation", operation)
    diagnostics = tuple(error.diagnostics) if isinstance(error, PairingError) else ()
    raw_field = getattr(error, "field", None)
    if isinstance(raw_field, str):
        field_name: str | None = raw_field
    else:
        raw_path = getattr(error, "path", None)
        field_name = raw_path if isinstance(raw_path, str) else None
    message = str(error) or type(error).__name__
    return ProposalGroupItemFailure(
        index=index,
        operation=operation,
        arguments=arguments,
        error_type=f"{type(error).__module__}.{type(error).__qualname__}",
        error_category=_classify_proposal_error(error, operation),
        message=message,
        field=field_name,
        diagnostics=diagnostics,
        context=MappingProxyType({key: context[key] for key in sorted(context)}),
        error=error,
    )


@dataclass(frozen=True, slots=True)
class ProposalGroupItem(ProposalPreview):
    """One accepted, independently executable item in a sequential group.

    It is itself a :class:`ProposalPreview` containing the item's stable
    proposal/item identity, exact :class:`MutationPlan`, projected base snapshot,
    base/target state versions, and single-operation preview fields. ``index`` is
    the candidate position in the original group request.
    """

    index: int
    plan: MutationPlan
    base_tournament: Tournament | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.index < 0:
            raise ValueError("group item index must not be negative")
        if self.plan.operation != self.operation:
            raise ValueError("group item operation must match its mutation plan")
        if self.confirmation_policy is not self.plan.confirmation_policy:
            raise ValueError("group item policy must match its mutation plan")
        if self.base_state_version != self.plan.base_state_version:
            raise ValueError("group item base version must match its mutation plan")
        if self.base_tournament_id != self.plan.base_tournament_id:
            raise ValueError("group item base tournament id must match its mutation plan")
        if self.target_state_version != self.plan.target_state_version:
            raise ValueError("group item target version must match its mutation plan")
        if self.change_details != self.plan.details:
            raise ValueError("group item change details must match its mutation plan")
        if self.plan.base_state_version is None:
            if self.base_tournament is not None:
                raise ValueError("an initial group item cannot carry a base tournament")
        elif self.base_tournament is not None and (
            self.base_tournament.state_version != self.plan.base_state_version
            or self.base_tournament.id != self.plan.base_tournament_id
        ):
            raise ValueError("group item base tournament must match its mutation plan")

    @property
    def item_id(self) -> str:
        """Stable item/proposal identity."""
        return self.proposal_id

    @property
    def target(self) -> Tournament:
        """Alias for the item plan's target snapshot."""
        return self.plan.target

    @property
    def target_tournament(self) -> Tournament:
        """The projected target snapshot for this accepted item."""
        return self.plan.target

    @property
    def preview(self) -> ProposalPreview:
        """Return the single-operation preview for this accepted item."""
        return ProposalPreview(
            proposal_id=self.proposal_id,
            operation=self.operation,
            description=self.description,
            arguments=self.arguments,
            context=self.context,
            confirmation_policy=self.confirmation_policy,
            base_state_version=self.base_state_version,
            base_tournament_id=self.base_tournament_id,
            target_state_version=self.target_state_version,
            change_details=self.change_details,
        )


@dataclass(frozen=True, slots=True)
class ProposalGroupPreview:
    """Aggregate side-effect-free preview of a sequential proposal group.

    ``items`` contains the accepted :class:`ProposalGroupItem` values (each is a
    single-operation :class:`ProposalPreview` and carries its exact plan);
    ``failures`` contains structured planning failures for rejected candidates in
    candidate order. ``target_state_version`` is the projected final version, equal
    to ``base_state_version`` when no candidates were accepted against an existing
    tournament and ``None`` only for an empty-repository group with no accepted
    items.
    """

    group_id: str
    context: RequestContext
    confirmation_policy: ConfirmationPolicy
    base_state_version: int | None
    base_tournament_id: TournamentId | None
    target_state_version: int | None
    items: tuple[ProposalGroupItem, ...]
    failures: tuple[ProposalGroupItemFailure, ...]
    target_tournament: Tournament | None = None

    def __post_init__(self) -> None:
        if not self.group_id.strip():
            raise ValueError("group id must not be empty")
        if self.base_state_version is not None and self.base_state_version < 1:
            raise ValueError("group preview base state version must be positive")
        if self.target_state_version is not None and self.target_state_version < 1:
            raise ValueError("group preview target state version must be positive")

    @property
    def actor(self) -> Actor:
        """Actor bound to the group."""
        return self.context.actor

    @property
    def source(self) -> ChangeSource:
        """Change source bound to the group."""
        return self.context.source

    @property
    def is_initial(self) -> bool:
        """Whether the group was planned against an empty repository."""
        return self.base_state_version is None

    @property
    def accepted_items(self) -> tuple[ProposalGroupItem, ...]:
        """Alias for accepted :attr:`items`."""
        return self.items

    @property
    def rejected(self) -> tuple[ProposalGroupItemFailure, ...]:
        """Alias for structured rejected candidate :attr:`failures`."""
        return self.failures

    @property
    def item_previews(self) -> tuple[ProposalPreview, ...]:
        """Plain single-operation previews for every accepted item."""
        return tuple(item.preview for item in self.items)


@dataclass(frozen=True, slots=True)
class ProposalGroup:
    """Session-scoped sequential group of independent candidate operations.

    Accepted items are planned in order against projected target snapshots and
    retain their own exact plans/identities. Rejected candidates are preserved as
    structured :class:`ProposalGroupItemFailure` values and never change the
    projected state used by following candidates. The aggregate confirmation policy
    is ``CONFIRM`` when any accepted item requires confirmation, otherwise
    ``NONE`` (including groups with no accepted items).
    """

    group_id: str
    requests: tuple[OperationRequest, ...]
    context: RequestContext
    confirmation_policy: ConfirmationPolicy
    base_state_version: int | None
    base_tournament_id: TournamentId | None
    base_tournament: Tournament | None
    target_state_version: int | None
    target_tournament: Tournament | None
    items: tuple[ProposalGroupItem, ...]
    failures: tuple[ProposalGroupItemFailure, ...]

    def __post_init__(self) -> None:
        if not self.group_id.strip():
            raise ValueError("group id must not be empty")
        if self.base_state_version is not None and self.base_state_version < 1:
            raise ValueError("group base state version must be positive")
        if self.target_state_version is not None and self.target_state_version < 1:
            raise ValueError("group target state version must be positive")
        if self.base_state_version is None:
            if self.base_tournament is not None:
                raise ValueError("an initial group cannot carry a base tournament")
            if self.base_tournament_id is not None:
                raise ValueError("an initial group cannot carry a base tournament id")
        elif self.base_tournament is not None and (
            self.base_tournament.state_version != self.base_state_version
            or self.base_tournament.id != self.base_tournament_id
        ):
            raise ValueError("group base tournament must match its base state identity")
        item_indexes = {item.index for item in self.items}
        failure_indexes = {failure.index for failure in self.failures}
        if len(item_indexes) != len(self.items):
            raise ValueError("group item indexes must be unique")
        if len(failure_indexes) != len(self.failures):
            raise ValueError("group failure indexes must be unique")
        if item_indexes & failure_indexes:
            raise ValueError("a group candidate cannot be both accepted and rejected")

    @property
    def actor(self) -> Actor:
        """Actor bound to the group."""
        return self.context.actor

    @property
    def source(self) -> ChangeSource:
        """Change source bound to the group."""
        return self.context.source

    @property
    def is_initial(self) -> bool:
        """Whether the group was planned against an empty repository."""
        return self.base_state_version is None

    @property
    def accepted_items(self) -> tuple[ProposalGroupItem, ...]:
        """Alias for accepted :attr:`items`."""
        return self.items

    @property
    def candidates(self) -> tuple[OperationRequest, ...]:
        """Alias for the ordered candidate :attr:`requests`."""
        return self.requests

    @property
    def rejected(self) -> tuple[ProposalGroupItemFailure, ...]:
        """Alias for structured rejected candidate :attr:`failures`."""
        return self.failures

    @property
    def preview(self) -> ProposalGroupPreview:
        """Return the aggregate structured preview for this group."""
        return ProposalGroupPreview(
            group_id=self.group_id,
            context=self.context,
            confirmation_policy=self.confirmation_policy,
            base_state_version=self.base_state_version,
            base_tournament_id=self.base_tournament_id,
            target_state_version=self.target_state_version,
            items=self.items,
            failures=self.failures,
            target_tournament=self.target_tournament,
        )


class ProposalGroupItemExecutionStatus(StrEnum):
    """Per-item outcome of executing/confirming a proposal group."""

    EXECUTED = "executed"
    ALREADY_EXECUTED = "already_executed"
    STALE = "stale"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ProposalGroupItemExecutionResult:
    """Outcome for one accepted group item during execution.

    A committed item exposes its resulting snapshot, state version, and audit
    entry; repeated execution reports ``ALREADY_EXECUTED`` with the original
    recorded outcome and ``already_executed=True``. Stale or failed items expose a
    structured :class:`ProposalGroupItemFailure` and no resulting tournament.
    """

    index: int
    proposal_id: str
    operation: str
    status: ProposalGroupItemExecutionStatus
    tournament: Tournament | None
    state_version: int | None
    already_executed: bool
    audit_entry: AuditEntry | None = None
    failure: ProposalGroupItemFailure | None = None
    group_id: str | None = None

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ValueError("group item result index must not be negative")
        if not self.proposal_id.strip():
            raise ValueError("group item result proposal id must not be empty")
        if not self.operation.strip():
            raise ValueError("group item result operation must not be empty")
        succeeded = self.status in (
            ProposalGroupItemExecutionStatus.EXECUTED,
            ProposalGroupItemExecutionStatus.ALREADY_EXECUTED,
        )
        if succeeded:
            if self.tournament is None or self.state_version is None:
                raise ValueError("executed item result requires a resulting tournament")
            if self.state_version != self.tournament.state_version:
                raise ValueError("item result state version must match its tournament")
            if self.failure is not None:
                raise ValueError("executed item result cannot carry a failure")
            expected_already = self.status is ProposalGroupItemExecutionStatus.ALREADY_EXECUTED
            if self.already_executed is not expected_already:
                raise ValueError("item already_executed flag must match its status")
        else:
            if self.failure is None:
                raise ValueError("stale/failed item result requires a structured failure")
            if self.tournament is not None or self.state_version is not None:
                raise ValueError("stale/failed item result cannot carry a tournament")
            if self.already_executed:
                raise ValueError("stale/failed item result cannot be already executed")

    @property
    def item_id(self) -> str:
        """Alias for the item's stable proposal identity."""
        return self.proposal_id

    @property
    def version(self) -> int | None:
        """Alias for :attr:`state_version`."""
        return self.state_version

    @property
    def ok(self) -> bool:
        """Whether the item committed (now or in an earlier execution)."""
        return self.failure is None and self.status in (
            ProposalGroupItemExecutionStatus.EXECUTED,
            ProposalGroupItemExecutionStatus.ALREADY_EXECUTED,
        )

    @property
    def succeeded(self) -> bool:
        """Alias for :attr:`ok`."""
        return self.ok

    @property
    def stale(self) -> bool:
        """Whether the item was rejected as stale without writes."""
        return self.status is ProposalGroupItemExecutionStatus.STALE

    @property
    def failed(self) -> bool:
        """Whether the item failed at execution."""
        return self.status is ProposalGroupItemExecutionStatus.FAILED

    @property
    def error(self) -> ProposalGroupItemFailure | None:
        """Alias for structured :attr:`failure`."""
        return self.failure


ProposalGroupItemResult = ProposalGroupItemExecutionResult


@dataclass(frozen=True, slots=True)
class ProposalGroupExecutionResult:
    """Outcome of confirming/executing a sequential proposal group.

    Partial success is intentional: each accepted item is atomic and independent,
    and no group-level rollback is attempted. ``items`` always has one result per
    accepted item in order, including repeated already-executed outcomes. Planning
    failures from group creation are preserved in ``planning_failures`` and are
    also included by :attr:`failures` alongside execution failures.
    """

    group_id: str
    context: RequestContext
    confirmation_policy: ConfirmationPolicy
    items: tuple[ProposalGroupItemExecutionResult, ...]
    planning_failures: tuple[ProposalGroupItemFailure, ...] = ()
    tournament: Tournament | None = None
    already_executed: bool = False

    def __post_init__(self) -> None:
        if not self.group_id.strip():
            raise ValueError("group execution result id must not be empty")

    @property
    def actor(self) -> Actor:
        """Actor bound to the group."""
        return self.context.actor

    @property
    def source(self) -> ChangeSource:
        """Change source bound to the group."""
        return self.context.source

    @property
    def item_results(self) -> tuple[ProposalGroupItemExecutionResult, ...]:
        """Alias for per-item execution :attr:`items`."""
        return self.items

    @property
    def state_version(self) -> int | None:
        """State version of the resulting group tournament, when one exists."""
        return None if self.tournament is None else self.tournament.state_version

    @property
    def version(self) -> int | None:
        """Alias for :attr:`state_version`."""
        return self.state_version

    @property
    def execution_failures(self) -> tuple[ProposalGroupItemFailure, ...]:
        """Structured failures for accepted items that were stale or failed."""
        return tuple(item.failure for item in self.items if item.failure is not None)

    @property
    def failures(self) -> tuple[ProposalGroupItemFailure, ...]:
        """Planning plus accepted-item execution failures in candidate order."""
        combined = list(self.planning_failures)
        combined.extend(self.execution_failures)
        combined.sort(key=lambda failure: failure.index)
        return tuple(combined)

    @property
    def ok(self) -> bool:
        """Whether every accepted item committed and no candidate failed planning."""
        return not self.failures and all(item.ok for item in self.items)


class ConfirmationDecision(StrEnum):
    """Typed approve/deny decision returned by a confirmation handler."""

    APPROVE = "approve"
    DENY = "deny"


@runtime_checkable
class ConfirmationHandler(Protocol):
    """Client-supplied confirmation policy handler."""

    def confirm(self, preview: ProposalPreview) -> ConfirmationDecision: ...


@runtime_checkable
class GroupConfirmationHandler(Protocol):
    """Client-supplied confirmation handler receiving one group preview."""

    def confirm(self, preview: ProposalGroupPreview) -> ConfirmationDecision: ...


ProposalGroupConfirmationHandler = GroupConfirmationHandler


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
        group_id_factory: GroupIdFactory | None = None,
    ) -> None:
        self._service = service
        self._dispatcher = OperationDispatcher(service)
        self._proposal_id_factory: ProposalIdFactory = (
            _default_proposal_id if proposal_id_factory is None else proposal_id_factory
        )
        if group_id_factory is not None:
            self._group_id_factory: GroupIdFactory = group_id_factory
        elif proposal_id_factory is not None:
            self._group_id_factory = proposal_id_factory
        else:
            self._group_id_factory = _default_proposal_id
        self._proposals: dict[str, Proposal] = {}
        self._executions: dict[str, ProposalExecutionResult] = {}
        self._order: list[str] = []
        self._groups: dict[str, ProposalGroup] = {}
        self._group_order: list[str] = []
        self._group_items_by_id: dict[str, tuple[str, ProposalGroupItem]] = {}
        self._group_item_executions: dict[str, dict[int, ProposalGroupItemExecutionResult]] = {}
        self._group_empty_executed: set[str] = set()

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

    def _next_item_proposal_id(self) -> str:
        raw = self._proposal_id_factory()
        if not isinstance(raw, str):
            raise TypeError("proposal_id_factory must return a string")
        proposal_id = raw.strip()
        if not proposal_id:
            raise ValueError("proposal_id_factory returned an empty proposal id")
        if proposal_id in self._proposals or proposal_id in self._group_items_by_id:
            raise ValueError(f"duplicate proposal id: {proposal_id!r}")
        return proposal_id

    def _next_group_id(self) -> str:
        raw = self._group_id_factory()
        if not isinstance(raw, str):
            raise TypeError("group_id_factory must return a string")
        group_id = raw.strip()
        if not group_id:
            raise ValueError("group_id_factory returned an empty group id")
        if group_id in self._groups:
            raise ValueError(f"duplicate group id: {group_id!r}")
        return group_id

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

    def get_proposal_execution(self, proposal_id: str) -> ProposalExecutionResult | None:
        """Return the recorded execution for a stored proposal, or ``None`` if pending.

        Read-only session query: no writes, audit entries, version changes, or clock
        reads. Unknown proposal IDs still raise :class:`UnknownProposalError`.
        """
        self.get_proposal(proposal_id)
        return self._executions.get(proposal_id)

    def is_proposal_executed(self, proposal_id: str) -> bool:
        """Whether a stored proposal already has a recorded execution outcome."""
        return self.get_proposal_execution(proposal_id) is not None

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

    # ------------------------------------------------------------------
    # Sequential proposal groups for independent operations (E7.1)
    # ------------------------------------------------------------------

    def create_group(
        self,
        operations: Sequence[OperationRequest] | Sequence[tuple[str, object]] | None = None,
        *,
        context: RequestContext,
        requests: Sequence[OperationRequest] | Sequence[tuple[str, object]] | None = None,
    ) -> ProposalGroup:
        """Plan an ordered group of independent operations sequentially.

        Each candidate is validated and planned against the projected target
        snapshot of the last accepted item, not the original repository state.
        Planning is side-effect-free: it does not write repository/audit state,
        increment persistent versions, or read the clock. Generated domain IDs and
        accepted item proposal IDs are allocated once and captured in the exact
        plans; execution never re-plans or reallocates them.

        Invalid arguments, unknown/query operations, domain preconditions, and
        pairing failures are captured as structured per-item
        :class:`ProposalGroupItemFailure` values without changing the projected
        state or aborting unrelated candidates. Unexpected programming exceptions
        propagate rather than being silently swallowed. The aggregate confirmation
        policy is ``CONFIRM`` iff any accepted item requires confirmation;
        empty-accepted groups use ``NONE``.
        """
        if operations is not None and requests is not None:
            raise TypeError("pass either operations or requests, not both")
        raw_candidates = requests if requests is not None else operations
        candidates: list[OperationRequest] = []
        for raw in () if raw_candidates is None else raw_candidates:
            if isinstance(raw, OperationRequest):
                candidates.append(raw)
            elif isinstance(raw, tuple) and len(raw) == 2:
                operation, arguments = raw
                candidates.append(OperationRequest(operation=operation, arguments=arguments))
            else:
                raise TypeError(
                    "group candidates must be OperationRequest values or "
                    "(operation, arguments) pairs"
                )

        base = self._current_tournament()
        projected = base
        group_id = self._next_group_id()
        accepted: list[ProposalGroupItem] = []
        failures: list[ProposalGroupItemFailure] = []
        for index, request in enumerate(candidates):
            try:
                plan = self._dispatcher.preview_against(
                    request.operation,
                    request.arguments,
                    base=projected,
                )
            except (ApplicationError, DomainError, PlanError, RulesError) as error:
                failures.append(
                    _failure_from_exception(
                        index,
                        request.operation,
                        request.arguments,
                        error,
                    )
                )
                continue
            entry = get_operation(request.operation)
            proposal_id = self._next_item_proposal_id()
            item = ProposalGroupItem(
                proposal_id=proposal_id,
                operation=entry.name,
                description=entry.description,
                arguments=request.arguments,
                context=context,
                confirmation_policy=plan.confirmation_policy,
                base_state_version=plan.base_state_version,
                base_tournament_id=plan.base_tournament_id,
                target_state_version=plan.target_state_version,
                change_details=plan.details,
                index=index,
                plan=plan,
                base_tournament=None if plan.is_initial else projected,
            )
            accepted.append(item)
            projected = plan.target

        policy = (
            ConfirmationPolicy.CONFIRM
            if any(item.confirmation_policy is ConfirmationPolicy.CONFIRM for item in accepted)
            else ConfirmationPolicy.NONE
        )
        group = ProposalGroup(
            group_id=group_id,
            requests=tuple(candidates),
            context=context,
            confirmation_policy=policy,
            base_state_version=None if base is None else base.state_version,
            base_tournament_id=None if base is None else base.id,
            base_tournament=base,
            target_state_version=None if projected is None else projected.state_version,
            target_tournament=projected,
            items=tuple(accepted),
            failures=tuple(failures),
        )
        self._groups[group_id] = group
        self._group_order.append(group_id)
        for item in accepted:
            self._group_items_by_id[item.proposal_id] = (group_id, item)
        return group

    propose_group = create_group

    def get_group(self, group_id: str) -> ProposalGroup:
        """Return one stored proposal group or raise a typed unknown-group error."""
        try:
            return self._groups[group_id]
        except KeyError:
            raise UnknownProposalGroupError(group_id) from None

    get_proposal_group = get_group

    def list_groups(self) -> tuple[ProposalGroup, ...]:
        """Return proposal groups in creation order for this session."""
        return tuple(self._groups[group_id] for group_id in self._group_order)

    list_proposal_groups = list_groups

    def preview_group(self, group_id: str) -> ProposalGroupPreview:
        """Return the aggregate structured preview of a stored proposal group."""
        return self.get_group(group_id).preview

    preview_proposal_group = preview_group

    def get_group_item_executions(
        self,
        group_id: str,
    ) -> tuple[ProposalGroupItemExecutionResult, ...]:
        """Return recorded successful item executions for a stored group in item order.

        Read-only session inspection used by UIs to render partial group progress.
        Stale/failed items are not recorded as completed and therefore remain absent
        from this tuple; unknown IDs raise :class:`UnknownProposalGroupError`.
        """
        group = self.get_group(group_id)
        recorded = self._group_item_executions.get(group_id, {})
        return tuple(recorded[item.index] for item in group.items if item.index in recorded)

    def is_group_executed(self, group_id: str) -> bool:
        """Whether every accepted item (or the empty group marker) has completed."""
        group = self.get_group(group_id)
        if not group.items:
            return group_id in self._group_empty_executed
        recorded = self._group_item_executions.get(group_id, {})
        return all(item.index in recorded for item in group.items)

    def get_group_item(
        self,
        group_id: str,
        item_id: str | None = None,
    ) -> ProposalGroupItem:
        """Return one accepted item by group/item identity or global item identity.

        With both arguments, an unknown group raises :class:`UnknownProposalGroupError`
        and an unknown item raises :class:`UnknownGroupItemError`. With a single
        argument, the value is looked up as a session-wide accepted item/proposal ID.
        """
        if item_id is None:
            found = self._group_items_by_id.get(group_id)
            if found is None:
                raise UnknownGroupItemError(group_id, group_id)
            return found[1]
        group = self.get_group(group_id)
        for item in group.items:
            if item.proposal_id == item_id:
                return item
        raise UnknownGroupItemError(group_id, item_id)

    def preview_group_item(
        self,
        group_id: str,
        item_id: str | None = None,
    ) -> ProposalPreview:
        """Return the single-operation preview for one accepted group item."""
        return self.get_group_item(group_id, item_id).preview

    def execute_group(
        self,
        group_id: str,
        *,
        handler: GroupConfirmationHandler | ConfirmationHandler | None = None,
    ) -> ProposalGroupExecutionResult:
        """Enforce group confirmation policy and execute accepted items in order.

        Each accepted item commits through the normal atomic plan-apply path with
        its own state-version increment, audit entry, proposal identity, and
        structured ``group_id``/item metadata. Partial success is intentional and
        no group rollback is attempted. Already-completed items return
        ``already_executed=True`` without being reapplied; remaining fresh items
        may still execute when their exact captured base snapshot/version matches
        the repository. Stale items are rejected as structured per-item results
        without writes or clock reads and are never silently replanned.

        ``NONE`` groups execute without invoking any supplied handler. ``CONFIRM``
        groups require an approving handler receiving the group preview once;
        denial/missing handler raise typed confirmation errors and execute nothing.
        Repeated execution after every accepted item completed skips the handler
        and returns the recorded outcomes with ``already_executed=True``.
        """
        group = self.get_group(group_id)
        recorded_map = self._group_item_executions.get(group_id, {})
        all_completed = bool(group.items) and all(
            item.index in recorded_map for item in group.items
        )
        if all_completed:
            repeated_items = tuple(
                replace(
                    recorded_map[item.index],
                    status=ProposalGroupItemExecutionStatus.ALREADY_EXECUTED,
                    already_executed=True,
                )
                for item in group.items
            )
            last_tournament = None if not repeated_items else repeated_items[-1].tournament
            return ProposalGroupExecutionResult(
                group_id=group.group_id,
                context=group.context,
                confirmation_policy=group.confirmation_policy,
                items=repeated_items,
                planning_failures=group.failures,
                tournament=last_tournament,
                already_executed=True,
            )
        if not group.items:
            already = group_id in self._group_empty_executed
            self._group_empty_executed.add(group_id)
            return ProposalGroupExecutionResult(
                group_id=group.group_id,
                context=group.context,
                confirmation_policy=group.confirmation_policy,
                items=(),
                planning_failures=group.failures,
                tournament=self._current_tournament(),
                already_executed=already,
            )

        if group.confirmation_policy is ConfirmationPolicy.CONFIRM:
            operations = tuple(item.operation for item in group.items)
            if handler is None:
                raise GroupConfirmationRequiredError(group.group_id, operations)
            group_preview = group.preview
            confirm_fn = cast(
                Callable[[ProposalGroupPreview], ConfirmationDecision],
                handler.confirm,
            )
            decision = confirm_fn(group_preview)
            if decision is ConfirmationDecision.DENY:
                raise GroupConfirmationDeniedError(group.group_id, operations)
            if decision is not ConfirmationDecision.APPROVE:
                raise TypeError(
                    "confirmation handler must return ConfirmationDecision.APPROVE "
                    "or ConfirmationDecision.DENY"
                )

        recorded_map = self._group_item_executions.setdefault(group_id, {})
        item_results: list[ProposalGroupItemExecutionResult] = []
        for item in group.items:
            prior = recorded_map.get(item.index)
            if prior is not None:
                item_results.append(
                    replace(
                        prior,
                        status=ProposalGroupItemExecutionStatus.ALREADY_EXECUTED,
                        already_executed=True,
                    )
                )
                continue
            current = self._current_tournament()
            if not _group_item_is_fresh(item, current):
                stale_error = _group_item_stale_error(item, current)
                failure = _failure_from_exception(
                    item.index,
                    item.operation,
                    item.arguments,
                    stale_error,
                )
                item_results.append(
                    _failed_group_item_result(
                        group,
                        item,
                        ProposalGroupItemExecutionStatus.STALE,
                        failure,
                    )
                )
                continue
            metadata = _group_item_metadata(
                item.plan.details,
                item.proposal_id,
                group.group_id,
                item.index,
            )
            try:
                tournament = self._dispatcher.apply(
                    item.plan,
                    item.context,
                    extra_details=metadata,
                )
            except (StaleStateError, TournamentAlreadyExistsError):
                current_after = self._current_tournament()
                stale_error = _group_item_stale_error(item, current_after)
                failure = _failure_from_exception(
                    item.index,
                    item.operation,
                    item.arguments,
                    stale_error,
                )
                item_results.append(
                    _failed_group_item_result(
                        group,
                        item,
                        ProposalGroupItemExecutionStatus.STALE,
                        failure,
                    )
                )
                continue
            except (ApplicationError, DomainError, PlanError, RulesError) as error:
                failure = _failure_from_exception(
                    item.index,
                    item.operation,
                    item.arguments,
                    error,
                )
                item_results.append(
                    _failed_group_item_result(
                        group,
                        item,
                        ProposalGroupItemExecutionStatus.FAILED,
                        failure,
                    )
                )
                continue
            history = self._service.audit_history()
            audit_entry = history[-1] if history else None
            item_result = ProposalGroupItemExecutionResult(
                index=item.index,
                proposal_id=item.proposal_id,
                operation=item.operation,
                status=ProposalGroupItemExecutionStatus.EXECUTED,
                tournament=tournament,
                state_version=tournament.state_version,
                already_executed=False,
                audit_entry=audit_entry,
                failure=None,
                group_id=group.group_id,
            )
            recorded_map[item.index] = item_result
            item_results.append(item_result)

        return ProposalGroupExecutionResult(
            group_id=group.group_id,
            context=group.context,
            confirmation_policy=group.confirmation_policy,
            items=tuple(item_results),
            planning_failures=group.failures,
            tournament=self._current_tournament(),
            already_executed=False,
        )

    confirm_group = execute_group

    def run_group(
        self,
        operations: Sequence[OperationRequest] | Sequence[tuple[str, object]] | None = None,
        *,
        context: RequestContext,
        handler: GroupConfirmationHandler | ConfirmationHandler | None = None,
        requests: Sequence[OperationRequest] | Sequence[tuple[str, object]] | None = None,
    ) -> ProposalGroupExecutionResult:
        """Create a sequential group and immediately confirm/execute it."""
        group = self.create_group(operations, context=context, requests=requests)
        return self.execute_group(group.group_id, handler=handler)


def _group_item_stale_error(
    item: ProposalGroupItem,
    current: Tournament | None,
) -> StaleProposalError:
    return StaleProposalError(
        item.proposal_id,
        item.operation,
        base_state_version=item.plan.base_state_version,
        current_state_version=None if current is None else current.state_version,
        base_tournament_id=item.plan.base_tournament_id,
        current_tournament_id=None if current is None else current.id,
    )


def _group_item_is_fresh(item: ProposalGroupItem, current: Tournament | None) -> bool:
    plan = item.plan
    if plan.base_state_version is None:
        return current is None
    if current is None:
        return False
    if current.state_version != plan.base_state_version:
        return False
    if plan.base_tournament_id is not None and current.id != plan.base_tournament_id:
        return False
    return item.base_tournament is None or current == item.base_tournament


def _group_item_metadata(
    plan_details: AuditDetails,
    proposal_id: str,
    group_id: str,
    item_index: int,
) -> AuditDetails:
    occupied = {key for key, _ in plan_details}
    entries: list[tuple[str, str | int]] = []
    for preferred, value in (
        ("proposal_id", proposal_id),
        ("group_id", group_id),
        ("group_item_index", item_index),
        ("item_index", item_index),
    ):
        key = preferred
        if key in occupied:
            suffix = 2
            while f"{preferred}_{suffix}" in occupied:
                suffix += 1
            key = f"{preferred}_{suffix}"
        occupied.add(key)
        entries.append((key, value))
    return tuple(entries)


def _failed_group_item_result(
    group: ProposalGroup,
    item: ProposalGroupItem,
    status: ProposalGroupItemExecutionStatus,
    failure: ProposalGroupItemFailure,
) -> ProposalGroupItemExecutionResult:
    return ProposalGroupItemExecutionResult(
        index=item.index,
        proposal_id=item.proposal_id,
        operation=item.operation,
        status=status,
        tournament=None,
        state_version=None,
        already_executed=False,
        audit_entry=None,
        failure=failure,
        group_id=group.group_id,
    )


__all__ = [
    "AlwaysConfirmHandler",
    "AutoConfirmHandler",
    "ConfirmationDecision",
    "ConfirmationHandler",
    "DenyConfirmationHandler",
    "GroupConfirmationHandler",
    "GroupIdFactory",
    "OperationRequest",
    "Proposal",
    "ProposalClient",
    "ProposalExecutionResult",
    "ProposalGroup",
    "ProposalGroupConfirmationHandler",
    "ProposalGroupExecutionResult",
    "ProposalGroupFailureContextValue",
    "ProposalGroupItem",
    "ProposalGroupItemExecutionResult",
    "ProposalGroupItemExecutionStatus",
    "ProposalGroupItemFailure",
    "ProposalGroupItemResult",
    "ProposalGroupPreview",
    "ProposalIdFactory",
    "ProposalPreview",
]
