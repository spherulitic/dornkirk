"""Deterministic simulation runner built on normal E6 proposal operations.

The runner prepares a fresh tournament through the normal ``prepare_tournament``
proposal, starts it with a confirming auto-approved proposal, and plays every
planned round through proposal operations only:

* execution order is **round-major across divisions in plan display order**:
  for round 1..planned_rounds, for each division in display order, create the
  round, pair it from the effective schedule policy, start it, and record every
  board result for that division round before advancing to the next division;
* after every division round completes, reusable invariants are checked before
  continuing; after all rounds the tournament is completed, standings are
  derived through the normal rules query, and final completion/standings
  invariants are checked;
* scripted overrides take precedence over deterministic dummy results; manual
  plan options are resolved from plan-local player keys to domain player IDs
  using the prepared/effective plan mapping; seeded pairing policies (seeded
  random and ranking strategies) with a fixed plan seed use that seed, otherwise
  a master-seed-derived seed is used and recorded (Quartile block continuations
  derive from their block-start round so all rounds in a block share one seed);
* every mutation runs through ``ProposalClient`` with a deterministic proposal
  ID, deterministic IDs/clock, ``ChangeSource.AUTOMATED`` attribution, and
  ``AutoConfirmHandler`` (``CONFIRM`` policy operations therefore always ask
  the handler; ``NONE`` policy operations execute without prompting);
* failures stop the run immediately, are captured as structured
  :class:`SimulationFailure` values with phase/operation/location/seed and
  preserved error type/message/diagnostics, and never bypass validation or
  leave malformed partial state.

No LLM, terminal, network, or filesystem access is required by the runner; the
optional ``database_path`` argument uses the real SQLite repository adapter.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import NoReturn
from uuid import UUID

from dornkirk.application import (
    Actor,
    AuditEntry,
    AutoConfirmHandler,
    ChangeSource,
    CompleteTournamentInput,
    ConfirmationPolicy,
    CreateRoundInput,
    GetTournamentPlanInput,
    InMemoryTournamentRepository,
    InvalidOperationInputError,
    MarkPlayerNewUnratedInput,
    PairingError,
    PairRoundInput,
    PrepareTournamentInput,
    ProposalClient,
    ProposalExecutionResult,
    RecordGameResultInput,
    RequestContext,
    StartRoundInput,
    StartTournamentInput,
    TournamentPlanView,
    TournamentRepository,
    TournamentService,
)
from dornkirk.application.pairing import (
    KingOfTheHillOptions as AppKingOfTheHillOptions,
)
from dornkirk.application.pairing import (
    ManualBoard as AppManualBoard,
)
from dornkirk.application.pairing import (
    ManualOptions as AppManualOptions,
)
from dornkirk.application.pairing import (
    PairingOptions,
)
from dornkirk.application.pairing import (
    QuartileOptions as AppQuartileOptions,
)
from dornkirk.application.pairing import (
    QueenOfTheHillOptions as AppQueenOfTheHillOptions,
)
from dornkirk.application.pairing import (
    RoundRobinOptions as AppRoundRobinOptions,
)
from dornkirk.application.pairing import (
    SeededRandomOptions as AppSeededRandomOptions,
)
from dornkirk.application.pairing import (
    SwissOptions as AppSwissOptions,
)
from dornkirk.application.plan import options_from_canonical_json
from dornkirk.domain import (
    BoardNotFoundError,
    DivisionId,
    DivisionPairingSchedule,
    PlayerId,
    Round,
    Tournament,
    TournamentId,
)
from dornkirk.pairing import Diagnostic, DiagnosticCode
from dornkirk.pairing import StrategyRef as PairingStrategyRef
from dornkirk.rules import DivisionStandings
from dornkirk.simulation.dummy import (
    DummyGameResult,
    DummyResultInput,
    build_dummy_input,
    generate_dummy_result,
)
from dornkirk.simulation.errors import ScenarioValidationError, ScriptedResultTargetError
from dornkirk.simulation.invariants import (
    InvariantViolation,
    check_tournament_invariants,
    derive_and_check_standings,
)
from dornkirk.simulation.scenario import (
    ScriptedResult,
    SimulationScenario,
)
from dornkirk.simulation.seeds import derive_pairing_seed
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import (
    FutureStrategyOptions,
    PlanValidationError,
    StrategyOptions,
    TournamentPlan,
    plan_digest,
    resolve_plan,
)
from dornkirk.tournament_plan import KingOfTheHillOptions as PlanKingOfTheHillOptions
from dornkirk.tournament_plan import ManualOptions as PlanManualOptions
from dornkirk.tournament_plan import QuartileOptions as PlanQuartileOptions
from dornkirk.tournament_plan import QueenOfTheHillOptions as PlanQueenOfTheHillOptions
from dornkirk.tournament_plan import RoundRobinOptions as PlanRoundRobinOptions
from dornkirk.tournament_plan import SeededRandomOptions as PlanSeededRandomOptions
from dornkirk.tournament_plan import SwissOptions as PlanSwissOptions

__all__ = [
    "SIMULATION_ACTOR",
    "SIMULATION_CONTEXT",
    "DeterministicClock",
    "DeterministicIdGenerator",
    "ExecutedProposalRecord",
    "PairingSeedRecord",
    "PairingSeedSource",
    "RecordedGameResult",
    "SimulationFailure",
    "SimulationPhase",
    "SimulationResultSource",
    "SimulationRunResult",
    "SimulationRunStatus",
    "SimulationRunner",
    "run_simulation",
]


class SimulationRunStatus(StrEnum):
    """Overall outcome of a simulation run."""

    COMPLETED = "completed"
    FAILED = "failed"


class SimulationPhase(StrEnum):
    """Stable phase classification for simulation failures."""

    REPOSITORY = "repository"
    SCENARIO = "scenario"
    PREPARE = "prepare"
    TOURNAMENT_START = "tournament_start"
    ROUND_CREATE = "round_create"
    PAIRING = "pairing"
    ROUND_START = "round_start"
    RESULT = "result"
    COMPLETION = "completion"
    INVARIANTS = "invariants"


class SimulationResultSource(StrEnum):
    """Whether a game result came from a scripted override or dummy generator."""

    SCRIPTED = "scripted"
    DUMMY = "dummy"


class PairingSeedSource(StrEnum):
    """Where an actual seeded-random pairing seed came from."""

    PLAN = "plan"
    DERIVED = "derived"


type SimulationContextValue = str | int | bool | tuple[str, ...] | None

SIMULATION_ACTOR = Actor("simulation-runner", "Deterministic Simulation Runner")
SIMULATION_CONTEXT = RequestContext(SIMULATION_ACTOR, ChangeSource.AUTOMATED)

_DEFAULT_CLOCK_START = datetime(2020, 1, 1, 12, 0, 0, tzinfo=UTC)


def _empty_sim_context() -> Mapping[str, SimulationContextValue]:
    return MappingProxyType({})


class DeterministicClock:
    """Deterministic clock returning a fixed start plus one second per call.

    The first ``now()`` call returns the configured start instant (default
    ``2020-01-01T12:00:00+00:00``) and each subsequent call advances by one
    second. It is independent of wall-clock time.
    """

    def __init__(self, start: datetime = _DEFAULT_CLOCK_START) -> None:
        if start.tzinfo is None or start.utcoffset() is None:
            raise ValueError("deterministic clock start must be timezone-aware")
        self._start = start
        self._calls = 0

    @property
    def calls(self) -> int:
        """Number of timestamps returned so far."""

        return self._calls

    def now(self) -> datetime:
        value = self._start + timedelta(seconds=self._calls)
        self._calls += 1
        return value


class DeterministicIdGenerator:
    """Deterministic identifier generator independent of random UUID4 values.

    Tournament IDs start at UUID integer ``1``, division IDs at ``10_000`` and
    player IDs at ``20_000``, incrementing by one for each allocated ID within a
    run. Separate runners create fresh generators.
    """

    def __init__(self) -> None:
        self._tournament_value = 0
        self._division_value = 9_999
        self._player_value = 19_999

    def new_tournament_id(self) -> TournamentId:
        self._tournament_value += 1
        return TournamentId(UUID(int=self._tournament_value))

    def new_division_id(self) -> DivisionId:
        self._division_value += 1
        return DivisionId(UUID(int=self._division_value))

    def new_player_id(self) -> PlayerId:
        self._player_value += 1
        return PlayerId(UUID(int=self._player_value))


@dataclass(frozen=True, slots=True)
class ExecutedProposalRecord:
    """One successfully executed E6 proposal from a simulation run."""

    proposal_id: str
    operation: str
    state_version: int
    confirmation_policy: ConfirmationPolicy


@dataclass(frozen=True, slots=True)
class PairingSeedRecord:
    """Actual seed used by one seeded pairing policy execution."""

    division_key: str
    round_number: int
    strategy_identifier: str
    strategy_version: str
    seed: int
    source: PairingSeedSource


@dataclass(frozen=True, slots=True)
class RecordedGameResult:
    """One game result applied through a ``record_game_result`` proposal."""

    division_key: str
    round_number: int
    board_number: int
    player_1_id: PlayerId
    player_2_id: PlayerId
    score_1: int
    score_2: int
    source: SimulationResultSource
    seed: int | None = None


@dataclass(frozen=True, slots=True)
class SimulationFailure:
    """Structured, reproducible failure from a simulation phase operation."""

    phase: SimulationPhase
    operation: str
    message: str
    master_seed: int
    code: str | None = None
    error_type: str | None = None
    seed: int | None = None
    division_key: str | None = None
    round_number: int | None = None
    board_number: int | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    context: Mapping[str, SimulationContextValue] = field(default_factory=_empty_sim_context)

    def __post_init__(self) -> None:
        if not self.message.strip():
            raise ValueError("simulation failure message must not be empty")
        frozen = {key: value for key, value in sorted(self.context.items())}
        object.__setattr__(self, "context", MappingProxyType(frozen))


@dataclass(frozen=True, slots=True)
class SimulationRunResult:
    """Complete deterministic result of one simulation run, success or failure."""

    status: SimulationRunStatus
    plan: TournamentPlan
    plan_digest: str
    scenario: SimulationScenario
    master_seed: int
    tournament_id: TournamentId | None
    tournament: Tournament | None
    audit_history: tuple[AuditEntry, ...]
    executed_proposals: tuple[ExecutedProposalRecord, ...]
    pairing_seeds: tuple[PairingSeedRecord, ...]
    dummy_inputs: tuple[DummyResultInput, ...]
    game_results: tuple[RecordedGameResult, ...]
    standings: tuple[DivisionStandings, ...]
    invariant_violations: tuple[InvariantViolation, ...]
    failures: tuple[SimulationFailure, ...]

    @property
    def ok(self) -> bool:
        """Whether the run completed without failures."""

        return self.status is SimulationRunStatus.COMPLETED and not self.failures

    @property
    def completed(self) -> bool:
        """Alias for :attr:`ok` used by callers asking about completion."""

        return self.ok

    @property
    def failure(self) -> SimulationFailure | None:
        """First structured failure, if any."""

        return self.failures[0] if self.failures else None


def _error_type(exc: Exception) -> str:
    return f"{type(exc).__module__}.{type(exc).__qualname__}"


def _context_value(value: object) -> SimulationContextValue | None:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, tuple):
        if all(isinstance(item, str) for item in value):
            return tuple(str(item) for item in value)
        return tuple(str(item) for item in value)
    if isinstance(value, list):
        return tuple(str(item) for item in value)
    if isinstance(value, (UUID, DivisionId, PlayerId, TournamentId)):
        return str(value)
    if hasattr(value, "value") and isinstance(value.value, str):
        return str(value)
    return str(value)


def _exception_context(exc: Exception) -> dict[str, SimulationContextValue]:
    context: dict[str, SimulationContextValue] = {}
    if isinstance(exc, PlanValidationError):
        context["path"] = exc.path
        context["validation_message"] = exc.message
    if isinstance(exc, ScenarioValidationError):
        context["path"] = exc.path
        context["validation_message"] = exc.message
    if isinstance(exc, InvalidOperationInputError):
        context["operation"] = exc.operation
        context["field"] = exc.field
        context["input_message"] = exc.message
    if isinstance(exc, PairingError):
        context["diagnostic_count"] = len(exc.diagnostics)
    if isinstance(exc, ScriptedResultTargetError):
        context["expected_players"] = tuple(exc.expected_players)
        context["actual_players"] = tuple(exc.actual_players)
    attribute_names = (
        "field",
        "message",
        "reasons",
        "action",
        "current_status",
        "round_number",
        "board_number",
        "division_id",
        "player_id",
        "expected_version",
        "actual_version",
        "proposal_id",
        "base_state_version",
        "current_state_version",
        "name",
        "path",
    )
    for attribute in attribute_names:
        if not hasattr(exc, attribute):
            continue
        try:
            raw = getattr(exc, attribute)
        except Exception:
            continue
        converted = _context_value(raw)
        if converted is not None and attribute not in context:
            context[attribute] = converted
    return context


def _failure_from_exception(
    master_seed: int,
    *,
    phase: SimulationPhase,
    operation: str,
    exc: Exception,
    seed: int | None = None,
    division_key: str | None = None,
    round_number: int | None = None,
    board_number: int | None = None,
    extra_context: Mapping[str, SimulationContextValue] | None = None,
    proposal_id: str | None = None,
) -> SimulationFailure:
    diagnostics = tuple(exc.diagnostics) if isinstance(exc, PairingError) else ()
    context = _exception_context(exc)
    if extra_context is not None:
        context.update(extra_context)
    if proposal_id is not None:
        context["proposal_id"] = proposal_id
    if diagnostics:
        code: str | None = diagnostics[0].code.value
    elif isinstance(exc, ScriptedResultTargetError):
        code = "scripted_target_mismatch"
    else:
        code = None
    return SimulationFailure(
        phase=phase,
        operation=operation,
        code=code,
        error_type=_error_type(exc),
        message=str(exc),
        master_seed=master_seed,
        seed=seed,
        division_key=division_key,
        round_number=round_number,
        board_number=board_number,
        diagnostics=diagnostics,
        context=context,
    )


class _RunAbort(Exception):
    """Internal control-flow signal after a structured failure is recorded."""


class _RunSession:
    def __init__(
        self,
        plan: TournamentPlan,
        scenario: SimulationScenario,
        repository: TournamentRepository,
    ) -> None:
        self.plan = plan
        self.scenario = scenario
        self.repository = repository
        self.plan_digest = plan_digest(plan)
        self.service = TournamentService(
            repository,
            clock=DeterministicClock(),
            id_generator=DeterministicIdGenerator(),
        )
        self._proposal_counter = 0
        self.client = ProposalClient(
            self.service,
            proposal_id_factory=self._next_proposal_id,
        )
        self.handler = AutoConfirmHandler()
        self.executed_proposals: list[ExecutedProposalRecord] = []
        self.pairing_seeds: list[PairingSeedRecord] = []
        self.dummy_inputs: list[DummyResultInput] = []
        self.game_results: list[RecordedGameResult] = []
        self.standings: list[DivisionStandings] = []
        self.invariant_violations: list[InvariantViolation] = []
        self.failures: list[SimulationFailure] = []

    def _next_proposal_id(self) -> str:
        self._proposal_counter += 1
        return f"sim-proposal-{self._proposal_counter:06d}"

    def _abort_failure(self, failure: SimulationFailure) -> NoReturn:
        self.failures.append(failure)
        raise _RunAbort

    def _abort_exception(
        self,
        *,
        phase: SimulationPhase,
        operation: str,
        exc: Exception,
        seed: int | None = None,
        division_key: str | None = None,
        round_number: int | None = None,
        board_number: int | None = None,
        extra_context: Mapping[str, SimulationContextValue] | None = None,
        proposal_id: str | None = None,
    ) -> NoReturn:
        self._abort_failure(
            _failure_from_exception(
                self.scenario.master_seed,
                phase=phase,
                operation=operation,
                exc=exc,
                seed=seed,
                division_key=division_key,
                round_number=round_number,
                board_number=board_number,
                extra_context=extra_context,
                proposal_id=proposal_id,
            )
        )

    def _seed_for_location(self, division_key: str | None, round_number: int | None) -> int | None:
        for record in reversed(self.pairing_seeds):
            if division_key is not None and record.division_key != division_key:
                continue
            if round_number is not None and record.round_number != round_number:
                continue
            return record.seed
        return None

    def _abort_invariants(self, violations: tuple[InvariantViolation, ...]) -> NoReturn:
        self.invariant_violations.extend(violations)
        for violation in violations:
            failure = SimulationFailure(
                phase=SimulationPhase.INVARIANTS,
                operation="check_invariants",
                code=violation.code.value,
                error_type="dornkirk.simulation.invariants.InvariantViolation",
                message=violation.message,
                master_seed=self.scenario.master_seed,
                seed=self._seed_for_location(violation.division_key, violation.round_number),
                division_key=violation.division_key,
                round_number=violation.round_number,
                board_number=violation.board_number,
                context={
                    "invariant_code": violation.code.value,
                    **dict(violation.context),
                },
            )
            self.failures.append(failure)
        raise _RunAbort

    def _validate_scenario_against_plan(self) -> None:
        try:
            resolved = resolve_plan(self.plan)
        except PlanValidationError as exc:
            self._abort_exception(
                phase=SimulationPhase.PREPARE,
                operation="prepare_tournament",
                exc=exc,
            )
        for index, scripted in enumerate(self.scenario.scripted_results):
            division = resolved.divisions_by_key.get(scripted.division_key)
            if division is None:
                self._abort_failure(
                    SimulationFailure(
                        phase=SimulationPhase.SCENARIO,
                        operation="validate_scenario",
                        code="invalid_scripted_target",
                        error_type="dornkirk.simulation.errors.ScenarioValidationError",
                        message=(
                            f"Scripted result {index} targets unknown division "
                            f"{scripted.division_key!r}."
                        ),
                        master_seed=self.scenario.master_seed,
                        division_key=scripted.division_key,
                        round_number=scripted.round_number,
                        board_number=scripted.board_number,
                        context={
                            "scenario_index": index,
                            "field": "scripted_results",
                            "reason": "unknown_division",
                        },
                    )
                )
            if scripted.round_number > self.plan.planned_rounds:
                self._abort_failure(
                    SimulationFailure(
                        phase=SimulationPhase.SCENARIO,
                        operation="validate_scenario",
                        code="invalid_scripted_target",
                        error_type="dornkirk.simulation.errors.ScenarioValidationError",
                        message=(
                            f"Scripted result {index} targets round {scripted.round_number} "
                            f"but the plan has {self.plan.planned_rounds} planned round(s)."
                        ),
                        master_seed=self.scenario.master_seed,
                        division_key=scripted.division_key,
                        round_number=scripted.round_number,
                        board_number=scripted.board_number,
                        context={
                            "scenario_index": index,
                            "field": "scripted_results.round",
                            "reason": "round_out_of_range",
                        },
                    )
                )
            if scripted.players is not None:
                roster_keys = {player.key for player in division.players}
                for player_index, player_key in enumerate(scripted.players):
                    if player_key not in roster_keys:
                        self._abort_failure(
                            SimulationFailure(
                                phase=SimulationPhase.SCENARIO,
                                operation="validate_scenario",
                                code="invalid_scripted_target",
                                error_type="dornkirk.simulation.errors.ScenarioValidationError",
                                message=(
                                    f"Scripted result {index} player {player_key!r} is not in "
                                    f"division {scripted.division_key!r}."
                                ),
                                master_seed=self.scenario.master_seed,
                                division_key=scripted.division_key,
                                round_number=scripted.round_number,
                                board_number=scripted.board_number,
                                context={
                                    "scenario_index": index,
                                    "field": f"scripted_results.players[{player_index}]",
                                    "player_key": player_key,
                                    "reason": "unknown_player",
                                },
                            )
                        )

    def _run_proposal(
        self,
        operation: str,
        arguments: object,
        *,
        phase: SimulationPhase,
        division_key: str | None = None,
        round_number: int | None = None,
        board_number: int | None = None,
        seed: int | None = None,
        seed_source: str | None = None,
    ) -> ProposalExecutionResult:
        extra_context: dict[str, SimulationContextValue] = {}
        if seed_source is not None:
            extra_context["seed_source"] = seed_source
        try:
            proposal = self.client.create_proposal(
                operation,
                arguments,
                context=SIMULATION_CONTEXT,
            )
        except Exception as exc:
            self._abort_exception(
                phase=phase,
                operation=operation,
                exc=exc,
                seed=seed,
                division_key=division_key,
                round_number=round_number,
                board_number=board_number,
                extra_context=extra_context or None,
            )
        proposal_id = proposal.proposal_id
        try:
            result = self.client.execute(proposal_id, handler=self.handler)
        except Exception as exc:
            self._abort_exception(
                phase=phase,
                operation=operation,
                exc=exc,
                seed=seed,
                division_key=division_key,
                round_number=round_number,
                board_number=board_number,
                extra_context=extra_context or None,
                proposal_id=proposal_id,
            )
        self.executed_proposals.append(
            ExecutedProposalRecord(
                proposal_id=proposal_id,
                operation=operation,
                state_version=result.state_version,
                confirmation_policy=proposal.confirmation_policy,
            )
        )
        return result

    def _seeded_policy_result(
        self,
        *,
        strategy: PairingStrategyRef,
        translated_options: PairingOptions,
        division_key: str,
        round_number: int,
        strategy_identifier: str,
        strategy_version: str,
        fixed_seed: int | None,
        seed_round: int,
    ) -> tuple[PairingStrategyRef, PairingOptions, int, str]:
        if fixed_seed is not None:
            if isinstance(fixed_seed, bool) or not isinstance(fixed_seed, int):
                diagnostic = Diagnostic(
                    code=DiagnosticCode.INVALID_SEED,
                    message="Seed must be an integer or None.",
                    context={"seed": str(fixed_seed)},
                )
                self._abort_exception(
                    phase=SimulationPhase.PAIRING,
                    operation="pair_round",
                    exc=PairingError((diagnostic,)),
                    division_key=division_key,
                    round_number=round_number,
                    extra_context={
                        "strategy": strategy_identifier,
                        "strategy_version": strategy_version,
                    },
                )
            actual_seed = fixed_seed
            seed_source = PairingSeedSource.PLAN
        else:
            actual_seed = derive_pairing_seed(
                self.scenario.master_seed,
                division_key,
                seed_round,
            )
            seed_source = PairingSeedSource.DERIVED
        self.pairing_seeds.append(
            PairingSeedRecord(
                division_key=division_key,
                round_number=round_number,
                strategy_identifier=strategy_identifier,
                strategy_version=strategy_version,
                seed=actual_seed,
                source=seed_source,
            )
        )
        return (
            strategy,
            translated_options,
            actual_seed,
            seed_source.value,
        )

    def _translate_policy(
        self,
        *,
        division_key: str,
        round_number: int,
        players_by_key: Mapping[str, PlayerId],
        strategy_identifier: str,
        strategy_version: str,
        options: StrategyOptions,
    ) -> tuple[PairingStrategyRef, PairingOptions, int | None, str | None]:
        strategy = PairingStrategyRef(strategy_identifier, strategy_version)
        if isinstance(options, PlanManualOptions):
            boards: list[AppManualBoard] = []
            for board in options.boards:
                try:
                    player_1 = players_by_key[board.players[0]]
                    player_2 = players_by_key[board.players[1]]
                    first_player = players_by_key[board.first_player]
                except KeyError as exc:
                    self._abort_failure(
                        SimulationFailure(
                            phase=SimulationPhase.PAIRING,
                            operation="pair_round",
                            code="invalid_manual_options",
                            error_type=_error_type(exc),
                            message=(
                                f"Manual options for division {division_key!r} round "
                                f"{round_number} reference unknown player key {exc}."
                            ),
                            master_seed=self.scenario.master_seed,
                            division_key=division_key,
                            round_number=round_number,
                            context={"missing_key": str(exc)},
                        )
                    )
                boards.append(
                    AppManualBoard(
                        players=(player_1, player_2),
                        first_player_id=first_player,
                    )
                )
            byes: list[PlayerId] = []
            for player_key in options.byes:
                try:
                    byes.append(players_by_key[player_key])
                except KeyError as exc:
                    self._abort_failure(
                        SimulationFailure(
                            phase=SimulationPhase.PAIRING,
                            operation="pair_round",
                            code="invalid_manual_options",
                            error_type=_error_type(exc),
                            message=(
                                f"Manual bye for division {division_key!r} round "
                                f"{round_number} references unknown player key {player_key!r}."
                            ),
                            master_seed=self.scenario.master_seed,
                            division_key=division_key,
                            round_number=round_number,
                            context={"missing_key": player_key},
                        )
                    )
            return (
                strategy,
                AppManualOptions(boards=tuple(boards), byes=tuple(byes)),
                None,
                None,
            )
        if isinstance(options, PlanSeededRandomOptions):
            return self._seeded_policy_result(
                strategy=strategy,
                translated_options=AppSeededRandomOptions(),
                division_key=division_key,
                round_number=round_number,
                strategy_identifier=strategy_identifier,
                strategy_version=strategy_version,
                fixed_seed=options.seed,
                seed_round=round_number,
            )
        if isinstance(options, PlanKingOfTheHillOptions):
            return self._seeded_policy_result(
                strategy=strategy,
                translated_options=AppKingOfTheHillOptions(),
                division_key=division_key,
                round_number=round_number,
                strategy_identifier=strategy_identifier,
                strategy_version=strategy_version,
                fixed_seed=options.seed,
                seed_round=round_number,
            )
        if isinstance(options, PlanQueenOfTheHillOptions):
            return self._seeded_policy_result(
                strategy=strategy,
                translated_options=AppQueenOfTheHillOptions(),
                division_key=division_key,
                round_number=round_number,
                strategy_identifier=strategy_identifier,
                strategy_version=strategy_version,
                fixed_seed=options.seed,
                seed_round=round_number,
            )
        if isinstance(options, PlanSwissOptions):
            return self._seeded_policy_result(
                strategy=strategy,
                translated_options=AppSwissOptions(
                    allowed_repeats=options.allowed_repeats,
                ),
                division_key=division_key,
                round_number=round_number,
                strategy_identifier=strategy_identifier,
                strategy_version=strategy_version,
                fixed_seed=options.seed,
                seed_round=round_number,
            )
        if isinstance(options, PlanQuartileOptions):
            block_start = options.block_start_round
            seed_round = (
                block_start
                if block_start is not None and block_start <= round_number
                else round_number
            )
            return self._seeded_policy_result(
                strategy=strategy,
                translated_options=AppQuartileOptions(
                    block_start_round=options.block_start_round,
                ),
                division_key=division_key,
                round_number=round_number,
                strategy_identifier=strategy_identifier,
                strategy_version=strategy_version,
                fixed_seed=options.seed,
                seed_round=seed_round,
            )
        if isinstance(options, PlanRoundRobinOptions):
            return (strategy, AppRoundRobinOptions(), None, None)
        if isinstance(options, FutureStrategyOptions):
            supported = tuple(
                sorted(
                    {
                        "manual",
                        "round_robin",
                        "seeded_random",
                        "king_of_the_hill",
                        "queen_of_the_hill",
                        "swiss",
                        "quartile",
                    }
                )
            )
            diagnostic = Diagnostic(
                code=DiagnosticCode.UNSUPPORTED_STRATEGY,
                message=(
                    f"Unknown pairing strategy {strategy_identifier!r}. Supported strategies: "
                    f"{', '.join(supported)}."
                ),
                context={
                    "strategy": strategy_identifier,
                    "version": strategy_version,
                    "supported_strategies": supported,
                },
            )
            self._abort_exception(
                phase=SimulationPhase.PAIRING,
                operation="pair_round",
                exc=PairingError((diagnostic,)),
                division_key=division_key,
                round_number=round_number,
                extra_context={
                    "strategy": strategy_identifier,
                    "strategy_version": strategy_version,
                },
            )
        self._abort_failure(
            SimulationFailure(
                phase=SimulationPhase.PAIRING,
                operation="pair_round",
                code="unsupported_strategy",
                error_type="dornkirk.simulation.errors.SimulationError",
                message=(
                    f"Unsupported strategy options type {type(options).__name__} for "
                    f"strategy {strategy_identifier!r}."
                ),
                master_seed=self.scenario.master_seed,
                division_key=division_key,
                round_number=round_number,
                context={"strategy": strategy_identifier, "strategy_version": strategy_version},
            )
        )

    def _resolve_scores(
        self,
        *,
        scripted: ScriptedResult,
        board_players: tuple[PlayerId, PlayerId],
        players_by_key: Mapping[str, PlayerId],
    ) -> tuple[int, int]:
        if scripted.players is None:
            return (scripted.score_1, scripted.score_2)
        expected_player_ids = (
            players_by_key[scripted.players[0]],
            players_by_key[scripted.players[1]],
        )
        if board_players[0] == expected_player_ids[0]:
            return (scripted.score_1, scripted.score_2)
        return (scripted.score_2, scripted.score_1)

    def _resolve_scripted_targets(
        self,
        *,
        division_id: DivisionId,
        division_key: str,
        round_number: int,
        round_: Round,
        players_by_key: Mapping[str, PlayerId],
    ) -> dict[int, ScriptedResult]:
        scripted_for_round = [
            item
            for item in self.scenario.scripted_results
            if item.division_key == division_key and item.round_number == round_number
        ]
        if not scripted_for_round:
            return {}
        boards_by_number = {board.number: board for board in round_.boards}
        resolved: dict[int, ScriptedResult] = {}
        for scripted in scripted_for_round:
            board = boards_by_number.get(scripted.board_number)
            if board is None:
                board_exc = BoardNotFoundError(
                    division_id,
                    round_number,
                    scripted.board_number,
                )
                self._abort_exception(
                    phase=SimulationPhase.RESULT,
                    operation="record_game_result",
                    exc=board_exc,
                    division_key=division_key,
                    round_number=round_number,
                    board_number=scripted.board_number,
                )
            if scripted.players is not None:
                expected_player_ids = (
                    players_by_key[scripted.players[0]],
                    players_by_key[scripted.players[1]],
                )
                if set(expected_player_ids) != set(board.players):
                    actual_key_1 = next(
                        key
                        for key, player_id in players_by_key.items()
                        if player_id == board.players[0]
                    )
                    actual_key_2 = next(
                        key
                        for key, player_id in players_by_key.items()
                        if player_id == board.players[1]
                    )
                    target_exc = ScriptedResultTargetError(
                        division_key=division_key,
                        round_number=round_number,
                        board_number=scripted.board_number,
                        expected_players=scripted.players,
                        actual_players=(actual_key_1, actual_key_2),
                    )
                    self._abort_exception(
                        phase=SimulationPhase.RESULT,
                        operation="record_game_result",
                        exc=target_exc,
                        division_key=division_key,
                        round_number=round_number,
                        board_number=scripted.board_number,
                    )
            resolved[board.number] = scripted
        return resolved

    def _check_round_invariants(
        self,
        division_keys: Mapping[DivisionId, str],
    ) -> None:
        tournament = self.service.get_tournament()
        violations = check_tournament_invariants(
            tournament,
            plan=self.plan,
            division_keys=division_keys,
            require_completed=False,
            require_pairing_provenance=True,
        )
        if violations:
            self._abort_invariants(violations)

    def _play_division_round(
        self,
        *,
        division_id: DivisionId,
        division_key: str,
        round_number: int,
        players_by_key: Mapping[str, PlayerId],
        ratings_by_player: Mapping[PlayerId, int | None],
        schedule_by_division: Mapping[DivisionId, DivisionPairingSchedule],
        division_keys: Mapping[DivisionId, str],
    ) -> None:
        self._run_proposal(
            "create_round",
            CreateRoundInput(division_id=division_id, round_number=round_number),
            phase=SimulationPhase.ROUND_CREATE,
            division_key=division_key,
            round_number=round_number,
        )
        schedule = schedule_by_division.get(division_id)
        if schedule is None:
            self._abort_failure(
                SimulationFailure(
                    phase=SimulationPhase.PAIRING,
                    operation="pair_round",
                    code="missing_schedule_policy",
                    error_type="dornkirk.simulation.errors.SimulationError",
                    message=f"Division {division_key!r} has no stored pairing schedule.",
                    master_seed=self.scenario.master_seed,
                    division_key=division_key,
                    round_number=round_number,
                )
            )
        policy = schedule.policy_for(round_number)
        if policy is None:
            self._abort_failure(
                SimulationFailure(
                    phase=SimulationPhase.PAIRING,
                    operation="pair_round",
                    code="missing_schedule_policy",
                    error_type="dornkirk.simulation.errors.SimulationError",
                    message=(
                        f"Division {division_key!r} round {round_number} has no schedule policy."
                    ),
                    master_seed=self.scenario.master_seed,
                    division_key=division_key,
                    round_number=round_number,
                )
            )
        try:
            options = options_from_canonical_json(
                policy.strategy_identifier,
                policy.strategy_version,
                policy.options_json,
                path=f"division[{division_id}].round[{round_number}].options",
            )
        except Exception as exc:
            self._abort_exception(
                phase=SimulationPhase.PAIRING,
                operation="pair_round",
                exc=exc,
                division_key=division_key,
                round_number=round_number,
            )
        strategy, translated_options, actual_seed, seed_source = self._translate_policy(
            division_key=division_key,
            round_number=round_number,
            players_by_key=players_by_key,
            strategy_identifier=policy.strategy_identifier,
            strategy_version=policy.strategy_version,
            options=options,
        )
        self._run_proposal(
            "pair_round",
            PairRoundInput(
                division_id=division_id,
                round_number=round_number,
                strategy=strategy,
                options=translated_options,
                seed=actual_seed,
                as_of_round=policy.as_of_round,
            ),
            phase=SimulationPhase.PAIRING,
            division_key=division_key,
            round_number=round_number,
            seed=actual_seed,
            seed_source=seed_source,
        )
        start_result = self._run_proposal(
            "start_round",
            StartRoundInput(division_id=division_id, round_number=round_number),
            phase=SimulationPhase.ROUND_START,
            division_key=division_key,
            round_number=round_number,
            seed=actual_seed,
            seed_source=seed_source,
        )
        round_ = _find_round(start_result.tournament, division_id, round_number)
        if round_ is None:
            self._abort_failure(
                SimulationFailure(
                    phase=SimulationPhase.ROUND_START,
                    operation="start_round",
                    code="round_missing_after_start",
                    error_type="dornkirk.simulation.errors.SimulationError",
                    message=(
                        f"Round {round_number} was not found in division {division_key!r} "
                        "after start."
                    ),
                    master_seed=self.scenario.master_seed,
                    seed=actual_seed,
                    division_key=division_key,
                    round_number=round_number,
                )
            )
        scripted_by_board = self._resolve_scripted_targets(
            division_id=division_id,
            division_key=division_key,
            round_number=round_number,
            round_=round_,
            players_by_key=players_by_key,
        )
        for board in round_.boards:
            scripted = scripted_by_board.get(board.number)
            result_source: SimulationResultSource
            result_seed: int | None
            if scripted is not None:
                score_1, score_2 = self._resolve_scores(
                    scripted=scripted,
                    board_players=board.players,
                    players_by_key=players_by_key,
                )
                result_source = SimulationResultSource.SCRIPTED
                result_seed = None
            else:
                player_1_id, player_2_id = board.players
                dummy_input = build_dummy_input(
                    self.scenario.master_seed,
                    self.scenario.dummy_results,
                    division_key=division_key,
                    round_number=round_number,
                    board_number=board.number,
                    player_1_id=str(player_1_id),
                    player_2_id=str(player_2_id),
                    player_1_rating=ratings_by_player.get(player_1_id),
                    player_2_rating=ratings_by_player.get(player_2_id),
                )
                self.dummy_inputs.append(dummy_input)
                dummy_result: DummyGameResult = generate_dummy_result(dummy_input)
                score_1, score_2 = dummy_result.score_1, dummy_result.score_2
                result_source = SimulationResultSource.DUMMY
                result_seed = dummy_input.derived_seed
            self._run_proposal(
                "record_game_result",
                RecordGameResultInput(
                    division_id=division_id,
                    round_number=round_number,
                    board_number=board.number,
                    score_1=score_1,
                    score_2=score_2,
                ),
                phase=SimulationPhase.RESULT,
                division_key=division_key,
                round_number=round_number,
                board_number=board.number,
                seed=result_seed,
                seed_source=None if result_seed is None else "dummy-derived",
            )
            self.game_results.append(
                RecordedGameResult(
                    division_key=division_key,
                    round_number=round_number,
                    board_number=board.number,
                    player_1_id=board.players[0],
                    player_2_id=board.players[1],
                    score_1=score_1,
                    score_2=score_2,
                    source=result_source,
                    seed=result_seed,
                )
            )
        self._check_round_invariants(division_keys)

    def _check_final_invariants(
        self,
        tournament: Tournament,
        view: TournamentPlanView,
        division_keys: Mapping[DivisionId, str],
    ) -> None:
        violations: list[InvariantViolation] = []
        standings: list[DivisionStandings] = []
        for division in view.divisions:
            check = derive_and_check_standings(
                tournament,
                division.division_id,
                division_key=division.key,
            )
            if check.standings is not None:
                standings.append(check.standings)
            violations.extend(check.violations)
        violations.extend(
            check_tournament_invariants(
                tournament,
                plan=self.plan,
                division_keys=division_keys,
                require_completed=True,
                require_pairing_provenance=True,
            )
        )
        self.standings = standings
        if violations:
            self._abort_invariants(tuple(violations))

    def execute(self) -> None:
        self._validate_scenario_against_plan()
        self._run_proposal(
            "prepare_tournament",
            PrepareTournamentInput(plan=self.plan),
            phase=SimulationPhase.PREPARE,
        )
        # Simulation rosters are synthetic test data, so explicitly confirm each
        # placeholder player as new/unrated before exercising the real start gate.
        prepared = self.service.get_tournament()
        for prepared_division in prepared.divisions:
            for prepared_player in prepared_division.players:
                self._run_proposal(
                    "mark_player_new_unrated",
                    MarkPlayerNewUnratedInput(prepared_player.id),
                    phase=SimulationPhase.TOURNAMENT_START,
                )
        self._run_proposal(
            "start_tournament",
            StartTournamentInput(),
            phase=SimulationPhase.TOURNAMENT_START,
        )
        try:
            view_value = self.client.query("get_tournament_plan", GetTournamentPlanInput())
        except Exception as exc:
            self._abort_exception(
                phase=SimulationPhase.PREPARE,
                operation="get_tournament_plan",
                exc=exc,
            )
        if not isinstance(view_value, TournamentPlanView):
            self._abort_failure(
                SimulationFailure(
                    phase=SimulationPhase.PREPARE,
                    operation="get_tournament_plan",
                    code="invalid_plan_view",
                    error_type="TypeError",
                    message="get_tournament_plan query returned an unexpected value.",
                    master_seed=self.scenario.master_seed,
                )
            )
        view = view_value
        if view.effective_plan is None or view.missing_schedule:
            self._abort_failure(
                SimulationFailure(
                    phase=SimulationPhase.PREPARE,
                    operation="get_tournament_plan",
                    code="incomplete_effective_plan",
                    error_type="dornkirk.simulation.errors.SimulationError",
                    message="Prepared tournament does not have a complete effective plan.",
                    master_seed=self.scenario.master_seed,
                    context={
                        "missing_schedule_count": len(view.missing_schedule),
                    },
                )
            )
        schedule_by_division = {schedule.division_id: schedule for schedule in view.schedule}
        division_keys = {division.division_id: division.key for division in view.divisions}
        for round_number in range(1, self.plan.planned_rounds + 1):
            for division in view.divisions:
                players_by_key = {player.key: player.player_id for player in division.players}
                ratings_by_player = {
                    player.player_id: player.details.rating for player in division.players
                }
                self._play_division_round(
                    division_id=division.division_id,
                    division_key=division.key,
                    round_number=round_number,
                    players_by_key=players_by_key,
                    ratings_by_player=ratings_by_player,
                    schedule_by_division=schedule_by_division,
                    division_keys=division_keys,
                )
        self._run_proposal(
            "complete_tournament",
            CompleteTournamentInput(),
            phase=SimulationPhase.COMPLETION,
        )
        tournament = self.service.get_tournament()
        self._check_final_invariants(tournament, view, division_keys)

    def build_result(self) -> SimulationRunResult:
        tournament: Tournament | None
        try:
            tournament = self.service.get_tournament()
        except Exception:
            tournament = None
        audit: tuple[AuditEntry, ...]
        if tournament is None:
            audit = ()
        else:
            try:
                audit = self.service.audit_history()
            except Exception:
                audit = ()
        status = SimulationRunStatus.COMPLETED if not self.failures else SimulationRunStatus.FAILED
        return SimulationRunResult(
            status=status,
            plan=self.plan,
            plan_digest=self.plan_digest,
            scenario=self.scenario,
            master_seed=self.scenario.master_seed,
            tournament_id=None if tournament is None else tournament.id,
            tournament=tournament,
            audit_history=audit,
            executed_proposals=tuple(self.executed_proposals),
            pairing_seeds=tuple(self.pairing_seeds),
            dummy_inputs=tuple(self.dummy_inputs),
            game_results=tuple(self.game_results),
            standings=tuple(self.standings),
            invariant_violations=tuple(self.invariant_violations),
            failures=tuple(self.failures),
        )


def _find_round(
    tournament: Tournament,
    division_id: DivisionId,
    round_number: int,
) -> Round | None:
    for division in tournament.divisions:
        if division.id != division_id:
            continue
        for round_ in division.rounds:
            if round_.number == round_number:
                return round_
    return None


class SimulationRunner:
    """Deterministic simulation runner for fresh tournaments.

    Each :meth:`run` call uses a fresh tournament service, a deterministic clock
    and ID generator, a deterministic proposal ID sequence, and an
    :class:`~dornkirk.application.proposals.AutoConfirmHandler`. Supply one of
    an existing fresh repository, a repository factory, or a new SQLite
    database path; with none supplied a fresh in-memory repository is used.
    """

    def run(
        self,
        plan: TournamentPlan,
        scenario: SimulationScenario,
        *,
        repository: TournamentRepository | None = None,
        database_path: str | Path | None = None,
        repository_factory: Callable[[], TournamentRepository] | None = None,
    ) -> SimulationRunResult:
        """Run one fresh tournament simulation and return its structured result."""

        if not isinstance(plan, TournamentPlan):
            raise TypeError(f"plan must be a TournamentPlan, got {type(plan).__name__}")
        if not isinstance(scenario, SimulationScenario):
            raise TypeError(f"scenario must be a SimulationScenario, got {type(scenario).__name__}")
        supplied = sum(item is not None for item in (repository, database_path, repository_factory))
        if supplied > 1:
            raise ValueError(
                "supply at most one of repository, database_path, or repository_factory"
            )
        if database_path is not None:
            try:
                sqlite_repository = SqliteTournamentRepository.create_file(database_path)
            except Exception as exc:
                return self._failure_result(
                    plan,
                    scenario,
                    _failure_from_exception(
                        scenario.master_seed,
                        phase=SimulationPhase.REPOSITORY,
                        operation="create_repository",
                        exc=exc,
                    ),
                )
            try:
                return self._run_with_repository(plan, scenario, sqlite_repository)
            finally:
                sqlite_repository.close()
        if repository_factory is not None:
            try:
                created_repository = repository_factory()
            except Exception as exc:
                return self._failure_result(
                    plan,
                    scenario,
                    _failure_from_exception(
                        scenario.master_seed,
                        phase=SimulationPhase.REPOSITORY,
                        operation="create_repository",
                        exc=exc,
                    ),
                )
            return self._run_with_repository(plan, scenario, created_repository)
        selected_repository = InMemoryTournamentRepository() if repository is None else repository
        return self._run_with_repository(plan, scenario, selected_repository)

    @staticmethod
    def _run_with_repository(
        plan: TournamentPlan,
        scenario: SimulationScenario,
        repository: TournamentRepository,
    ) -> SimulationRunResult:
        session = _RunSession(plan, scenario, repository)
        with contextlib.suppress(_RunAbort):
            session.execute()
        return session.build_result()

    @staticmethod
    def _failure_result(
        plan: TournamentPlan,
        scenario: SimulationScenario,
        failure: SimulationFailure,
    ) -> SimulationRunResult:
        try:
            digest = plan_digest(plan)
        except Exception:
            digest = ""
        return SimulationRunResult(
            status=SimulationRunStatus.FAILED,
            plan=plan,
            plan_digest=digest,
            scenario=scenario,
            master_seed=scenario.master_seed,
            tournament_id=None,
            tournament=None,
            audit_history=(),
            executed_proposals=(),
            pairing_seeds=(),
            dummy_inputs=(),
            game_results=(),
            standings=(),
            invariant_violations=(),
            failures=(failure,),
        )


def run_simulation(
    plan: TournamentPlan,
    scenario: SimulationScenario,
    *,
    repository: TournamentRepository | None = None,
    database_path: str | Path | None = None,
    repository_factory: Callable[[], TournamentRepository] | None = None,
) -> SimulationRunResult:
    """Convenience entry point for :meth:`SimulationRunner.run`."""

    return SimulationRunner().run(
        plan,
        scenario,
        repository=repository,
        database_path=database_path,
        repository_factory=repository_factory,
    )
