"""E5 tournament-plan strategies, options, as-of metadata, and Quartile schedules."""

from __future__ import annotations

import hashlib
import json
from dataclasses import FrozenInstanceError, replace
from typing import cast

import pytest

from dornkirk.tournament_plan import (
    KING_OF_THE_HILL_STRATEGY,
    QUARTILE_STRATEGY,
    QUEEN_OF_THE_HILL_STRATEGY,
    SWISS_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    KingOfTheHillOptions,
    PlanValidationError,
    QuartileOptions,
    QueenOfTheHillOptions,
    RoundRange,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    StrategyRef,
    SwissOptions,
    emit_plan_toml,
    parse_plan_json,
    parse_plan_toml,
    plan_digest,
    plan_to_mapping,
    resolve_plan,
    serialize_plan_json,
)
from tests.plan.helpers import base_plan, make_player

PLAYERS_TOML = "\n".join(
    f"""[[players]]
key = "p{index:02d}"
name = "Player {index:02d}"
rating = {2100 - index * 50}
"""
    for index in range(1, 9)
)

OPEN_PLAYERS = tuple(f"p{index:02d}" for index in range(1, 9))


def _schedule_toml(entries: str, *, planned_rounds: int = 4) -> str:
    return f"""plan_version = 1

[tournament]
name = "E5 Plan Cup"
planned_rounds = {planned_rounds}
ruleset = {{ identifier = "wespa", version = "0.1" }}

{PLAYERS_TOML}

[grouping]
mode = "explicit"

[[grouping.divisions]]
key = "open"
name = "Open"
players = {json.dumps(OPEN_PLAYERS)}

{entries}
"""


ALL_STRATEGIES_TOML = _schedule_toml(
    """[[schedule]]
division = "open"
rounds = "1-3"
strategy = "quartile"
strategy_version = "1"
as_of_round = 0
options = { block_start_round = 1, seed = 9 }

[[schedule]]
division = "open"
rounds = "4"
strategy = "swiss"
strategy_version = "1"
as_of_round = 2
options = { allowed_repeats = 1, seed = 17 }

[[schedule]]
division = "open"
rounds = "5"
strategy = "king_of_the_hill"
strategy_version = "1"
as_of_round = 0

[[schedule]]
division = "open"
rounds = "6"
strategy = "queen_of_the_hill"
strategy_version = "1"
as_of_round = 2
options = { seed = 5 }
""",
    planned_rounds=6,
)


def test_new_strategy_constants_and_options_validate_defaults_and_hashes() -> None:
    assert StrategyRef("king_of_the_hill", "1") == KING_OF_THE_HILL_STRATEGY
    assert StrategyRef("queen_of_the_hill", "1") == QUEEN_OF_THE_HILL_STRATEGY
    assert StrategyRef("swiss", "1") == SWISS_STRATEGY
    assert StrategyRef("quartile", "1") == QUARTILE_STRATEGY

    assert KingOfTheHillOptions() == KingOfTheHillOptions(seed=None)
    assert QueenOfTheHillOptions() == QueenOfTheHillOptions(seed=None)
    assert SwissOptions() == SwissOptions(allowed_repeats=0, seed=None)
    assert QuartileOptions() == QuartileOptions(block_start_round=None, seed=None)
    assert hash(SwissOptions(allowed_repeats=2, seed=7)) == hash(
        SwissOptions(allowed_repeats=2, seed=7)
    )
    assert hash(QuartileOptions(block_start_round=1, seed=4)) == hash(
        QuartileOptions(block_start_round=1, seed=4)
    )

    with pytest.raises(FrozenInstanceError):
        SwissOptions().allowed_repeats = 1  # type: ignore[misc]

    for factory in (KingOfTheHillOptions, QueenOfTheHillOptions, SwissOptions, QuartileOptions):
        with pytest.raises(PlanValidationError):
            factory(seed=cast(int, True))
        with pytest.raises(PlanValidationError):
            factory(seed=cast(int, "7"))

    for value in (-1, True, "1"):
        with pytest.raises(PlanValidationError):
            SwissOptions(allowed_repeats=value)  # type: ignore[arg-type]
    for value in (0, -1, True, "1"):
        with pytest.raises(PlanValidationError):
            QuartileOptions(block_start_round=value)  # type: ignore[arg-type]


