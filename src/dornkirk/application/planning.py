"""Pure mutation planning and the shared atomic commit path.

Every registered mutation is planned by exactly one planner in this module. A planner
takes an immutable base tournament snapshot (or ``None`` for the empty repository),
the registry input dataclass, and an identifier generator. It returns a frozen
:class:`MutationPlan` containing the complete target snapshot, audit operation/details,
base state identity, and next state version. Planners never touch the repository, the
audit history, or the clock. New identifiers are allocated once during planning and
captured in the target snapshot.

:func:`commit_mutation_plan` is the single commit path shared by direct
``TournamentService`` calls and registry-backed plan application. It verifies the
repository still matches the plan's base state before assigning an audit timestamp and
writing the target snapshot and audit entry atomically.
"""

import hashlib
from dataclasses import dataclass

from dornkirk.application.audit import AuditDetails, AuditEntry, AuditValue, RequestContext
from dornkirk.application.errors import (
    InvalidOperationInputError,
    StaleStateError,
    TournamentAlreadyExistsError,
    TournamentNotFoundError,
)
from dornkirk.application.pairing import (
    generate_pairing,
    prepare_pairing_request_for_round,
    translate_pairing_result,
)
from dornkirk.application.plan import prepare_tournament_from_plan
from dornkirk.application.protocols import Clock, IdGenerator
from dornkirk.application.registry import (
    OPERATION_REGISTRY,
    AddDivisionInput,
    AddDraftBoardInput,
    AddDraftStandaloneOutcomeInput,
    AddPlayerInput,
    AddWespaPlayerInput,
    ApplyWespaPlayerRecordInput,
    AssignPlayerBoardInput,
    ClearPlayerBoardInput,
    CompleteTournamentInput,
    ConfirmationPolicy,
    ConvertGameToByeForfeitInput,
    CorrectByeForfeitSpreadInput,
    CorrectGameResultInput,
    CorrectStandaloneOutcomeSpreadInput,
    CreateRoundInput,
    CreateTournamentInput,
    MarkPlayerNewUnratedInput,
    MovePlayerInput,
    PairRoundInput,
    PrepareTournamentInput,
    ReconfigureTournamentInput,
    RecordGameResultInput,
    RecordMakeUpGameInput,
    RecordNoShowInput,
    ReinstatePlayerInput,
    RemoveDivisionInput,
    RemoveDraftBoardInput,
    RemoveDraftStandaloneOutcomeInput,
    RemovePlayerInput,
    RenameDivisionInput,
    RenumberPlayerInput,
    ReopenTournamentInput,
    ReorderDivisionsInput,
    RepairRoundInput,
    SetDraftBoardFirstPlayerInput,
    SetDraftBoardNumberInput,
    SetDraftBoardPlayersInput,
    SetDraftRoundInput,
    StartRoundInput,
    StartTournamentInput,
    UpdatePlayerInput,
    WithdrawPlayerInput,
)
from dornkirk.application.repository import TournamentRepository
from dornkirk.domain import (
    Board,
    BoardNotFoundError,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    DivisionNotFoundError,
    GameOutcome,
    InvalidValueError,
    PairingProvenance,
    Player,
    PlayerDetails,
    PlayerId,
    PlayerNotFoundError,
    Round,
    RoundNotFoundError,
    RoundStateError,
    RoundStatus,
    StandaloneOutcome,
    Tournament,
    TournamentId,
    TournamentNotInProgressError,
    TournamentStatus,
    WespaValidation,
    WespaValidationStatus,
)
from dornkirk.pairing import QuartileOptions, serialize_request, serialize_trace
from dornkirk.tournament_plan import TournamentPlan
from dornkirk.wespa import WespaPlayerRecord


@dataclass(frozen=True, slots=True)
class MutationPlan:
    """Immutable preview of one registered mutation.

    ``operation`` is the stable registry operation name and ``audit_operation`` is the
    audit operation name recorded on commit. ``details`` are actor-independent
    structured change details compatible with :class:`AuditEntry` details. For an
    existing tournament, ``base_state_version`` and ``base_tournament_id`` identify the
    snapshot the plan was prepared against and ``target`` carries the complete next
    state snapshot. For ``create_tournament`` the base is the empty repository, so both
    base fields are ``None`` and ``target.state_version`` is 1.
    """

    operation: str
    audit_operation: str
    confirmation_policy: ConfirmationPolicy
    base_state_version: int | None
    base_tournament_id: TournamentId | None
    target: Tournament
    details: AuditDetails

    def __post_init__(self) -> None:
        if not self.operation or not self.operation.strip():
            raise ValueError("plan operation must not be empty")
        if not self.audit_operation or not self.audit_operation.strip():
            raise ValueError("plan audit operation must not be empty")
        if self.base_state_version is None:
            if self.base_tournament_id is not None:
                raise ValueError("an empty-repository plan cannot carry a base tournament id")
            if self.target.state_version != 1:
                raise ValueError("an empty-repository plan must target state version 1")
        else:
            if isinstance(self.base_state_version, bool) or self.base_state_version < 1:
                raise ValueError("plan base state version must be a positive integer")
            if self.base_tournament_id != self.target.id:
                raise ValueError("plan base tournament id must match the target tournament id")
            if self.target.state_version != self.base_state_version + 1:
                raise ValueError("plan target must advance the base state version by exactly one")
        keys: set[str] = set()
        for key, _ in self.details:
            if not key:
                raise ValueError("plan detail keys must not be empty")
            if key in keys:
                raise ValueError(f"duplicate plan detail key: {key}")
            keys.add(key)

    @property
    def target_state_version(self) -> int:
        """State version of the planned target tournament snapshot."""
        return self.target.state_version

    @property
    def change_details(self) -> AuditDetails:
        """Alias for :attr:`details` suitable for proposal previews."""
        return self.details

    @property
    def is_initial(self) -> bool:
        """Whether this plan creates the first tournament in an empty repository."""
        return self.base_state_version is None


@dataclass(frozen=True, slots=True)
class _Transition:
    target: Tournament
    details: AuditDetails


def _typed[InputT](arguments: object, input_type: type[InputT]) -> InputT:
    if not isinstance(arguments, input_type):
        raise TypeError(f"planner expected {input_type.__name__}, got {type(arguments).__name__}")
    return arguments


