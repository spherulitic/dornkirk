"""Typed registry of every public application operation and query.

Stable operation names are the public ``TournamentService`` method names. Mutation
entries additionally record the audit operation name written by that method. Every
entry exposes a frozen semantic input contract (excluding ``RequestContext`` because
callers/execution clients supply actor and source attribution), a result type, typed
precondition and error metadata, and a centrally managed confirmation policy.
"""

from collections.abc import Iterator
from dataclasses import dataclass, is_dataclass
from datetime import datetime
from enum import StrEnum

from dornkirk.application.audit import AuditEntry
from dornkirk.application.errors import (
    InvalidOperationInputError,
    PairingError,
    RepositoryInvariantError,
    StaleStateError,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
    TournamentPlanDerivationError,
    UnknownOperationError,
)
from dornkirk.application.pairing import PairingOptions
from dornkirk.application.plan import TournamentPlanView
from dornkirk.domain import (
    Board,
    BoardNotFoundError,
    CompletedGameLockedError,
    DivisionId,
    DivisionNotEmptyError,
    DivisionNotFoundError,
    DuplicateError,
    InvalidTransitionError,
    InvalidValueError,
    PlayerDetails,
    PlayerId,
    PlayerNotActiveError,
    PlayerNotFoundError,
    PlayerStatusError,
    Round,
    RoundNotFoundError,
    RoundNotReadyError,
    RoundStateError,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentNotCompletableError,
    TournamentNotInProgressError,
    TournamentNotInSetupError,
    TournamentNotReadyError,
)
from dornkirk.pairing import StrategyRef
from dornkirk.rules import DivisionStandings, UnsupportedRulesetError
from dornkirk.tournament_plan import PlanValidationError, TournamentPlan
from dornkirk.wespa import WespaPlayerRecord


class OperationKind(StrEnum):
    """Whether a registered operation reads or changes tournament state."""

    QUERY = "query"
    MUTATION = "mutation"


class ConfirmationPolicy(StrEnum):
    """Whether a client should ask a human to confirm an operation first."""

    NONE = "none"
    CONFIRM = "confirm"


class ErrorCategory(StrEnum):
    """Stable classification of a typed failure mode exposed by the application."""

    UNKNOWN_OPERATION = "unknown_operation"
    INVALID_INPUT = "invalid_input"
    AMBIGUOUS_REFERENCE = "ambiguous_reference"
    REFERENCE_NOT_FOUND = "reference_not_found"
    NOT_FOUND = "not_found"
    DOMAIN_RULE = "domain_rule"
    STATE_CONFLICT = "state_conflict"
    REPOSITORY_INVARIANT = "repository_invariant"
    PAIRING = "pairing"
    RULES = "rules"
    PLAN = "plan"


@dataclass(frozen=True, slots=True)
class Precondition:
    """A named condition that must hold before an operation can succeed."""

    name: str
    description: str


@dataclass(frozen=True, slots=True)
class ErrorShape:
    """One typed error an operation can raise."""

    error_type: type[Exception]
    category: ErrorCategory
    description: str


@dataclass(frozen=True, slots=True)
class OperationEntry:
    """Immutable, machine-readable metadata for one operation or query."""

    name: str
    description: str
    kind: OperationKind
    input_type: type[object]
    result_type: object
    preconditions: tuple[Precondition, ...]
    error_shapes: tuple[ErrorShape, ...]
    confirmation_policy: ConfirmationPolicy
    service_method: str
    audit_operation: str | None

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("operation name must not be empty")
        if not self.description or not self.description.strip():
            raise ValueError(f"operation {self.name!r} description must not be empty")
        if not is_dataclass(self.input_type):
            raise ValueError(f"operation {self.name!r} input_type must be a dataclass")
        if self.service_method != self.name:
            raise ValueError(f"operation {self.name!r} service_method must match its stable name")
        if self.kind is OperationKind.QUERY and self.audit_operation is not None:
            raise ValueError(f"query {self.name!r} must not have an audit operation")
        if self.kind is OperationKind.MUTATION and self.audit_operation is None:
            raise ValueError(f"mutation {self.name!r} must have an audit operation")

    @property
    def errors(self) -> tuple[ErrorShape, ...]:
        """Alias for :attr:`error_shapes`."""
        return self.error_shapes

    @property
    def is_query(self) -> bool:
        """Whether this entry is a side-effect-free query."""
        return self.kind is OperationKind.QUERY

    @property
    def is_mutation(self) -> bool:
        """Whether this entry changes tournament state."""
        return self.kind is OperationKind.MUTATION


@dataclass(frozen=True, slots=True)
class OperationRegistry:
    """Deterministic immutable collection of operation entries."""

    entries: tuple[OperationEntry, ...]

    def __post_init__(self) -> None:
        ordered = tuple(sorted(self.entries, key=lambda entry: entry.name))
        seen: set[str] = set()
        for entry in ordered:
            if entry.name in seen:
                raise ValueError(f"duplicate operation name: {entry.name}")
            seen.add(entry.name)
        object.__setattr__(self, "entries", ordered)

    def list_operations(self, kind: OperationKind | None = None) -> tuple[OperationEntry, ...]:
        """Return entries in deterministic name order, optionally filtered by kind."""
        if kind is None:
            return self.entries
        return tuple(entry for entry in self.entries if entry.kind is kind)

    def get(self, name: str) -> OperationEntry:
        """Return one entry by stable operation name."""
        for entry in self.entries:
            if entry.name == name:
                return entry
        raise UnknownOperationError(name)

    def names(self) -> tuple[str, ...]:
        """Return all stable operation names in deterministic order."""
        return tuple(entry.name for entry in self.entries)

    def __iter__(self) -> Iterator[OperationEntry]:
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and any(entry.name == name for entry in self.entries)


# ---------------------------------------------------------------------------
# Frozen semantic input contracts (RequestContext is intentionally excluded).
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CreateTournamentInput:
    """Semantic arguments for ``create_tournament``."""

    name: str
    ruleset: RulesetRef
    planned_rounds: int
    default_bye_spread: int = 100
    default_forfeit_spread: int = -100