def test_new_strategy_toml_json_roundtrip_digest_and_canonical_sorting() -> None:
    plan = parse_plan_toml(ALL_STRATEGIES_TOML)
    assert len(plan.schedule.entries) == 4
    quartile, swiss, koth, qoth = plan.schedule.entries
    assert quartile.strategy == QUARTILE_STRATEGY
    assert quartile.options == QuartileOptions(block_start_round=1, seed=9)
    assert quartile.as_of_round == 0
    assert swiss.options == SwissOptions(allowed_repeats=1, seed=17)
    assert swiss.as_of_round == 2
    assert koth.options == KingOfTheHillOptions()
    assert koth.as_of_round == 0
    assert qoth.options == QueenOfTheHillOptions(seed=5)
    assert qoth.as_of_round == 2

    toml_text = emit_plan_toml(plan)
    json_text = serialize_plan_json(plan)
    assert "as_of_round = 0" in toml_text
    assert "block_start_round = 1" in toml_text
    assert "allowed_repeats = 1" in toml_text
    assert parse_plan_toml(toml_text) == plan
    assert parse_plan_json(json_text) == plan
    assert plan_digest(parse_plan_toml(toml_text)) == plan_digest(plan)
    assert plan_digest(parse_plan_json(json_text)) == plan_digest(plan)
    assert plan_digest(plan) == hashlib.sha256(json_text.encode("utf-8")).hexdigest()

    mapping = plan_to_mapping(plan)
    schedule = mapping["schedule"]
    assert isinstance(schedule, list)
    assert schedule[0]["as_of_round"] == 0
    assert schedule[0]["options"] == {"block_start_round": 1, "seed": 9}
    assert schedule[1]["options"] == {"allowed_repeats": 1, "seed": 17}
    assert "options" not in schedule[2]
    assert schedule[3]["options"] == {"seed": 5}

    # Canonical model sorting is independent of input schedule order.
    reordered = replace(
        plan,
        players=tuple(reversed(plan.players)),
        schedule=ScheduleConfig(entries=tuple(reversed(plan.schedule.entries))),
    )
    assert reordered == plan
    assert serialize_plan_json(reordered) == json_text
    assert plan_digest(reordered) == plan_digest(plan)
    assert hash(reordered) == hash(plan)

    # Default options are parsed and emitted deterministically.
    defaults_toml = _schedule_toml(
        """[[schedule]]
division = "open"
rounds = "1-4"
strategy = "swiss"
"""
    )
    defaults_plan = parse_plan_toml(defaults_toml)
    assert defaults_plan.schedule.entries[0].options == SwissOptions()
    assert "allowed_repeats = 0" in emit_plan_toml(defaults_plan)
    assert parse_plan_toml(emit_plan_toml(defaults_plan)) == defaults_plan
    assert parse_plan_json(serialize_plan_json(defaults_plan)) == defaults_plan


def test_legacy_plan_mapping_and_compatibility_exclude_new_metadata() -> None:
    legacy = parse_plan_toml(
        """plan_version = 1

[tournament]
name = "Legacy"
planned_rounds = 2
ruleset = { identifier = "wespa", version = "0.1" }

[[players]]
key = "a"
name = "A"

[[players]]
key = "b"
name = "B"

[grouping]
mode = "explicit"

[[grouping.divisions]]
key = "open"
name = "Open"
players = ["a", "b"]

[[schedule]]
division = "all"
rounds = "1-2"
strategy = "round_robin"
"""
    )
    mapping = plan_to_mapping(legacy)
    schedule = mapping["schedule"]
    assert isinstance(schedule, list)
    for entry in schedule:
        assert isinstance(entry, dict)
        assert "as_of_round" not in entry
        assert "options" not in entry
    assert parse_plan_toml(emit_plan_toml(legacy)) == legacy
    assert parse_plan_json(serialize_plan_json(legacy)) == legacy


@pytest.mark.parametrize(
    ("entry", "planned_rounds", "path", "fragment"),
    [
        (
            'strategy = "king_of_the_hill"\nstrategy_version = "2"',
            1,
            "schedule[0].strategy_version",
            "unsupported version",
        ),
        (
            'strategy = "queen_of_the_hill"\nstrategy_version = "2"',
            1,
            "schedule[0].strategy_version",
            "unsupported version",
        ),
        (
            'strategy = "swiss"\nstrategy_version = "2"',
            1,
            "schedule[0].strategy_version",
            "unsupported version",
        ),
        (
            'strategy = "quartile"\nstrategy_version = "2"',
            1,
            "schedule[0].strategy_version",
            "unsupported version",
        ),
        (
            'strategy = "king_of_the_hill"\noptions = { extra = 1 }',
            1,
            "schedule[0].options.extra",
            "unknown field",
        ),
        (
            'strategy = "queen_of_the_hill"\noptions = { seed = true }',
            1,
            "schedule[0].options.seed",
            "integer",
        ),
        (
            'strategy = "swiss"\noptions = { allowed_repeats = -1 }',
            1,
            "schedule[0].options.allowed_repeats",
            "non-negative",
        ),
        (
            'strategy = "swiss"\noptions = { allowed_repeats = true }',
            1,
            "schedule[0].options.allowed_repeats",
            "integer",
        ),
        (
            'strategy = "swiss"\noptions = { extra = 1 }',
            1,
            "schedule[0].options.extra",
            "unknown field",
        ),
        (
            'strategy = "quartile"\noptions = { block_start_round = 0 }',
            1,
            "schedule[0].options.block_start_round",
            "positive",
        ),
        (
            'strategy = "quartile"\noptions = { block_start_round = true }',
            1,
            "schedule[0].options.block_start_round",
            "integer",
        ),
        (
            'strategy = "quartile"\noptions = { extra = 1 }',
            1,
            "schedule[0].options.extra",
            "unknown field",
        ),
        (
            'strategy = "swiss"\nas_of_round = -1',
            1,
            "schedule[0].as_of_round",
            "non-negative",
        ),
        (
            'strategy = "swiss"\nas_of_round = true',
            1,
            "schedule[0].as_of_round",
            "integer",
        ),
        (
            'strategy = "swiss"\nrounds = "1-2"\nas_of_round = 1',
            2,
            "schedule[0].as_of_round",
            "less than round 1",
        ),
        (
            'strategy = "quartile"\nrounds = "1-3"\noptions = { block_start_round = 2 }',
            3,
            "schedule[0].options.block_start_round",
            "outside the Quartile three-round block",
        ),
        (
            'strategy = "quartile"\nrounds = "4"\noptions = { block_start_round = 1 }',
            4,
            "schedule[0].options.block_start_round",
            "outside the Quartile three-round block",
        ),
    ],
)
def test_new_strategy_and_as_of_validation_errors(
    entry: str,
    planned_rounds: int,
    path: str,
    fragment: str,
) -> None:
    text = _schedule_toml(
        f'[[schedule]]\ndivision = "open"\n{entry}',
        planned_rounds=planned_rounds,
    )
    with pytest.raises(PlanValidationError) as exc_info:
        parse_plan_toml(text)
    assert exc_info.value.path == path
    assert fragment in exc_info.value.message