def plan_mutation(
    operation: str,
    arguments: object,
    *,
    base: Tournament | None,
    id_generator: IdGenerator,
) -> MutationPlan:
    """Purely plan one registered mutation against ``base`` (or the empty repository)."""
    entry = OPERATION_REGISTRY.get(operation)
    if not entry.is_mutation or entry.audit_operation is None:
        raise InvalidValueError("operation", f"{operation!r} is not a registered mutation")
    if operation == "create_tournament":
        transition = _plan_create_tournament(
            base,
            _typed(arguments, CreateTournamentInput),
            id_generator,
        )
        return MutationPlan(
            operation=entry.name,
            audit_operation=entry.audit_operation,
            confirmation_policy=entry.confirmation_policy,
            base_state_version=None,
            base_tournament_id=None,
            target=transition.target,
            details=transition.details,
        )
    if operation == "prepare_tournament":
        transition = _plan_prepare_tournament(
            base,
            _typed(arguments, PrepareTournamentInput),
            id_generator,
        )
        return MutationPlan(
            operation=entry.name,
            audit_operation=entry.audit_operation,
            confirmation_policy=entry.confirmation_policy,
            base_state_version=None,
            base_tournament_id=None,
            target=transition.target,
            details=transition.details,
        )
    if base is None:
        raise TournamentNotFoundError()
    transition = _dispatch_planner(operation, base, arguments, id_generator)
    return MutationPlan(
        operation=entry.name,
        audit_operation=entry.audit_operation,
        confirmation_policy=entry.confirmation_policy,
        base_state_version=base.state_version,
        base_tournament_id=base.id,
        target=transition.target,
        details=transition.details,
    )


def _dispatch_planner(
    operation: str,
    base: Tournament,
    arguments: object,
    id_generator: IdGenerator,
) -> _Transition:
    match operation:
        case "reconfigure_tournament":
            return _plan_reconfigure_tournament(base, _typed(arguments, ReconfigureTournamentInput))
        case "add_division":
            return _plan_add_division(base, _typed(arguments, AddDivisionInput), id_generator)
        case "rename_division":
            return _plan_rename_division(base, _typed(arguments, RenameDivisionInput))
        case "remove_division":
            return _plan_remove_division(base, _typed(arguments, RemoveDivisionInput))
        case "reorder_divisions":
            return _plan_reorder_divisions(base, _typed(arguments, ReorderDivisionsInput))
        case "add_player":
            return _plan_add_player(base, _typed(arguments, AddPlayerInput), id_generator)
        case "add_wespa_player":
            return _plan_add_wespa_player(
                base, _typed(arguments, AddWespaPlayerInput), id_generator
            )
        case "update_player":
            return _plan_update_player(base, _typed(arguments, UpdatePlayerInput))
        case "apply_wespa_player_record":
            return _plan_apply_wespa_player_record(
                base, _typed(arguments, ApplyWespaPlayerRecordInput)
            )
        case "mark_player_new_unrated":
            return _plan_mark_player_new_unrated(base, _typed(arguments, MarkPlayerNewUnratedInput))
        case "move_player":
            return _plan_move_player(base, _typed(arguments, MovePlayerInput))
        case "renumber_player":
            return _plan_renumber_player(base, _typed(arguments, RenumberPlayerInput))
        case "assign_player_board":
            return _plan_assign_player_board(base, _typed(arguments, AssignPlayerBoardInput))
        case "clear_player_board":
            return _plan_clear_player_board(base, _typed(arguments, ClearPlayerBoardInput))
        case "remove_player":
            return _plan_remove_player(base, _typed(arguments, RemovePlayerInput))
        case "start_tournament":
            return _plan_start_tournament(base, _typed(arguments, StartTournamentInput))
        case "complete_tournament":
            return _plan_complete_tournament(base, _typed(arguments, CompleteTournamentInput))
        case "reopen_tournament":
            return _plan_reopen_tournament(base, _typed(arguments, ReopenTournamentInput))
        case "withdraw_player":
            return _plan_withdraw_player(base, _typed(arguments, WithdrawPlayerInput))
        case "reinstate_player":
            return _plan_reinstate_player(base, _typed(arguments, ReinstatePlayerInput))
        case "create_round":
            return _plan_create_round(base, _typed(arguments, CreateRoundInput))
        case "set_draft_round":
            return _plan_set_draft_round(base, _typed(arguments, SetDraftRoundInput))
        case "pair_round":
            return _plan_pair_round(base, _typed(arguments, PairRoundInput))
        case "add_draft_board":
            return _plan_add_draft_board(base, _typed(arguments, AddDraftBoardInput))
        case "remove_draft_board":
            return _plan_remove_draft_board(base, _typed(arguments, RemoveDraftBoardInput))
        case "set_draft_board_players":
            return _plan_set_draft_board_players(base, _typed(arguments, SetDraftBoardPlayersInput))
        case "set_draft_board_number":
            return _plan_set_draft_board_number(base, _typed(arguments, SetDraftBoardNumberInput))
        case "set_draft_board_first_player":
            return _plan_set_draft_board_first_player(
                base, _typed(arguments, SetDraftBoardFirstPlayerInput)
            )
        case "add_draft_standalone_outcome":
            return _plan_add_draft_standalone_outcome(
                base, _typed(arguments, AddDraftStandaloneOutcomeInput)
            )
        case "remove_draft_standalone_outcome":
            return _plan_remove_draft_standalone_outcome(
                base, _typed(arguments, RemoveDraftStandaloneOutcomeInput)
            )
        case "start_round":
            return _plan_start_round(base, _typed(arguments, StartRoundInput))
        case "record_game_result":
            return _plan_record_game_result(base, _typed(arguments, RecordGameResultInput))
        case "record_no_show":
            return _plan_record_no_show(base, _typed(arguments, RecordNoShowInput))
        case "correct_game_result":
            return _plan_correct_game_result(base, _typed(arguments, CorrectGameResultInput))
        case "correct_bye_forfeit_spread":
            return _plan_correct_bye_forfeit_spread(
                base, _typed(arguments, CorrectByeForfeitSpreadInput)
            )
        case "correct_standalone_outcome_spread":
            return _plan_correct_standalone_outcome_spread(
                base, _typed(arguments, CorrectStandaloneOutcomeSpreadInput)
            )
        case "repair_round":
            return _plan_repair_round(base, _typed(arguments, RepairRoundInput))
        case "record_make_up_game":
            return _plan_record_make_up_game(base, _typed(arguments, RecordMakeUpGameInput))
        case "convert_game_to_bye_forfeit":
            return _plan_convert_game_to_bye_forfeit(
                base, _typed(arguments, ConvertGameToByeForfeitInput)
            )
        case _:
            raise InvalidValueError("operation", f"{operation!r} is not a registered mutation")


