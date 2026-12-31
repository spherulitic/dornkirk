"""Pure tournament plan model, TOML/JSON format, grouping, and schedule resolution.

Supports the baseline strategies plus E5 ranked/Quartile schedules:
``king_of_the_hill``, ``queen_of_the_hill``, ``swiss`` (hard repeat cap and
optional fixed seed), and ``quartile`` (optional ``block_start_round`` and
fixed seed), with optional per-entry ``as_of_round`` snapshot selection.
Plans describe intended tournament setup and schedule defaults only; runtime
pairing seeds are separate from plan seed fields and fixed plan seeds win only
in simulation unless passed explicitly to ``pair_round``. This package has no
storage, database, application-service, LLM, or UI dependency and never
contains results, dummy-result settings, or simulation scripting.
"""

from dornkirk.tournament_plan.errors import PlanError, PlanParseError, PlanValidationError
from dornkirk.tournament_plan.grouping import (
    ResolvedDivision,
    ResolvedGrouping,
    ResolvedPlayer,
    resolve_explicit_grouping,
    resolve_grouping,
    resolve_rating_grouping,
)
from dornkirk.tournament_plan.models import (
    KING_OF_THE_HILL_STRATEGY,
    MANUAL_STRATEGY,
    PLAN_VERSION,
    QUARTILE_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    ROUND_ROBIN_STRATEGY,
    SEEDED_RANDOM_STRATEGY,
    SWISS_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    FutureStrategyOptions,
    GroupingConfig,
    KingOfTheHillOptions,
    ManualBoard,
    ManualOptions,
    PlanOptionValue,
    PlanPlayer,
    PlayerDetails,
    QuartileOptions,
    QueenOfTheHillOptions,
    RatingGroupingConfig,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    RulesetRef,
    ScheduleConfig,
    ScheduleEntry,
    SeededRandomOptions,
    StrategyOptions,
    StrategyRef,
    SwissOptions,
    TournamentPlan,
)
from dornkirk.tournament_plan.schedule import (
    ResolvedDivisionSchedule,
    ResolvedPlan,
    ResolvedRoundPolicy,
    resolve_plan,
    resolve_schedule,
)
from dornkirk.tournament_plan.serialization import (
    emit_plan_toml,
    load_plan_toml,
    parse_plan_json,
    parse_plan_toml,
    plan_digest,
    plan_to_mapping,
    serialize_plan_json,
)

__all__ = [
    "KING_OF_THE_HILL_STRATEGY",
    "MANUAL_STRATEGY",
    "PLAN_VERSION",
    "QUARTILE_STRATEGY",
    "QUEEN_OF_THE_HILL_STRATEGY",
    "ROUND_ROBIN_STRATEGY",
    "SEEDED_RANDOM_STRATEGY",
    "SWISS_STRATEGY",
    "ExplicitDivisionConfig",
    "ExplicitGroupingConfig",
    "FutureStrategyOptions",
    "GroupingConfig",
    "KingOfTheHillOptions",
    "ManualBoard",
    "ManualOptions",
    "PlanError",
    "PlanOptionValue",
    "PlanParseError",
    "PlanPlayer",
    "PlanValidationError",
    "PlayerDetails",
    "QuartileOptions",
    "QueenOfTheHillOptions",
    "RatingGroupingConfig",
    "ResolvedDivision",
    "ResolvedDivisionSchedule",
    "ResolvedGrouping",
    "ResolvedPlan",
    "ResolvedPlayer",
    "ResolvedRoundPolicy",
    "RoundRange",
    "RoundRobinOptions",
    "RoundSelector",
    "RulesetRef",
    "ScheduleConfig",
    "ScheduleEntry",
    "SeededRandomOptions",
    "StrategyOptions",
    "StrategyRef",
    "SwissOptions",
    "TournamentPlan",
    "emit_plan_toml",
    "load_plan_toml",
    "parse_plan_json",
    "parse_plan_toml",
    "plan_digest",
    "plan_to_mapping",
    "resolve_explicit_grouping",
    "resolve_grouping",
    "resolve_plan",
    "resolve_rating_grouping",
    "resolve_schedule",
    "serialize_plan_json",
]