@dataclass(frozen=True, slots=True)
class PrepareTournamentInput:
    """Semantic arguments for ``prepare_tournament``."""

    plan: TournamentPlan


@dataclass(frozen=True, slots=True)
class ReconfigureTournamentInput:
    """Semantic arguments for ``reconfigure_tournament``."""

    name: str | None = None
    ruleset: RulesetRef | None = None
    planned_rounds: int | None = None
    default_bye_spread: int | None = None
    default_forfeit_spread: int | None = None


@dataclass(frozen=True, slots=True)
class AddDivisionInput:
    """Semantic arguments for ``add_division``."""

    name: str


@dataclass(frozen=True, slots=True)
class RenameDivisionInput:
    """Semantic arguments for ``rename_division``."""

    division_id: DivisionId
    name: str


@dataclass(frozen=True, slots=True)
class RemoveDivisionInput:
    """Semantic arguments for ``remove_division``."""

    division_id: DivisionId


@dataclass(frozen=True, slots=True)
class ReorderDivisionsInput:
    """Semantic arguments for ``reorder_divisions``."""

    division_ids: tuple[DivisionId, ...]


@dataclass(frozen=True, slots=True)
class AddPlayerInput:
    """Semantic arguments for ``add_player``."""

    division_id: DivisionId
    details: PlayerDetails
    display_number: int | None = None


@dataclass(frozen=True, slots=True)
class AddWespaPlayerInput:
    """Semantic arguments for adding a new player from a selected WESPA record."""

    division_id: DivisionId
    record: WespaPlayerRecord
    retrieved_at: datetime
    display_number: int | None = None


@dataclass(frozen=True, slots=True)
class UpdatePlayerInput:
    """Semantic arguments for ``update_player``."""

    player_id: PlayerId
    details: PlayerDetails


@dataclass(frozen=True, slots=True)
class ApplyWespaPlayerRecordInput:
    """Semantic arguments for importing one selected WESPA player record."""

    player_id: PlayerId
    record: WespaPlayerRecord
    retrieved_at: datetime


@dataclass(frozen=True, slots=True)
class MarkPlayerNewUnratedInput:
    """Semantic arguments for confirming a player has no WESPA record yet."""

    player_id: PlayerId


@dataclass(frozen=True, slots=True)
class MovePlayerInput:
    """Semantic arguments for ``move_player``."""

    player_id: PlayerId
    target_division_id: DivisionId
    display_number: int | None = None


@dataclass(frozen=True, slots=True)
class RenumberPlayerInput:
    """Semantic arguments for ``renumber_player``."""

    player_id: PlayerId
    display_number: int


@dataclass(frozen=True, slots=True)
class AssignPlayerBoardInput:
    """Semantic arguments for ``assign_player_board``."""

    player_id: PlayerId
    board_number: int


@dataclass(frozen=True, slots=True)
class ClearPlayerBoardInput:
    """Semantic arguments for ``clear_player_board``."""

    player_id: PlayerId


@dataclass(frozen=True, slots=True)
class RemovePlayerInput:
    """Semantic arguments for ``remove_player``."""

    player_id: PlayerId


@dataclass(frozen=True, slots=True)
class StartTournamentInput:
    """Semantic arguments for ``start_tournament`` (none)."""


@dataclass(frozen=True, slots=True)
class CompleteTournamentInput:
    """Semantic arguments for ``complete_tournament`` (none)."""


@dataclass(frozen=True, slots=True)
class ReopenTournamentInput:
    """Semantic arguments for ``reopen_tournament`` (none)."""


@dataclass(frozen=True, slots=True)
class WithdrawPlayerInput:
    """Semantic arguments for ``withdraw_player``."""

    player_id: PlayerId
    opponents_get_bye: bool = True


@dataclass(frozen=True, slots=True)
class ReinstatePlayerInput:
    """Semantic arguments for ``reinstate_player``."""

    player_id: PlayerId


@dataclass(frozen=True, slots=True)
class CreateRoundInput:
    """Semantic arguments for ``create_round``."""

    division_id: DivisionId
    round_number: int | None = None


@dataclass(frozen=True, slots=True)
class SetDraftRoundInput:
    """Semantic arguments for ``set_draft_round``."""

    division_id: DivisionId
    round_number: int
    boards: tuple[Board, ...]
    standalone_outcomes: tuple[StandaloneOutcome, ...] = ()


@dataclass(frozen=True, slots=True)
class PairRoundInput:
    """Semantic arguments for ``pair_round``."""

    division_id: DivisionId
    round_number: int
    strategy: StrategyRef
    options: PairingOptions
    seed: int | None = None
    as_of_round: int | None = None


@dataclass(frozen=True, slots=True)
class AddDraftBoardInput:
    """Semantic arguments for ``add_draft_board``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    player_1_id: PlayerId
    player_2_id: PlayerId
    first_player_id: PlayerId | None = None


@dataclass(frozen=True, slots=True)
class RemoveDraftBoardInput:
    """Semantic arguments for ``remove_draft_board``."""

    division_id: DivisionId
    round_number: int
    board_number: int


@dataclass(frozen=True, slots=True)
class SetDraftBoardPlayersInput:
    """Semantic arguments for ``set_draft_board_players``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    player_1_id: PlayerId
    player_2_id: PlayerId


@dataclass(frozen=True, slots=True)
class SetDraftBoardNumberInput:
    """Semantic arguments for ``set_draft_board_number``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    new_board_number: int


@dataclass(frozen=True, slots=True)
class SetDraftBoardFirstPlayerInput:
    """Semantic arguments for ``set_draft_board_first_player``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    first_player_id: PlayerId | None


@dataclass(frozen=True, slots=True)
class AddDraftStandaloneOutcomeInput:
    """Semantic arguments for ``add_draft_standalone_outcome``."""

    division_id: DivisionId
    round_number: int
    player_id: PlayerId
    kind: StandaloneOutcomeKind
    spread: int | None = None