def commit_mutation_plan(
    plan: MutationPlan,
    *,
    repository: TournamentRepository,
    clock: Clock,
    context: RequestContext,
    extra_details: AuditDetails = (),
) -> Tournament:
    """Atomically commit a planned transition if the repository still matches its base.

    ``extra_details`` appends attribution or session metadata (for example a proposal
    identity) to the plan's own audit details without changing the previewed plan. The
    clock is read only after the base-state and detail checks succeed, and the audit entry
    is written together with the target snapshot. Applying a plan prepared for an older
    state version raises :class:`StaleStateError` without writing anything; applying a
    create plan to a non-empty repository raises :class:`TournamentAlreadyExistsError`
    without writing anything.
    """
    combined_details = tuple(plan.details)
    keys = {key for key, _ in combined_details}
    for key, _ in extra_details:
        if not key:
            raise ValueError("audit detail keys must not be empty")
        if key in keys:
            raise ValueError(f"duplicate audit detail key: {key}")
        keys.add(key)
    combined_details += tuple(extra_details)

    if plan.base_state_version is None:
        try:
            repository.get()
        except TournamentNotFoundError:
            pass
        else:
            raise TournamentAlreadyExistsError()
    else:
        current = repository.get()
        if current.state_version != plan.base_state_version or (
            plan.base_tournament_id is not None and current.id != plan.base_tournament_id
        ):
            raise StaleStateError(plan.base_state_version, current.state_version)

    audit_entry = AuditEntry(
        version=plan.target.state_version,
        timestamp=clock.now(),
        operation=plan.audit_operation,
        actor=context.actor,
        source=context.source,
        details=combined_details,
    )
    if plan.base_state_version is None:
        repository.create(plan.target, audit_entry)
    else:
        repository.save(
            plan.target,
            expected_version=plan.base_state_version,
            audit_entry=audit_entry,
        )
    return plan.target


# ---------------------------------------------------------------------------
# Pure planners for every registered mutation.
# ---------------------------------------------------------------------------


def _plan_create_tournament(
    base: Tournament | None,
    arguments: CreateTournamentInput,
    id_generator: IdGenerator,
) -> _Transition:
    tournament = Tournament.create(
        id=id_generator.new_tournament_id(),
        name=arguments.name,
        ruleset=arguments.ruleset,
        planned_rounds=arguments.planned_rounds,
        default_bye_spread=arguments.default_bye_spread,
        default_forfeit_spread=arguments.default_forfeit_spread,
    )
    if base is not None:
        raise TournamentAlreadyExistsError()
    details: AuditDetails = (
        ("name", tournament.name),
        ("ruleset_identifier", tournament.ruleset.identifier),
        ("ruleset_version", tournament.ruleset.version),
        ("planned_rounds", tournament.planned_rounds),
        ("default_bye_spread", tournament.default_bye_spread),
        ("default_forfeit_spread", tournament.default_forfeit_spread),
    )
    return _Transition(tournament, details)


def _plan_prepare_tournament(
    base: Tournament | None,
    arguments: PrepareTournamentInput,
    id_generator: IdGenerator,
) -> _Transition:
    if base is not None:
        raise TournamentAlreadyExistsError()
    if not isinstance(arguments.plan, TournamentPlan):
        raise InvalidOperationInputError(
            "prepare_tournament",
            f"expected TournamentPlan, got {type(arguments.plan).__name__}",
            field="plan",
        )
    tournament = prepare_tournament_from_plan(arguments.plan, id_generator=id_generator)
    prepared = tournament.prepared_plan
    assert prepared is not None
    details: AuditDetails = (
        ("name", tournament.name),
        ("ruleset_identifier", tournament.ruleset.identifier),
        ("ruleset_version", tournament.ruleset.version),
        ("planned_rounds", tournament.planned_rounds),
        ("default_bye_spread", tournament.default_bye_spread),
        ("default_forfeit_spread", tournament.default_forfeit_spread),
        ("plan_version", prepared.plan_version),
        ("plan_digest", prepared.digest),
        ("division_count", len(tournament.divisions)),
        (
            "player_count",
            sum(len(division.players) for division in tournament.divisions),
        ),
    )
    return _Transition(tournament, details)


def _plan_reconfigure_tournament(
    current: Tournament, arguments: ReconfigureTournamentInput
) -> _Transition:
    updated = current.reconfigure(
        name=arguments.name,
        ruleset=arguments.ruleset,
        planned_rounds=arguments.planned_rounds,
        default_bye_spread=arguments.default_bye_spread,
        default_forfeit_spread=arguments.default_forfeit_spread,
    )
    changed: list[tuple[str, AuditValue]] = []
    if arguments.name is not None:
        changed.append(("name", updated.name))
    if arguments.ruleset is not None:
        changed.append(("ruleset_identifier", updated.ruleset.identifier))
        changed.append(("ruleset_version", updated.ruleset.version))
    if arguments.planned_rounds is not None:
        changed.append(("planned_rounds", updated.planned_rounds))
    if arguments.default_bye_spread is not None:
        changed.append(("default_bye_spread", updated.default_bye_spread))
    if arguments.default_forfeit_spread is not None:
        changed.append(("default_forfeit_spread", updated.default_forfeit_spread))
    return _Transition(updated, tuple(changed))


def _plan_add_division(
    current: Tournament, arguments: AddDivisionInput, id_generator: IdGenerator
) -> _Transition:
    division_id = id_generator.new_division_id()
    updated = current.add_division(division_id, arguments.name)
    division = find_division(updated, division_id)
    details: AuditDetails = (
        ("division_id", str(division.id)),
        ("name", division.name),
    )
    return _Transition(updated, details)