def test_schedule_entry_requires_matching_new_strategy_options() -> None:
    rounds = RoundSelector(ranges=(RoundRange(1, 1),))
    for strategy, wrong in (
        (KING_OF_THE_HILL_STRATEGY, SwissOptions()),
        (QUEEN_OF_THE_HILL_STRATEGY, KingOfTheHillOptions()),
        (SWISS_STRATEGY, QuartileOptions()),
        (QUARTILE_STRATEGY, QueenOfTheHillOptions()),
    ):
        with pytest.raises(PlanValidationError) as exc_info:
            ScheduleEntry(
                division_key="open",
                rounds=rounds,
                strategy=strategy,
                options=wrong,
            )
        assert exc_info.value.path == "schedule.options"
    with pytest.raises(PlanValidationError) as as_of_error:
        ScheduleEntry(
            division_key="open",
            rounds=rounds,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(),
            as_of_round=-1,
        )
    assert as_of_error.value.path == "schedule.as_of_round"
    with pytest.raises(FrozenInstanceError):
        ScheduleEntry(
            division_key="open",
            rounds=rounds,
            strategy=SWISS_STRATEGY,
            options=SwissOptions(),
        ).as_of_round = 0  # type: ignore[misc]


def test_resolved_schedule_exposes_as_of_and_quartile_round_policies() -> None:
    plan = parse_plan_toml(ALL_STRATEGIES_TOML)
    resolved = resolve_plan(plan)
    for round_number in (1, 2, 3):
        policy = resolved.policy_for("open", round_number)
        assert policy.strategy == QUARTILE_STRATEGY
        assert policy.options == QuartileOptions(block_start_round=1, seed=9)
        assert policy.as_of_round == 0
    swiss_policy = resolved.policy_for("open", 4)
    assert swiss_policy.as_of_round == 2
    assert resolved.policy_for("open", 5).as_of_round == 0
    assert resolved.policy_for("open", 6).as_of_round == 2
    assert resolved == resolve_plan(plan)

    # A fresh Quartile block may omit block_start_round and start at its round.
    fresh_toml = _schedule_toml(
        """[[schedule]]
division = "open"
rounds = "1-3"
strategy = "quartile"
options = { block_start_round = 1 }

[[schedule]]
division = "open"
rounds = "4"
strategy = "quartile"
""",
        planned_rounds=4,
    )
    fresh_plan = parse_plan_toml(fresh_toml)
    fresh_resolved = resolve_plan(fresh_plan)
    assert fresh_resolved.policy_for("open", 4).options == QuartileOptions()
    assert parse_plan_toml(emit_plan_toml(fresh_plan)) == fresh_plan

    # Model-built plan with as_of_round also resolves deterministically.
    model_plan = base_plan(
        players=tuple(make_player(key, rating=1800) for key in OPEN_PLAYERS),
        planned_rounds=2,
        grouping=ExplicitGroupingConfig(
            divisions=(ExplicitDivisionConfig("open", "Open", OPEN_PLAYERS),)
        ),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key="open",
                    rounds=RoundSelector(ranges=(RoundRange(1, 1),)),
                    strategy=SWISS_STRATEGY,
                    options=SwissOptions(allowed_repeats=1),
                    as_of_round=0,
                ),
                ScheduleEntry(
                    division_key="open",
                    rounds=RoundSelector(ranges=(RoundRange(2, 2),)),
                    strategy=KING_OF_THE_HILL_STRATEGY,
                    options=KingOfTheHillOptions(),
                    as_of_round=0,
                ),
            )
        ),
    )
    model_resolved = resolve_plan(model_plan)
    assert model_resolved.policy_for("open", 1).as_of_round == 0
    assert model_resolved.policy_for("open", 2).as_of_round == 0