@dataclass(frozen=True, slots=True)
class RemoveDraftStandaloneOutcomeInput:
    """Semantic arguments for ``remove_draft_standalone_outcome``."""

    division_id: DivisionId
    round_number: int
    player_id: PlayerId


@dataclass(frozen=True, slots=True)
class StartRoundInput:
    """Semantic arguments for ``start_round``."""

    division_id: DivisionId
    round_number: int


@dataclass(frozen=True, slots=True)
class RecordGameResultInput:
    """Semantic arguments for ``record_game_result``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    score_1: int
    score_2: int


@dataclass(frozen=True, slots=True)
class RecordNoShowInput:
    """Semantic arguments for ``record_no_show``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    absent_player_id: PlayerId
    bye_spread: int | None = None
    forfeit_spread: int | None = None


@dataclass(frozen=True, slots=True)
class CorrectGameResultInput:
    """Semantic arguments for ``correct_game_result``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    score_1: int
    score_2: int


@dataclass(frozen=True, slots=True)
class CorrectByeForfeitSpreadInput:
    """Semantic arguments for ``correct_bye_forfeit_spread``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    bye_spread: int | None = None
    forfeit_spread: int | None = None


@dataclass(frozen=True, slots=True)
class CorrectStandaloneOutcomeSpreadInput:
    """Semantic arguments for ``correct_standalone_outcome_spread``."""

    division_id: DivisionId
    round_number: int
    player_id: PlayerId
    spread: int


@dataclass(frozen=True, slots=True)
class RepairRoundInput:
    """Semantic arguments for ``repair_round``."""

    division_id: DivisionId
    round_number: int
    boards: tuple[Board, ...]
    standalone_outcomes: tuple[StandaloneOutcome, ...] = ()