def _plan_rename_division(current: Tournament, arguments: RenameDivisionInput) -> _Transition:
    updated = current.rename_division(arguments.division_id, arguments.name)
    division = find_division(updated, arguments.division_id)
    details: AuditDetails = (
        ("division_id", str(arguments.division_id)),
        ("name", division.name),
    )
    return _Transition(updated, details)


def _plan_remove_division(current: Tournament, arguments: RemoveDivisionInput) -> _Transition:
    updated = current.remove_division(arguments.division_id)
    details: AuditDetails = (("division_id", str(arguments.division_id)),)
    return _Transition(updated, details)


def _plan_reorder_divisions(current: Tournament, arguments: ReorderDivisionsInput) -> _Transition:
    updated = current.reorder_divisions(arguments.division_ids)
    details: AuditDetails = (
        (
            "division_ids",
            tuple(str(division_id) for division_id in arguments.division_ids),
        ),
    )
    return _Transition(updated, details)


def _plan_add_player(
    current: Tournament, arguments: AddPlayerInput, id_generator: IdGenerator
) -> _Transition:
    division = find_division(current, arguments.division_id)
    number = (
        next_available_number(division)
        if arguments.display_number is None
        else arguments.display_number
    )
    player_id = id_generator.new_player_id()
    updated = current.add_player(arguments.division_id, player_id, number, arguments.details)
    audit_details: AuditDetails = (
        ("division_id", str(arguments.division_id)),
        ("player_id", str(player_id)),
        ("display_number", number),
        ("name", arguments.details.name),
        ("wespa_id", arguments.details.wespa_id),
        ("rating", arguments.details.rating),
        ("country", arguments.details.country),
    )
    return _Transition(updated, audit_details)


def _plan_add_wespa_player(
    current: Tournament,
    arguments: AddWespaPlayerInput,
    id_generator: IdGenerator,
) -> _Transition:
    if not isinstance(arguments.record, WespaPlayerRecord):
        raise InvalidOperationInputError(
            "add_wespa_player",
            "record must be a WespaPlayerRecord",
            field="record",
        )
    record = arguments.record
    validation = WespaValidation(
        status=WespaValidationStatus.VERIFIED,
        source_url=record.source_url,
        retrieved_at=arguments.retrieved_at,
        snapshot_digest=record.snapshot_digest(),
    )
    details = PlayerDetails(
        name=record.name,
        wespa_id=record.player_id,
        rating=record.rating,
        country=record.country,
        wespa_validation=validation,
    )
    division = find_division(current, arguments.division_id)
    number = (
        next_available_number(division)
        if arguments.display_number is None
        else arguments.display_number
    )
    player_id = id_generator.new_player_id()
    updated = current.add_player(arguments.division_id, player_id, number, details)
    audit_details: AuditDetails = (
        ("division_id", str(arguments.division_id)),
        ("player_id", str(player_id)),
        ("display_number", number),
        ("name", details.name),
        ("wespa_id", details.wespa_id),
        ("rating", details.rating),
        ("country", details.country),
        ("wespa_validation_status", validation.status.value),
        ("wespa_source_url", validation.source_url),
        ("wespa_retrieved_at", arguments.retrieved_at.isoformat()),
        ("wespa_snapshot_digest", validation.snapshot_digest),
    )
    return _Transition(updated, audit_details)


def _plan_update_player(current: Tournament, arguments: UpdatePlayerInput) -> _Transition:
    updated = current.update_player(arguments.player_id, arguments.details)
    audit_details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("name", arguments.details.name),
        ("wespa_id", arguments.details.wespa_id),
        ("rating", arguments.details.rating),
        ("country", arguments.details.country),
    )
    return _Transition(updated, audit_details)


def _locate_player_details(current: Tournament, player_id: PlayerId) -> PlayerDetails:
    for division in current.divisions:
        for player in division.players:
            if player.id == player_id:
                return player.details
    raise PlayerNotFoundError(player_id)


def _plan_apply_wespa_player_record(
    current: Tournament,
    arguments: ApplyWespaPlayerRecordInput,
) -> _Transition:
    if not isinstance(arguments.record, WespaPlayerRecord):
        raise InvalidOperationInputError(
            "apply_wespa_player_record",
            "record must be a WespaPlayerRecord",
            field="record",
        )
    record = arguments.record
    validation = WespaValidation(
        status=WespaValidationStatus.VERIFIED,
        source_url=record.source_url,
        retrieved_at=arguments.retrieved_at,
        snapshot_digest=record.snapshot_digest(),
    )
    details = PlayerDetails(
        name=record.name,
        wespa_id=record.player_id,
        rating=record.rating,
        country=record.country,
        wespa_validation=validation,
    )
    updated = current.update_player(arguments.player_id, details)
    audit_details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("name", details.name),
        ("wespa_id", details.wespa_id),
        ("rating", details.rating),
        ("country", details.country),
        ("wespa_validation_status", validation.status.value),
        ("wespa_source_url", validation.source_url),
        ("wespa_retrieved_at", arguments.retrieved_at.isoformat()),
        ("wespa_snapshot_digest", validation.snapshot_digest),
    )
    return _Transition(updated, audit_details)


def _plan_mark_player_new_unrated(
    current: Tournament,
    arguments: MarkPlayerNewUnratedInput,
) -> _Transition:
    existing = _locate_player_details(current, arguments.player_id)
    details = PlayerDetails(
        name=existing.name,
        wespa_id=None,
        rating=existing.rating,
        country=existing.country,
        wespa_validation=WespaValidation(status=WespaValidationStatus.CONFIRMED_NEW),
    )
    updated = current.update_player(arguments.player_id, details)
    audit_details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("name", details.name),
        ("wespa_id", None),
        ("rating", details.rating),
        ("country", details.country),
        ("wespa_validation_status", details.wespa_validation.status.value),
        ("wespa_source_url", None),
        ("wespa_retrieved_at", None),
        ("wespa_snapshot_digest", None),
    )
    return _Transition(updated, audit_details)


