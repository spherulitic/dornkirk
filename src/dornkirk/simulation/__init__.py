"""Deterministic, non-LLM simulation of tournaments through E6 proposals.

This package separates pure scenario, seed, PRNG, dummy-result, and invariant
models from the application-layer simulation runner. Scenarios are test-only
and never persisted in real tournament state. The runner uses only normal
application/proposal operations and supports in-memory repositories or the real
SQLite repository adapter.
"""

from dornkirk.simulation.dummy import (
    DUMMY_ALGORITHM_VERSION,
    DummyGameResult,
    DummyResultInput,
    build_dummy_input,
    derive_dummy_seed,
    generate_dummy_result,
    rating_influence_basis_points,
)
from dornkirk.simulation.errors import (
    ScenarioParseError,
    ScenarioValidationError,
    ScriptedResultTargetError,
    SimulationError,
)
from dornkirk.simulation.invariants import (
    InvariantCode,
    InvariantContextValue,
    InvariantViolation,
    StandingsCheckResult,
    check_round_invariants,
    check_standings_invariants,
    check_tournament_invariants,
    derive_and_check_standings,
)
from dornkirk.simulation.prng import MASK_64, SimulationRandom
from dornkirk.simulation.runner import (
    SIMULATION_ACTOR,
    SIMULATION_CONTEXT,
    DeterministicClock,
    DeterministicIdGenerator,
    ExecutedProposalRecord,
    PairingSeedRecord,
    PairingSeedSource,
    RecordedGameResult,
    SimulationContextValue,
    SimulationFailure,
    SimulationPhase,
    SimulationResultSource,
    SimulationRunner,
    SimulationRunResult,
    SimulationRunStatus,
    run_simulation,
)
from dornkirk.simulation.scenario import (
    SCENARIO_VERSION,
    DummyResultOptions,
    ScriptedResult,
    SimulationScenario,
    load_scenario_toml,
    parse_scenario_json,
    parse_scenario_toml,
)
from dornkirk.simulation.seeds import (
    DUMMY_RESULT_SEED_PURPOSE,
    PAIRING_SEED_PURPOSE,
    SEED_DERIVATION_VERSION,
    derive_pairing_seed,
    derive_seed,
)

__all__ = [
    "DUMMY_ALGORITHM_VERSION",
    "DUMMY_RESULT_SEED_PURPOSE",
    "MASK_64",
    "PAIRING_SEED_PURPOSE",
    "SCENARIO_VERSION",
    "SEED_DERIVATION_VERSION",
    "SIMULATION_ACTOR",
    "SIMULATION_CONTEXT",
    "DeterministicClock",
    "DeterministicIdGenerator",
    "DummyGameResult",
    "DummyResultInput",
    "DummyResultOptions",
    "ExecutedProposalRecord",
    "InvariantCode",
    "InvariantContextValue",
    "InvariantViolation",
    "PairingSeedRecord",
    "PairingSeedSource",
    "RecordedGameResult",
    "ScenarioParseError",
    "ScenarioValidationError",
    "ScriptedResult",
    "ScriptedResultTargetError",
    "SimulationContextValue",
    "SimulationError",
    "SimulationFailure",
    "SimulationPhase",
    "SimulationRandom",
    "SimulationResultSource",
    "SimulationRunResult",
    "SimulationRunStatus",
    "SimulationRunner",
    "SimulationScenario",
    "StandingsCheckResult",
    "build_dummy_input",
    "check_round_invariants",
    "check_standings_invariants",
    "check_tournament_invariants",
    "derive_and_check_standings",
    "derive_dummy_seed",
    "derive_pairing_seed",
    "derive_seed",
    "generate_dummy_result",
    "load_scenario_toml",
    "parse_scenario_json",
    "parse_scenario_toml",
    "rating_influence_basis_points",
    "run_simulation",
]