@dataclass(frozen=True, slots=True)
class RecordMakeUpGameInput:
    """Semantic arguments for ``record_make_up_game``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    score_1: int
    score_2: int


@dataclass(frozen=True, slots=True)
class ConvertGameToByeForfeitInput:
    """Semantic arguments for ``convert_game_to_bye_forfeit``."""

    division_id: DivisionId
    round_number: int
    board_number: int
    forfeiting_player_id: PlayerId
    bye_spread: int | None = None
    forfeit_spread: int | None = None


@dataclass(frozen=True, slots=True)
class GetRoundInput:
    """Semantic arguments for ``get_round``."""

    division_id: DivisionId
    round_number: int


@dataclass(frozen=True, slots=True)
class GetDivisionRoundsInput:
    """Semantic arguments for ``get_division_rounds``."""

    division_id: DivisionId


@dataclass(frozen=True, slots=True)
class GetDivisionStandingsInput:
    """Semantic arguments for ``get_division_standings``."""

    division_id: DivisionId


@dataclass(frozen=True, slots=True)
class GetTournamentInput:
    """Semantic arguments for ``get_tournament`` (none)."""


@dataclass(frozen=True, slots=True)
class GetTournamentPlanInput:
    """Semantic arguments for ``get_tournament_plan`` (none)."""


@dataclass(frozen=True, slots=True)
class AuditHistoryInput:
    """Semantic arguments for ``audit_history`` (none)."""


# ---------------------------------------------------------------------------
# Precondition and error-shape metadata.
# ---------------------------------------------------------------------------

P_TOURNAMENT_ABSENT = Precondition(
    "tournament_absent", "No tournament exists in the repository yet."
)
P_TOURNAMENT_EXISTS = Precondition(
    "tournament_exists", "A tournament must already exist in the repository."
)
P_TOURNAMENT_IN_SETUP = Precondition(
    "tournament_in_setup", "The tournament must still be in setup."
)
P_TOURNAMENT_IN_PROGRESS = Precondition(
    "tournament_in_progress", "The tournament must be in progress."
)
P_TOURNAMENT_COMPLETED = Precondition("tournament_completed", "The tournament must be completed.")
P_TOURNAMENT_NOT_COMPLETED = Precondition(
    "tournament_not_completed", "The tournament must not be completed."
)
P_TOURNAMENT_READY = Precondition(
    "tournament_ready",
    "The tournament must satisfy structural readiness and every player must be "
    "WESPA-verified or explicitly confirmed new/unrated before it can start.",
)
P_TOURNAMENT_COMPLETABLE = Precondition(
    "tournament_completable",
    "Every division must have every planned round completed.",
)
P_DIVISION_EXISTS = Precondition("division_exists", "The division must exist.")
P_DIVISION_EMPTY = Precondition(
    "division_empty", "The division must contain no players before removal."
)
P_DIVISION_NAME_UNIQUE = Precondition(
    "division_name_unique",
    "The division name must be unique case-insensitively within the tournament.",
)
P_DIVISION_ORDER_COMPLETE = Precondition(
    "division_order_complete",
    "The requested order must contain every current division exactly once.",
)
P_PLAYER_EXISTS = Precondition("player_exists", "The player must exist.")
P_PLAYER_ACTIVE = Precondition("player_active", "The player must be active.")
P_PLAYER_WITHDRAWN = Precondition("player_withdrawn", "The player must be withdrawn.")
P_DISPLAY_NUMBER_AVAILABLE = Precondition(
    "display_number_available",
    "The requested display number must be free in the target division.",
)
P_FIXED_BOARD_AVAILABLE = Precondition(
    "fixed_board_available",
    "The requested fixed board number must be unique among active players in the division.",
)
P_WESPA_ID_UNIQUE = Precondition(
    "wespa_id_unique", "Any WESPA id must be unique within the tournament."
)
P_ROUND_EXISTS = Precondition("round_exists", "The round must exist in the division.")
P_ROUND_DRAFT = Precondition("round_draft", "The round must still be a draft.")
P_ROUND_IN_PROGRESS = Precondition(
    "round_in_progress", "The round must be started and still have unresolved entries."
)
P_ROUND_STARTED_OR_COMPLETED = Precondition(
    "round_started_or_completed", "The round must have been started (in progress or completed)."
)
P_ROUND_COVERS_ACTIVE_ROSTER = Precondition(
    "round_covers_active_roster",
    "Every active player must have exactly one board or standalone outcome, and no inactive "
    "player may be assigned.",
)
P_BOARD_EXISTS = Precondition("board_exists", "The board must exist in the round.")
P_BOARD_UNRESOLVED = Precondition(
    "board_unresolved", "The board must not already have a recorded outcome."
)
P_BOARD_HAS_GAME = Precondition(
    "board_has_game", "The board must currently hold a recorded game result."
)
P_BOARD_HAS_BYE_FORFEIT = Precondition(
    "board_has_bye_forfeit", "The board must currently hold a bye/forfeit outcome."
)
P_BOARD_NUMBER_UNIQUE = Precondition(
    "board_number_unique", "The board number must be unique within the round."
)
P_BOARD_PLAYERS_VALID_ACTIVE = Precondition(
    "board_players_valid_active",
    "A board must contain two distinct active division players and an optional first player "
    "from that pair.",
)
P_FIRST_PLAYER_ON_BOARD_OR_NONE = Precondition(
    "first_player_on_board_or_none",
    "The first player must be one of the board's players or None.",
)
P_ABSENT_PLAYER_ON_BOARD = Precondition(
    "absent_player_on_board", "The absent player must be one of the players on the board."
)
P_FORFEITING_PLAYER_ON_BOARD = Precondition(
    "forfeiting_player_on_board",
    "The forfeiting player must be one of the players on the board.",
)
P_PLAYER_HAS_STANDALONE_OUTCOME = Precondition(
    "player_has_standalone_outcome",
    "The player must currently have a standalone bye or forfeit in the round.",
)
P_PLAYER_HAS_NO_ROUND_ENTRY = Precondition(
    "player_has_no_round_entry",
    "The player must not already be assigned to a board or standalone outcome in the round.",
)
P_AT_LEAST_ONE_CONFIGURATION_CHANGE = Precondition(
    "at_least_one_configuration_change",
    "At least one editable tournament configuration value must be supplied.",
)
P_AT_LEAST_ONE_SPREAD_PROVIDED = Precondition(
    "at_least_one_spread_provided", "At least one of bye_spread or forfeit_spread is required."
)
P_COMPLETED_GAMES_PRESERVED = Precondition(
    "completed_games_preserved",
    "Every existing completed game board must remain unchanged and repair cannot introduce a "
    "new game result.",
)
P_ONLY_ACTIVE_PLAYERS_ADDED = Precondition(
    "only_active_players_added",
    "Any player added to the repaired round must be active in the division.",
)
P_ROUND_ENTRIES_ACTIVE = Precondition(
    "round_entries_active", "Every player assigned to the round must be active in the division."
)
P_RULESET_REGISTERED = Precondition(
    "ruleset_registered", "The tournament's ruleset must have a registered rules profile."
)
P_PAIRING_REQUEST_VALID = Precondition(
    "pairing_request_valid",
    "The pairing request, strategy/options pairing, and generated draw must validate.",
)
P_VALID_TOURNAMENT_CONFIGURATION = Precondition(
    "valid_tournament_configuration",
    "Name/ruleset references must be non-empty, planned_rounds positive, and spreads integers.",
)
P_VALID_TOURNAMENT_PLAN = Precondition(
    "valid_tournament_plan",
    "The plan's players, grouping, manual draws, and schedule must validate and resolve.",
)


def _shape(error_type: type[Exception], category: ErrorCategory, description: str) -> ErrorShape:
    return ErrorShape(error_type, category, description)


E_INVALID_INPUT = _shape(
    InvalidOperationInputError,
    ErrorCategory.INVALID_INPUT,
    "Typed operation arguments failed contract validation.",
)
E_TOURNAMENT_NOT_FOUND = _shape(
    TournamentNotFoundError, ErrorCategory.NOT_FOUND, "No tournament exists yet."
)
E_TOURNAMENT_EXISTS = _shape(
    TournamentAlreadyExistsError,
    ErrorCategory.STATE_CONFLICT,
    "The repository already contains a tournament.",
)
E_STALE_STATE = _shape(
    StaleStateError,
    ErrorCategory.STATE_CONFLICT,
    "The tournament state version changed before this write committed.",
)
E_REPOSITORY_INVARIANT = _shape(
    RepositoryInvariantError,
    ErrorCategory.REPOSITORY_INVARIANT,
    "The repository rejected an internally inconsistent tournament/audit write.",
)
E_INVALID_VALUE = _shape(
    InvalidValueError, ErrorCategory.DOMAIN_RULE, "A value violated a domain or lifecycle rule."
)
E_DUPLICATE = _shape(
    DuplicateError,
    ErrorCategory.DOMAIN_RULE,
    "A change would violate a uniqueness rule.",
)
E_DIVISION_NOT_FOUND = _shape(
    DivisionNotFoundError, ErrorCategory.NOT_FOUND, "The requested division does not exist."
)
E_DIVISION_NOT_EMPTY = _shape(
    DivisionNotEmptyError,
    ErrorCategory.DOMAIN_RULE,
    "A non-empty division cannot be removed.",
)
E_PLAYER_NOT_FOUND = _shape(
    PlayerNotFoundError, ErrorCategory.NOT_FOUND, "The requested player does not exist."
)
E_ROUND_NOT_FOUND = _shape(
    RoundNotFoundError, ErrorCategory.NOT_FOUND, "The requested round does not exist."
)
E_BOARD_NOT_FOUND = _shape(
    BoardNotFoundError, ErrorCategory.NOT_FOUND, "The requested board does not exist."
)
E_TOURNAMENT_NOT_IN_SETUP = _shape(
    TournamentNotInSetupError,
    ErrorCategory.DOMAIN_RULE,
    "A setup-only change was attempted after setup ended.",
)
E_TOURNAMENT_NOT_IN_PROGRESS = _shape(
    TournamentNotInProgressError,
    ErrorCategory.DOMAIN_RULE,
    "An event-day change was attempted outside an in-progress tournament.",
)
E_INVALID_TRANSITION = _shape(
    InvalidTransitionError,
    ErrorCategory.DOMAIN_RULE,
    "The requested tournament lifecycle transition is not allowed.",
)
E_TOURNAMENT_NOT_READY = _shape(
    TournamentNotReadyError,
    ErrorCategory.DOMAIN_RULE,
    "Tournament readiness requirements are not satisfied.",
)
E_TOURNAMENT_NOT_COMPLETABLE = _shape(
    TournamentNotCompletableError,
    ErrorCategory.DOMAIN_RULE,
    "Not every planned round is completed.",
)
E_ROUND_STATE = _shape(
    RoundStateError,
    ErrorCategory.DOMAIN_RULE,
    "The operation is not allowed in the round's current status.",
)
E_ROUND_NOT_READY = _shape(
    RoundNotReadyError,
    ErrorCategory.DOMAIN_RULE,
    "The draft round does not cover the active roster exactly.",
)
E_PLAYER_NOT_ACTIVE = _shape(
    PlayerNotActiveError,
    ErrorCategory.DOMAIN_RULE,
    "A withdrawn player cannot be assigned to an entry.",
)
E_PLAYER_STATUS = _shape(
    PlayerStatusError,
    ErrorCategory.DOMAIN_RULE,
    "The player is already in the requested eligibility status.",
)
E_COMPLETED_GAME_LOCKED = _shape(
    CompletedGameLockedError,
    ErrorCategory.DOMAIN_RULE,
    "A completed game board's pairing cannot be changed or removed.",
)
E_PAIRING = _shape(
    PairingError,
    ErrorCategory.PAIRING,
    "Pairing failed with structured Diagnostic records.",
)
E_UNSUPPORTED_RULESET = _shape(
    UnsupportedRulesetError,
    ErrorCategory.RULES,
    "No rules profile is registered for the tournament ruleset.",
)
E_PLAN_VALIDATION = _shape(
    PlanValidationError,
    ErrorCategory.PLAN,
    "A tournament plan failed structural or semantic validation.",
)
E_PLAN_DERIVATION = _shape(
    TournamentPlanDerivationError,
    ErrorCategory.PLAN,
    "Stored plan or schedule metadata could not be derived into an effective plan.",
)

_COMMIT_ERRORS = (E_STALE_STATE, E_REPOSITORY_INVARIANT)


def _mutation_errors(*extra: ErrorShape) -> tuple[ErrorShape, ...]:
    shapes = (E_INVALID_INPUT, E_TOURNAMENT_NOT_FOUND, *extra, *_COMMIT_ERRORS)
    return _dedupe(shapes)


def _query_errors(*extra: ErrorShape) -> tuple[ErrorShape, ...]:
    return _dedupe((E_INVALID_INPUT, E_TOURNAMENT_NOT_FOUND, *extra))


def _dedupe(shapes: tuple[ErrorShape, ...]) -> tuple[ErrorShape, ...]:
    seen: set[type[Exception]] = set()
    result: list[ErrorShape] = []
    for shape in shapes:
        if shape.error_type in seen:
            continue
        seen.add(shape.error_type)
        result.append(shape)
    return tuple(result)


def _entry(
    name: str,
    description: str,
    *,
    kind: OperationKind,
    input_type: type[object],
    result_type: object,
    preconditions: tuple[Precondition, ...],
    errors: tuple[ErrorShape, ...],
    policy: ConfirmationPolicy,
    audit_operation: str | None = None,
) -> OperationEntry:
    return OperationEntry(
        name=name,
        description=description,
        kind=kind,
        input_type=input_type,
        result_type=result_type,
        preconditions=preconditions,
        error_shapes=errors,
        confirmation_policy=policy,
        service_method=name,
        audit_operation=audit_operation,
    )


def _mutation(
    name: str,
    description: str,
    *,
    input_type: type[object],
    preconditions: tuple[Precondition, ...],
    errors: tuple[ErrorShape, ...],
    policy: ConfirmationPolicy,
    audit_operation: str,
) -> OperationEntry:
    return _entry(
        name,
        description,
        kind=OperationKind.MUTATION,
        input_type=input_type,
        result_type=Tournament,
        preconditions=preconditions,
        errors=errors,
        policy=policy,
        audit_operation=audit_operation,
    )


def _query(
    name: str,
    description: str,
    *,
    input_type: type[object],
    result_type: object,
    preconditions: tuple[Precondition, ...],
    errors: tuple[ErrorShape, ...],
) -> OperationEntry:
    return _entry(
        name,
        description,
        kind=OperationKind.QUERY,
        input_type=input_type,
        result_type=result_type,
        preconditions=preconditions,
        errors=errors,
        policy=ConfirmationPolicy.NONE,
    )


def _build_entries() -> tuple[OperationEntry, ...]:
    return (
        # Tournament setup and lifecycle
        _mutation(
            "create_tournament",
            "Create a tournament at version 1 and record its creation.",
            input_type=CreateTournamentInput,
            preconditions=(P_TOURNAMENT_ABSENT, P_VALID_TOURNAMENT_CONFIGURATION),
            errors=_dedupe(
                (
                    E_INVALID_INPUT,
                    E_INVALID_VALUE,
                    E_TOURNAMENT_EXISTS,
                    E_REPOSITORY_INVARIANT,
                )
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="tournament.create",
        ),
        _mutation(
            "prepare_tournament",
            "Create a setup-stage tournament at version 1 from a validated tournament plan.",
            input_type=PrepareTournamentInput,
            preconditions=(P_TOURNAMENT_ABSENT, P_VALID_TOURNAMENT_PLAN),
            errors=_dedupe(
                (
                    E_INVALID_INPUT,
                    E_PLAN_VALIDATION,
                    E_INVALID_VALUE,
                    E_DUPLICATE,
                    E_TOURNAMENT_EXISTS,
                    E_REPOSITORY_INVARIANT,
                )
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="tournament.prepare",
        ),
        _mutation(
            "reconfigure_tournament",
            "Change editable tournament configuration during setup.",
            input_type=ReconfigureTournamentInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_AT_LEAST_ONE_CONFIGURATION_CHANGE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="tournament.reconfigure",
        ),
        _mutation(
            "start_tournament",
            "Start a ready tournament.",
            input_type=StartTournamentInput,
            preconditions=(P_TOURNAMENT_EXISTS, P_TOURNAMENT_IN_SETUP, P_TOURNAMENT_READY),
            errors=_mutation_errors(E_INVALID_TRANSITION, E_TOURNAMENT_NOT_READY),
            policy=ConfirmationPolicy.NONE,
            audit_operation="tournament.start",
        ),
        _mutation(
            "complete_tournament",
            "Complete a tournament once every planned round is completed.",
            input_type=CompleteTournamentInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_TOURNAMENT_COMPLETABLE,
            ),
            errors=_mutation_errors(
                E_INVALID_TRANSITION,
                E_TOURNAMENT_NOT_COMPLETABLE,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="tournament.complete",
        ),
        _mutation(
            "reopen_tournament",
            "Reopen a completed tournament for corrections and event-day workflows.",
            input_type=ReopenTournamentInput,
            preconditions=(P_TOURNAMENT_EXISTS, P_TOURNAMENT_COMPLETED),
            errors=_mutation_errors(E_INVALID_TRANSITION),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="tournament.reopen",
        ),
        # Division setup
        _mutation(
            "add_division",
            "Add an empty division during setup.",
            input_type=AddDivisionInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_DIVISION_NAME_UNIQUE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="division.add",
        ),
        _mutation(
            "rename_division",
            "Rename a division during setup.",
            input_type=RenameDivisionInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_DIVISION_EXISTS,
                P_DIVISION_NAME_UNIQUE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_DIVISION_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="division.rename",
        ),
        _mutation(
            "remove_division",
            "Remove an empty division during setup.",
            input_type=RemoveDivisionInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_DIVISION_EXISTS,
                P_DIVISION_EMPTY,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_DIVISION_NOT_FOUND,
                E_DIVISION_NOT_EMPTY,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="division.remove",
        ),
        _mutation(
            "reorder_divisions",
            "Set division display order.",
            input_type=ReorderDivisionsInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_DIVISION_ORDER_COMPLETE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="division.reorder",
        ),
        # Roster setup and eligibility
        _mutation(
            "add_player",
            "Add a player, assigning the lowest free number when omitted.",
            input_type=AddPlayerInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_DIVISION_EXISTS,
                P_DISPLAY_NUMBER_AVAILABLE,
                P_WESPA_ID_UNIQUE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_DIVISION_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="player.add",
        ),
        _mutation(
            "add_wespa_player",
            "Add a setup-stage player from a WESPA directory record with verification provenance.",
            input_type=AddWespaPlayerInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_DIVISION_EXISTS,
                P_DISPLAY_NUMBER_AVAILABLE,
                P_WESPA_ID_UNIQUE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_DIVISION_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="player.add_verified",
        ),
        _mutation(
            "update_player",
            "Replace a player's editable details during setup.",
            input_type=UpdatePlayerInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_PLAYER_EXISTS,
                P_WESPA_ID_UNIQUE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_PLAYER_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="player.update",
        ),
        _mutation(
            "apply_wespa_player_record",
            "Import an explicitly selected WESPA player record during setup.",
            input_type=ApplyWespaPlayerRecordInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_PLAYER_EXISTS,
                P_WESPA_ID_UNIQUE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_PLAYER_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="player.wespa_verify",
        ),
        _mutation(
            "mark_player_new_unrated",
            "Confirm that a setup-stage player is a new, unrated WESPA player.",
            input_type=MarkPlayerNewUnratedInput,
            preconditions=(P_TOURNAMENT_EXISTS, P_TOURNAMENT_IN_SETUP, P_PLAYER_EXISTS),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_PLAYER_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="player.wespa_confirm_new",
        ),
        _mutation(
            "move_player",
            "Move a player between divisions, optionally auto-assigning a number.",
            input_type=MovePlayerInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_PLAYER_EXISTS,
                P_DIVISION_EXISTS,
                P_DISPLAY_NUMBER_AVAILABLE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_PLAYER_NOT_FOUND,
                E_DIVISION_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="player.move",
        ),
        _mutation(
            "renumber_player",
            "Change a player's display number within their current division.",
            input_type=RenumberPlayerInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_SETUP,
                P_PLAYER_EXISTS,
                P_DISPLAY_NUMBER_AVAILABLE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_PLAYER_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="player.renumber",
        ),
        _mutation(
            "assign_player_board",
            "Assign a player an unchanging board number for the tournament.",
            input_type=AssignPlayerBoardInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_NOT_COMPLETED,
                P_PLAYER_EXISTS,
                P_FIXED_BOARD_AVAILABLE,
            ),
            errors=_mutation_errors(
                E_INVALID_TRANSITION,
                E_PLAYER_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="player.assign_board",
        ),
        _mutation(
            "clear_player_board",
            "Remove a player's fixed board assignment.",
            input_type=ClearPlayerBoardInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_NOT_COMPLETED,
                P_PLAYER_EXISTS,
            ),
            errors=_mutation_errors(
                E_INVALID_TRANSITION,
                E_PLAYER_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="player.clear_board",
        ),
        _mutation(
            "remove_player",
            "Remove a player during setup without renumbering others.",
            input_type=RemovePlayerInput,
            preconditions=(P_TOURNAMENT_EXISTS, P_TOURNAMENT_IN_SETUP, P_PLAYER_EXISTS),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_SETUP,
                E_PLAYER_NOT_FOUND,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="player.remove",
        ),
        _mutation(
            "withdraw_player",
            "Withdraw a player from unresolved entries, optionally awarding opponent byes.",
            input_type=WithdrawPlayerInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_PLAYER_EXISTS,
                P_PLAYER_ACTIVE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_PLAYER_NOT_FOUND,
                E_PLAYER_STATUS,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="player.withdraw",
        ),
        _mutation(
            "reinstate_player",
            "Make a withdrawn player active again for future pairings and repairs.",
            input_type=ReinstatePlayerInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_PLAYER_EXISTS,
                P_PLAYER_WITHDRAWN,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_PLAYER_NOT_FOUND,
                E_PLAYER_STATUS,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="player.reinstate",
        ),
        # Rounds, draft pairing, and pairing generation
        _mutation(
            "create_round",
            "Create the next draft round in a division.",
            input_type=CreateRoundInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.create",
        ),
        _mutation(
            "set_draft_round",
            "Replace the complete pairing plan of a draft round.",
            input_type=SetDraftRoundInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_ROUND_ENTRIES_ACTIVE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_INVALID_VALUE,
                E_DUPLICATE,
                E_PLAYER_NOT_ACTIVE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.draft.replace",
        ),
        _mutation(
            "pair_round",
            "Generate, validate, and persist a draft pairing with provenance, "
            "audit trace, and optional as-of snapshot round.",
            input_type=PairRoundInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_RULESET_REGISTERED,
                P_PAIRING_REQUEST_VALID,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_PAIRING,
                E_UNSUPPORTED_RULESET,
                E_INVALID_VALUE,
                E_DUPLICATE,
                E_PLAYER_NOT_ACTIVE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.pair",
        ),
        _mutation(
            "add_draft_board",
            "Add a board to a draft round.",
            input_type=AddDraftBoardInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_BOARD_NUMBER_UNIQUE,
                P_BOARD_PLAYERS_VALID_ACTIVE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_INVALID_VALUE,
                E_DUPLICATE,
                E_PLAYER_NOT_ACTIVE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.board.add",
        ),
        _mutation(
            "remove_draft_board",
            "Remove a board from a draft round.",
            input_type=RemoveDraftBoardInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_BOARD_EXISTS,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.board.remove",
        ),
        _mutation(
            "set_draft_board_players",
            "Replace the players on a draft board.",
            input_type=SetDraftBoardPlayersInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_BOARD_EXISTS,
                P_BOARD_PLAYERS_VALID_ACTIVE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
                E_PLAYER_NOT_ACTIVE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.board.set_players",
        ),
        _mutation(
            "set_draft_board_number",
            "Change a draft board's number.",
            input_type=SetDraftBoardNumberInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_BOARD_EXISTS,
                P_BOARD_NUMBER_UNIQUE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
                E_INVALID_VALUE,
                E_DUPLICATE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.board.set_number",
        ),
        _mutation(
            "set_draft_board_first_player",
            "Set or clear a draft board's optional first player.",
            input_type=SetDraftBoardFirstPlayerInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_BOARD_EXISTS,
                P_FIRST_PLAYER_ON_BOARD_OR_NONE,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.board.set_first_player",
        ),
        _mutation(
            "add_draft_standalone_outcome",
            "Add a standalone bye or forfeit to a draft round.",
            input_type=AddDraftStandaloneOutcomeInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_PLAYER_ACTIVE,
                P_PLAYER_HAS_NO_ROUND_ENTRY,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_INVALID_VALUE,
                E_DUPLICATE,
                E_PLAYER_NOT_ACTIVE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.standalone.add",
        ),
        _mutation(
            "remove_draft_standalone_outcome",
            "Remove a standalone bye or forfeit from a draft round.",
            input_type=RemoveDraftStandaloneOutcomeInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_PLAYER_HAS_STANDALONE_OUTCOME,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="round.standalone.remove",
        ),
        # Round start and result/correction workflows
        _mutation(
            "start_round",
            "Start a draft round once it covers the active roster.",
            input_type=StartRoundInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_DRAFT,
                P_ROUND_COVERS_ACTIVE_ROSTER,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_ROUND_NOT_READY,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="round.start",
        ),
        _mutation(
            "record_game_result",
            "Record an actual game result on an unresolved board.",
            input_type=RecordGameResultInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_IN_PROGRESS,
                P_BOARD_EXISTS,
                P_BOARD_UNRESOLVED,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="result.game.record",
        ),
        _mutation(
            "record_no_show",
            "Record a no-show as a bye/forfeit pair, optionally overriding spreads.",
            input_type=RecordNoShowInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_IN_PROGRESS,
                P_BOARD_EXISTS,
                P_BOARD_UNRESOLVED,
                P_ABSENT_PLAYER_ON_BOARD,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.NONE,
            audit_operation="result.no_show.record",
        ),
        _mutation(
            "correct_game_result",
            "Correct an actual game's scores in a started or completed round.",
            input_type=CorrectGameResultInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_STARTED_OR_COMPLETED,
                P_BOARD_EXISTS,
                P_BOARD_HAS_GAME,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="result.game.correct",
        ),
        _mutation(
            "correct_bye_forfeit_spread",
            "Correct one or both spreads of a board-level bye/forfeit outcome.",
            input_type=CorrectByeForfeitSpreadInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_STARTED_OR_COMPLETED,
                P_BOARD_EXISTS,
                P_BOARD_HAS_BYE_FORFEIT,
                P_AT_LEAST_ONE_SPREAD_PROVIDED,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="result.bye_forfeit.correct_spread",
        ),
        _mutation(
            "correct_standalone_outcome_spread",
            "Correct a standalone bye/forfeit spread in a started or completed round.",
            input_type=CorrectStandaloneOutcomeSpreadInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_STARTED_OR_COMPLETED,
                P_PLAYER_HAS_STANDALONE_OUTCOME,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="result.standalone.correct_spread",
        ),
        # Repair, make-up, and conversion
        _mutation(
            "repair_round",
            "Replace a started or completed round's non-game arrangements.",
            input_type=RepairRoundInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_STARTED_OR_COMPLETED,
                P_COMPLETED_GAMES_PRESERVED,
                P_ONLY_ACTIVE_PLAYERS_ADDED,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_INVALID_VALUE,
                E_DUPLICATE,
                E_PLAYER_NOT_ACTIVE,
                E_COMPLETED_GAME_LOCKED,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="round.repair",
        ),
        _mutation(
            "record_make_up_game",
            "Replace a board's bye/forfeit pair with the make-up game between its players.",
            input_type=RecordMakeUpGameInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_STARTED_OR_COMPLETED,
                P_BOARD_EXISTS,
                P_BOARD_HAS_BYE_FORFEIT,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="result.make_up.record",
        ),
        _mutation(
            "convert_game_to_bye_forfeit",
            "Convert a recorded game to a bye/forfeit pair, preserving board identity.",
            input_type=ConvertGameToByeForfeitInput,
            preconditions=(
                P_TOURNAMENT_EXISTS,
                P_TOURNAMENT_IN_PROGRESS,
                P_DIVISION_EXISTS,
                P_ROUND_EXISTS,
                P_ROUND_STARTED_OR_COMPLETED,
                P_BOARD_EXISTS,
                P_BOARD_HAS_GAME,
                P_FORFEITING_PLAYER_ON_BOARD,
            ),
            errors=_mutation_errors(
                E_TOURNAMENT_NOT_IN_PROGRESS,
                E_DIVISION_NOT_FOUND,
                E_ROUND_NOT_FOUND,
                E_ROUND_STATE,
                E_BOARD_NOT_FOUND,
                E_INVALID_VALUE,
            ),
            policy=ConfirmationPolicy.CONFIRM,
            audit_operation="result.game.convert_to_bye_forfeit",
        ),
        # Queries
        _query(
            "get_round",
            "Return one round from a division.",
            input_type=GetRoundInput,
            result_type=Round,
            preconditions=(P_TOURNAMENT_EXISTS, P_DIVISION_EXISTS, P_ROUND_EXISTS),
            errors=_query_errors(E_DIVISION_NOT_FOUND, E_ROUND_NOT_FOUND),
        ),
        _query(
            "get_division_rounds",
            "Return all rounds in a division in round order.",
            input_type=GetDivisionRoundsInput,
            result_type=tuple[Round, ...],
            preconditions=(P_TOURNAMENT_EXISTS, P_DIVISION_EXISTS),
            errors=_query_errors(E_DIVISION_NOT_FOUND),
        ),
        _query(
            "get_division_standings",
            "Compute current standings for one division through the rules profile.",
            input_type=GetDivisionStandingsInput,
            result_type=DivisionStandings,
            preconditions=(P_TOURNAMENT_EXISTS, P_DIVISION_EXISTS, P_RULESET_REGISTERED),
            errors=_query_errors(E_DIVISION_NOT_FOUND, E_UNSUPPORTED_RULESET),
        ),
        _query(
            "get_tournament",
            "Return the current immutable tournament snapshot.",
            input_type=GetTournamentInput,
            result_type=Tournament,
            preconditions=(P_TOURNAMENT_EXISTS,),
            errors=_query_errors(),
        ),
        _query(
            "get_tournament_plan",
            "Return prepared provenance and the effective plan/schedule view from current state.",
            input_type=GetTournamentPlanInput,
            result_type=TournamentPlanView,
            preconditions=(P_TOURNAMENT_EXISTS,),
            errors=_query_errors(E_PLAN_VALIDATION, E_PLAN_DERIVATION, E_INVALID_VALUE),
        ),
        _query(
            "audit_history",
            "Return audit entries in ascending version order.",
            input_type=AuditHistoryInput,
            result_type=tuple[AuditEntry, ...],
            preconditions=(P_TOURNAMENT_EXISTS,),
            errors=_query_errors(),
        ),
    )


OPERATION_REGISTRY = OperationRegistry(_build_entries())


def list_operations(kind: OperationKind | None = None) -> tuple[OperationEntry, ...]:
    """Return registry entries in deterministic name order."""
    return OPERATION_REGISTRY.list_operations(kind)


def get_operation(name: str) -> OperationEntry:
    """Return one registry entry by stable operation name."""
    return OPERATION_REGISTRY.get(name)


def input_dataclasses() -> tuple[type[object], ...]:
    """Return every frozen input contract type in registry name order."""
    return tuple(entry.input_type for entry in OPERATION_REGISTRY.entries)


__all__ = [
    "OPERATION_REGISTRY",
    "AddDivisionInput",
    "AddDraftBoardInput",
    "AddDraftStandaloneOutcomeInput",
    "AddPlayerInput",
    "AddWespaPlayerInput",
    "ApplyWespaPlayerRecordInput",
    "AuditHistoryInput",
    "CompleteTournamentInput",
    "ConfirmationPolicy",
    "ConvertGameToByeForfeitInput",
    "CorrectByeForfeitSpreadInput",
    "CorrectGameResultInput",
    "CorrectStandaloneOutcomeSpreadInput",
    "CreateRoundInput",
    "CreateTournamentInput",
    "ErrorCategory",
    "ErrorShape",
    "GetDivisionRoundsInput",
    "GetDivisionStandingsInput",
    "GetRoundInput",
    "GetTournamentInput",
    "GetTournamentPlanInput",
    "MarkPlayerNewUnratedInput",
    "MovePlayerInput",
    "OperationEntry",
    "OperationKind",
    "OperationRegistry",
    "PairRoundInput",
    "Precondition",
    "PrepareTournamentInput",
    "ReconfigureTournamentInput",
    "RecordGameResultInput",
    "RecordMakeUpGameInput",
    "RecordNoShowInput",
    "ReinstatePlayerInput",
    "RemoveDivisionInput",
    "RemoveDraftBoardInput",
    "RemoveDraftStandaloneOutcomeInput",
    "RemovePlayerInput",
    "RenameDivisionInput",
    "RenumberPlayerInput",
    "ReopenTournamentInput",
    "ReorderDivisionsInput",
    "RepairRoundInput",
    "SetDraftBoardFirstPlayerInput",
    "SetDraftBoardNumberInput",
    "SetDraftBoardPlayersInput",
    "SetDraftRoundInput",
    "StartRoundInput",
    "StartTournamentInput",
    "UpdatePlayerInput",
    "WithdrawPlayerInput",
    "get_operation",
    "input_dataclasses",
    "list_operations",
]