def _plan_move_player(current: Tournament, arguments: MovePlayerInput) -> _Transition:
    if arguments.display_number is None:
        find_player_division(current, arguments.player_id)
        target = find_division(current, arguments.target_division_id)
        number = next_available_number(target, exclude_player_id=arguments.player_id)
    else:
        number = arguments.display_number

    updated = current.move_player(arguments.player_id, arguments.target_division_id, number)
    source = find_player_division(current, arguments.player_id)
    audit_details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("from_division_id", str(source.id)),
        ("to_division_id", str(arguments.target_division_id)),
        ("display_number", number),
    )
    return _Transition(updated, audit_details)


def _plan_renumber_player(current: Tournament, arguments: RenumberPlayerInput) -> _Transition:
    updated = current.renumber_player(arguments.player_id, arguments.display_number)
    division = find_player_division(updated, arguments.player_id)
    details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("division_id", str(division.id)),
        ("display_number", arguments.display_number),
    )
    return _Transition(updated, details)


def _plan_assign_player_board(
    current: Tournament, arguments: AssignPlayerBoardInput
) -> _Transition:
    before_division = find_player_division(current, arguments.player_id)
    before_player = _find_player(before_division, arguments.player_id)
    updated = current.assign_player_board(arguments.player_id, arguments.board_number)
    division = find_player_division(updated, arguments.player_id)
    details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("division_id", str(division.id)),
        ("before_fixed_board_number", before_player.fixed_board_number),
        ("fixed_board_number", arguments.board_number),
    )
    return _Transition(updated, details)


def _plan_clear_player_board(current: Tournament, arguments: ClearPlayerBoardInput) -> _Transition:
    before_division = find_player_division(current, arguments.player_id)
    before_player = _find_player(before_division, arguments.player_id)
    updated = current.clear_player_board(arguments.player_id)
    division = find_player_division(updated, arguments.player_id)
    details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("division_id", str(division.id)),
        ("before_fixed_board_number", before_player.fixed_board_number),
        ("fixed_board_number", None),
    )
    return _Transition(updated, details)


def _plan_remove_player(current: Tournament, arguments: RemovePlayerInput) -> _Transition:
    updated = current.remove_player(arguments.player_id)
    division = find_player_division(current, arguments.player_id)
    details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("division_id", str(division.id)),
    )
    return _Transition(updated, details)


def _plan_start_tournament(current: Tournament, arguments: StartTournamentInput) -> _Transition:
    del arguments
    updated = current.start()
    details: AuditDetails = (("status", updated.status.value),)
    return _Transition(updated, details)


def _plan_complete_tournament(
    current: Tournament, arguments: CompleteTournamentInput
) -> _Transition:
    del arguments
    updated = current.complete()
    details: AuditDetails = (("status", updated.status.value),)
    return _Transition(updated, details)


def _plan_reopen_tournament(current: Tournament, arguments: ReopenTournamentInput) -> _Transition:
    del arguments
    updated = current.reopen()
    details: AuditDetails = (
        ("before_status", current.status.value),
        ("after_status", updated.status.value),
    )
    return _Transition(updated, details)


def _plan_withdraw_player(current: Tournament, arguments: WithdrawPlayerInput) -> _Transition:
    updated = current.withdraw_player(
        arguments.player_id, opponents_get_bye=arguments.opponents_get_bye
    )
    before_division = find_player_division(current, arguments.player_id)
    after_division = find_player_division(updated, arguments.player_id)
    before_player = _find_player(before_division, arguments.player_id)
    after_player = _find_player(after_division, arguments.player_id)
    (
        affected_rounds,
        removed_boards,
        removed_standalone_outcomes,
        awarded_byes,
    ) = _withdrawal_changes(before_division, after_division)
    details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("division_id", str(before_division.id)),
        ("before_status", before_player.status.value),
        ("after_status", after_player.status.value),
        ("opponents_get_bye", arguments.opponents_get_bye),
        ("affected_rounds", affected_rounds),
        ("removed_boards", removed_boards),
        ("removed_standalone_outcomes", removed_standalone_outcomes),
        ("awarded_byes", awarded_byes),
    )
    return _Transition(updated, details)


def _plan_reinstate_player(current: Tournament, arguments: ReinstatePlayerInput) -> _Transition:
    updated = current.reinstate_player(arguments.player_id)
    before_division = find_player_division(current, arguments.player_id)
    after_division = find_player_division(updated, arguments.player_id)
    before_player = _find_player(before_division, arguments.player_id)
    after_player = _find_player(after_division, arguments.player_id)
    details: AuditDetails = (
        ("player_id", str(arguments.player_id)),
        ("division_id", str(before_division.id)),
        ("before_status", before_player.status.value),
        ("after_status", after_player.status.value),
    )
    return _Transition(updated, details)


def _plan_create_round(current: Tournament, arguments: CreateRoundInput) -> _Transition:
    updated = current.create_round(arguments.division_id, arguments.round_number)
    after_round = require_round(
        updated,
        arguments.division_id,
        len(find_division(updated, arguments.division_id).rounds),
    )
    details = tuple(
        _round_transition_details(None, after_round, arguments.division_id, after_round.number)
    )
    return _Transition(updated, details)


def _plan_set_draft_round(current: Tournament, arguments: SetDraftRoundInput) -> _Transition:
    updated = current.set_draft_round(
        arguments.division_id,
        arguments.round_number,
        arguments.boards,
        arguments.standalone_outcomes,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    details = tuple(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    return _Transition(updated, details)


def _plan_pair_round(current: Tournament, arguments: PairRoundInput) -> _Transition:
    if current.status is not TournamentStatus.IN_PROGRESS:
        raise TournamentNotInProgressError("pair a round", current.status.value)
    division = find_division(current, arguments.division_id)
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    if before_round.status is not RoundStatus.DRAFT:
        raise RoundStateError("pair a round", before_round.number, before_round.status.value)

    request = prepare_pairing_request_for_round(
        current,
        division,
        before_round,
        strategy=arguments.strategy,
        options=arguments.options,
        seed=arguments.seed,
        as_of_round=arguments.as_of_round,
    )
    result = generate_pairing(request)
    input_snapshot = serialize_request(request)
    boards, standalone_outcomes = translate_pairing_result(
        result,
        division=division,
        default_bye_spread=current.default_bye_spread,
    )
    provenance = PairingProvenance(
        ruleset=current.ruleset,
        strategy_identifier=arguments.strategy.identifier,
        strategy_version=arguments.strategy.version,
        input_snapshot=input_snapshot,
        seed=arguments.seed,
    )
    updated = current.set_paired_draft_round(
        arguments.division_id,
        arguments.round_number,
        boards,
        standalone_outcomes,
        provenance,
    )
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("strategy_identifier", arguments.strategy.identifier),
            ("strategy_version", arguments.strategy.version),
            ("ruleset_identifier", current.ruleset.identifier),
            ("ruleset_version", current.ruleset.version),
            ("seed", arguments.seed),
            ("as_of_round", request.as_of_round),
            (
                "input_snapshot_sha256",
                hashlib.sha256(input_snapshot.encode("utf-8")).hexdigest(),
            ),
            ("trace", serialize_trace(result.trace)),
        )
    )
    if isinstance(request.options, QuartileOptions):
        block_start = (
            before_round.number
            if request.options.block_start_round is None
            else request.options.block_start_round
        )
        details.extend(
            (
                ("block_start_round", block_start),
                ("round_offset", before_round.number - block_start + 1),
            )
        )
    fixed_by_player = {
        player.id: player.fixed_board_number
        for player in division.players
        if player.fixed_board_number is not None and player.status.value == "active"
    }
    fixed_choices: list[str] = []
    for board in boards:
        fixed_1 = fixed_by_player.get(board.players[0])
        fixed_2 = fixed_by_player.get(board.players[1])
        if fixed_1 is None or fixed_2 is None:
            continue
        second_player_id = (
            board.players[1] if board.first_player_id == board.players[0] else board.players[0]
        )
        fixed_choices.append(
            f"{board.players[0]}:{fixed_1}|{board.players[1]}:{fixed_2}|"
            f"second:{second_player_id}|chosen:{board.number}"
        )
    if fixed_choices:
        details.append(("fixed_board_choices", tuple(fixed_choices)))
    return _Transition(updated, tuple(details))


def _plan_add_draft_board(current: Tournament, arguments: AddDraftBoardInput) -> _Transition:
    updated = current.add_draft_board(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        arguments.player_1_id,
        arguments.player_2_id,
        first_player_id=arguments.first_player_id,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("board_number", arguments.board_number),
            ("player_1_id", str(arguments.player_1_id)),
            ("player_2_id", str(arguments.player_2_id)),
            (
                "first_player_id",
                (None if arguments.first_player_id is None else str(arguments.first_player_id)),
            ),
        )
    )
    return _Transition(updated, tuple(details))


def _plan_remove_draft_board(current: Tournament, arguments: RemoveDraftBoardInput) -> _Transition:
    updated = current.remove_draft_board(
        arguments.division_id, arguments.round_number, arguments.board_number
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_board = _find_board(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("board_number", arguments.board_number),
            ("player_1_id", str(before_board.players[0])),
            ("player_2_id", str(before_board.players[1])),
            (
                "first_player_id",
                (
                    None
                    if before_board.first_player_id is None
                    else str(before_board.first_player_id)
                ),
            ),
        )
    )
    return _Transition(updated, tuple(details))


def _plan_set_draft_board_players(
    current: Tournament, arguments: SetDraftBoardPlayersInput
) -> _Transition:
    updated = current.set_draft_board_players(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        arguments.player_1_id,
        arguments.player_2_id,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_board = _find_board(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    after_board = _find_board(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("board_number", arguments.board_number),
            (
                "before_players",
                (str(before_board.players[0]), str(before_board.players[1])),
            ),
            (
                "after_players",
                (str(after_board.players[0]), str(after_board.players[1])),
            ),
            (
                "before_first_player_id",
                (
                    None
                    if before_board.first_player_id is None
                    else str(before_board.first_player_id)
                ),
            ),
            (
                "after_first_player_id",
                (None if after_board.first_player_id is None else str(after_board.first_player_id)),
            ),
        )
    )
    return _Transition(updated, tuple(details))


def _plan_set_draft_board_number(
    current: Tournament, arguments: SetDraftBoardNumberInput
) -> _Transition:
    updated = current.set_draft_board_number(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        arguments.new_board_number,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("before_board_number", arguments.board_number),
            ("after_board_number", arguments.new_board_number),
        )
    )
    return _Transition(updated, tuple(details))


def _plan_set_draft_board_first_player(
    current: Tournament, arguments: SetDraftBoardFirstPlayerInput
) -> _Transition:
    updated = current.set_draft_board_first_player(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        arguments.first_player_id,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_board = _find_board(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    after_board = _find_board(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("board_number", arguments.board_number),
            (
                "players",
                (str(after_board.players[0]), str(after_board.players[1])),
            ),
            (
                "before_first_player_id",
                (
                    None
                    if before_board.first_player_id is None
                    else str(before_board.first_player_id)
                ),
            ),
            (
                "after_first_player_id",
                (None if after_board.first_player_id is None else str(after_board.first_player_id)),
            ),
        )
    )
    return _Transition(updated, tuple(details))


def _plan_add_draft_standalone_outcome(
    current: Tournament, arguments: AddDraftStandaloneOutcomeInput
) -> _Transition:
    updated = current.add_draft_standalone_outcome(
        arguments.division_id,
        arguments.round_number,
        arguments.player_id,
        arguments.kind,
        arguments.spread,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    after_outcome = _find_standalone_outcome(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.player_id,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("player_id", str(arguments.player_id)),
            ("kind", after_outcome.kind.value),
            ("before_spread", None),
            ("after_spread", after_outcome.spread),
        )
    )
    return _Transition(updated, tuple(details))


def _plan_remove_draft_standalone_outcome(
    current: Tournament, arguments: RemoveDraftStandaloneOutcomeInput
) -> _Transition:
    updated = current.remove_draft_standalone_outcome(
        arguments.division_id, arguments.round_number, arguments.player_id
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_outcome = _find_standalone_outcome(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.player_id,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("player_id", str(arguments.player_id)),
            ("kind", before_outcome.kind.value),
            ("before_spread", before_outcome.spread),
            ("after_spread", None),
        )
    )
    return _Transition(updated, tuple(details))


def _plan_start_round(current: Tournament, arguments: StartRoundInput) -> _Transition:
    updated = current.start_round(arguments.division_id, arguments.round_number)
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    details = tuple(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    return _Transition(updated, details)


def _plan_record_game_result(current: Tournament, arguments: RecordGameResultInput) -> _Transition:
    updated = current.record_game_result(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        arguments.score_1,
        arguments.score_2,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_board = _find_board(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    after_board = _find_board(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.append(("board_number", arguments.board_number))
    details.extend(_board_outcome_details("before", before_board))
    details.extend(_board_outcome_details("after", after_board))
    return _Transition(updated, tuple(details))


def _plan_record_no_show(current: Tournament, arguments: RecordNoShowInput) -> _Transition:
    updated = current.record_no_show(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        arguments.absent_player_id,
        bye_spread=arguments.bye_spread,
        forfeit_spread=arguments.forfeit_spread,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_board = _find_board(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    after_board = _find_board(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    after_outcome = after_board.outcome
    if not isinstance(after_outcome, ByeForfeitOutcome):
        raise InvalidValueError(
            "board_number",
            f"board {arguments.board_number} does not contain a bye/forfeit result",
        )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("board_number", arguments.board_number),
            ("absent_player_id", str(arguments.absent_player_id)),
            ("bye_player_id", str(after_outcome.bye_player_id)),
        )
    )
    details.extend(_board_outcome_details("before", before_board))
    details.extend(_board_outcome_details("after", after_board))
    return _Transition(updated, tuple(details))


def _plan_correct_game_result(
    current: Tournament, arguments: CorrectGameResultInput
) -> _Transition:
    updated = current.correct_game_result(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        arguments.score_1,
        arguments.score_2,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_board = _find_board(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    after_board = _find_board(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.append(("board_number", arguments.board_number))
    details.extend(_board_outcome_details("before", before_board))
    details.extend(_board_outcome_details("after", after_board))
    return _Transition(updated, tuple(details))


def _plan_correct_bye_forfeit_spread(
    current: Tournament, arguments: CorrectByeForfeitSpreadInput
) -> _Transition:
    updated = current.correct_bye_forfeit_spread(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        bye_spread=arguments.bye_spread,
        forfeit_spread=arguments.forfeit_spread,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_board = _find_board(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    after_board = _find_board(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.append(("board_number", arguments.board_number))
    details.extend(_board_outcome_details("before", before_board))
    details.extend(_board_outcome_details("after", after_board))
    return _Transition(updated, tuple(details))


def _plan_correct_standalone_outcome_spread(
    current: Tournament, arguments: CorrectStandaloneOutcomeSpreadInput
) -> _Transition:
    updated = current.correct_standalone_outcome_spread(
        arguments.division_id,
        arguments.round_number,
        arguments.player_id,
        arguments.spread,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_outcome = _find_standalone_outcome(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.player_id,
    )
    after_outcome = _find_standalone_outcome(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.player_id,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("player_id", str(arguments.player_id)),
            ("before_kind", before_outcome.kind.value),
            ("after_kind", after_outcome.kind.value),
            ("before_spread", before_outcome.spread),
            ("after_spread", after_outcome.spread),
        )
    )
    return _Transition(updated, tuple(details))


def _plan_repair_round(current: Tournament, arguments: RepairRoundInput) -> _Transition:
    updated = current.repair_round(
        arguments.division_id,
        arguments.round_number,
        arguments.boards,
        arguments.standalone_outcomes,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    details = tuple(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    return _Transition(updated, details)


def _plan_record_make_up_game(current: Tournament, arguments: RecordMakeUpGameInput) -> _Transition:
    updated = current.replace_no_show_with_game(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        arguments.score_1,
        arguments.score_2,
    )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    before_board = _find_board(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    after_board = _find_board(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.append(("board_number", arguments.board_number))
    details.extend(_board_outcome_details("before", before_board))
    details.extend(_board_outcome_details("after", after_board))
    return _Transition(updated, tuple(details))


def _plan_convert_game_to_bye_forfeit(
    current: Tournament, arguments: ConvertGameToByeForfeitInput
) -> _Transition:
    if current.status is not TournamentStatus.IN_PROGRESS:
        raise TournamentNotInProgressError(
            "convert a game to a bye/forfeit result", current.status.value
        )
    before_round = require_round(current, arguments.division_id, arguments.round_number)
    before_board = _find_board(
        before_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    if before_round.status is RoundStatus.DRAFT:
        raise RoundStateError(
            "convert a game to a bye/forfeit result",
            before_round.number,
            before_round.status.value,
        )
    if not isinstance(before_board.outcome, GameOutcome):
        raise InvalidValueError(
            "board_number",
            f"board {before_board.number} does not contain a recorded game result",
        )
    if arguments.forfeiting_player_id not in before_board.players:
        raise InvalidValueError("forfeiting_player_id", "must be one of the players on the board")
    bye_player_id = (
        before_board.players[1]
        if before_board.players[0] == arguments.forfeiting_player_id
        else before_board.players[0]
    )
    updated = current.replace_game_with_no_show(
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
        bye_player_id,
        bye_spread=arguments.bye_spread,
        forfeit_spread=arguments.forfeit_spread,
    )
    after_round = require_round(updated, arguments.division_id, arguments.round_number)
    after_board = _find_board(
        after_round,
        arguments.division_id,
        arguments.round_number,
        arguments.board_number,
    )
    details = list(
        _round_transition_details(
            before_round,
            after_round,
            arguments.division_id,
            arguments.round_number,
        )
    )
    details.extend(
        (
            ("board_number", arguments.board_number),
            ("forfeiting_player_id", str(arguments.forfeiting_player_id)),
            ("bye_player_id", str(bye_player_id)),
        )
    )
    details.extend(_board_outcome_details("before", before_board))
    details.extend(_board_outcome_details("after", after_board))
    return _Transition(updated, tuple(details))


# ---------------------------------------------------------------------------
# Shared lookup and audit-detail helpers.
# ---------------------------------------------------------------------------


def find_division(tournament: Tournament, division_id: DivisionId) -> Division:
    for division in tournament.divisions:
        if division.id == division_id:
            return division
    raise DivisionNotFoundError(division_id)


def require_round(tournament: Tournament, division_id: DivisionId, round_number: int) -> Round:
    division = find_division(tournament, division_id)
    for round_ in division.rounds:
        if round_.number == round_number:
            return round_
    raise RoundNotFoundError(division_id, round_number)


def find_player_division(tournament: Tournament, player_id: PlayerId) -> Division:
    for division in tournament.divisions:
        for player in division.players:
            if player.id == player_id:
                return division
    raise PlayerNotFoundError(player_id)


def next_available_number(
    division: Division,
    *,
    exclude_player_id: PlayerId | None = None,
) -> int:
    used = {player.display_number for player in division.players if player.id != exclude_player_id}
    number = 1
    while number in used:
        number += 1
    return number


def _outcome_type(outcome: GameOutcome | ByeForfeitOutcome | None) -> str | None:
    if outcome is None:
        return None
    if isinstance(outcome, GameOutcome):
        return "game"
    return "bye_forfeit"


def _outcome_token(outcome: GameOutcome | ByeForfeitOutcome | None) -> str:
    if outcome is None:
        return "none"
    if isinstance(outcome, GameOutcome):
        return f"game:{outcome.score_1}-{outcome.score_2}"
    return f"bye_forfeit:{outcome.bye_player_id}:{outcome.bye_spread}:{outcome.forfeit_spread}"


def _board_token(board: Board) -> str:
    first_player = "none" if board.first_player_id is None else str(board.first_player_id)
    return (
        f"board={board.number};players={board.players[0]},{board.players[1]};"
        f"first={first_player};outcome={_outcome_token(board.outcome)}"
    )


def _standalone_token(outcome: StandaloneOutcome) -> str:
    return f"player={outcome.player_id};kind={outcome.kind.value};spread={outcome.spread}"


def _participants_value(round_: Round | None) -> tuple[str, ...] | None:
    if round_ is None or round_.participants is None:
        return None
    return tuple(str(player_id) for player_id in round_.participants)


def _participants_token(round_: Round) -> str:
    if round_.participants is None:
        return "none"
    return ",".join(str(player_id) for player_id in round_.participants)


def _withdrawal_changes(
    before: Division,
    after: Division,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    affected_rounds: list[str] = []
    removed_boards: list[str] = []
    removed_standalone_outcomes: list[str] = []
    awarded_byes: list[str] = []
    for before_round, after_round in zip(before.rounds, after.rounds, strict=True):
        if before_round == after_round:
            continue
        affected_rounds.append(
            f"round={before_round.number};"
            f"before_status={before_round.status.value};"
            f"after_status={after_round.status.value};"
            f"before_participants={_participants_token(before_round)};"
            f"after_participants={_participants_token(after_round)}"
        )
        after_boards = {board.number: board for board in after_round.boards}
        for board in before_round.boards:
            if after_boards.get(board.number) != board:
                removed_boards.append(f"round={before_round.number};{_board_token(board)}")
        after_standalone = set(after_round.standalone_outcomes)
        for outcome in before_round.standalone_outcomes:
            if outcome not in after_standalone:
                removed_standalone_outcomes.append(
                    f"round={before_round.number};{_standalone_token(outcome)}"
                )
        before_standalone = set(before_round.standalone_outcomes)
        for outcome in after_round.standalone_outcomes:
            if outcome not in before_standalone:
                awarded_byes.append(f"round={after_round.number};{_standalone_token(outcome)}")
    return (
        tuple(affected_rounds),
        tuple(removed_boards),
        tuple(removed_standalone_outcomes),
        tuple(awarded_byes),
    )


def _round_transition_details(
    before: Round | None,
    after: Round | None,
    division_id: DivisionId,
    round_number: int,
) -> list[tuple[str, AuditValue]]:
    return [
        ("division_id", str(division_id)),
        ("round_number", round_number),
        ("before_status", None if before is None else before.status.value),
        ("after_status", None if after is None else after.status.value),
        ("before_participants", _participants_value(before)),
        ("after_participants", _participants_value(after)),
        (
            "before_boards",
            () if before is None else tuple(_board_token(board) for board in before.boards),
        ),
        (
            "after_boards",
            () if after is None else tuple(_board_token(board) for board in after.boards),
        ),
        (
            "before_standalone_outcomes",
            (
                ()
                if before is None
                else tuple(_standalone_token(item) for item in before.standalone_outcomes)
            ),
        ),
        (
            "after_standalone_outcomes",
            (
                ()
                if after is None
                else tuple(_standalone_token(item) for item in after.standalone_outcomes)
            ),
        ),
    ]


def _board_outcome_details(prefix: str, board: Board) -> list[tuple[str, AuditValue]]:
    outcome = board.outcome
    game = outcome if isinstance(outcome, GameOutcome) else None
    bye_forfeit = outcome if isinstance(outcome, ByeForfeitOutcome) else None
    return [
        (f"{prefix}_outcome_type", _outcome_type(outcome)),
        (f"{prefix}_player_1_id", str(board.players[0])),
        (f"{prefix}_player_2_id", str(board.players[1])),
        (
            f"{prefix}_first_player_id",
            None if board.first_player_id is None else str(board.first_player_id),
        ),
        (f"{prefix}_score_1", None if game is None else game.score_1),
        (f"{prefix}_score_2", None if game is None else game.score_2),
        (
            f"{prefix}_bye_player_id",
            None if bye_forfeit is None else str(bye_forfeit.bye_player_id),
        ),
        (f"{prefix}_bye_spread", None if bye_forfeit is None else bye_forfeit.bye_spread),
        (
            f"{prefix}_forfeit_spread",
            None if bye_forfeit is None else bye_forfeit.forfeit_spread,
        ),
    ]


def _find_player(division: Division, player_id: PlayerId) -> Player:
    for player in division.players:
        if player.id == player_id:
            return player
    raise PlayerNotFoundError(player_id)


def _find_board(
    round_: Round,
    division_id: DivisionId,
    round_number: int,
    board_number: int,
) -> Board:
    for board in round_.boards:
        if board.number == board_number:
            return board
    raise BoardNotFoundError(division_id, round_number, board_number)


def _find_standalone_outcome(
    round_: Round,
    division_id: DivisionId,
    round_number: int,
    player_id: PlayerId,
) -> StandaloneOutcome:
    for outcome in round_.standalone_outcomes:
        if outcome.player_id == player_id:
            return outcome
    raise InvalidValueError(
        "player_id",
        f"player {player_id} has no standalone outcome in round {round_number} "
        f"of division {division_id}",
    )
